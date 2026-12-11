# -*- coding: utf-8 -*-
"""
Georeferencing half of the CAD <-> GIS bridge.

A DXF written by the suite carries its CRS three times so that every consumer
understands it:

* a GEODATA object (AutoCAD / ODA / BricsCAD geolocation) whose coordinate
  system definition is a MapGuide/CS-MAP XML dictionary carrying the EPSG
  alias, plus a local-grid transform design point -> reference point that
  encodes the local origin (offset) and the drawing unit scale;
* an XRECORD ``QGIS_CAD_SUITE_GEOREF`` in the root dictionary holding the
  authoritative copy for our own reader (authid, WKT2, offset, units);
* an ESRI ``.prj`` sidecar next to the DXF for GIS tools.

Reading recovers CRS, drawing units and local offset in that priority order
(XRECORD > GEODATA > .prj > header units + CadInteropManager heuristics).

Coordinate model: ``true_xy = drawing_xy * unit_scale + offset``.

ezdxf is imported lazily: without it the read side still works for ASCII DXF
(own tag scanner) and the write side returns False with ``last_error`` set.
"""

import json
import math
import os
import warnings
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as _xml_escape

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsMessageLog,
    QgsRectangle,
    QgsUnitTypes,
    QgsVectorLayer,
)

LOG_TAG = "QGIS CAD Suite :: Géoréférencement"
XRECORD_NAME = "QGIS_CAD_SUITE_GEOREF"
XRECORD_VERSION = "QGIS_CAD_SUITE_GEOREF/1"

# Last user-facing error (French) produced by this module.
last_error: str = ""

# $INSUNITS code -> metres (None: unitless / unknown).
_INSUNITS_METRES: Dict[int, Optional[float]] = {
    0: None,
    1: 0.0254,              # inches
    2: 0.3048,              # feet
    3: 1609.344,            # miles
    4: 0.001,               # millimetres
    5: 0.01,                # centimetres
    6: 1.0,                 # metres
    7: 1000.0,              # kilometres
    8: 0.0254e-6,           # microinches
    9: 0.0254e-3,           # mils
    10: 0.9144,             # yards
    11: 1e-10,              # angstroms
    12: 1e-9,               # nanometres
    13: 1e-6,               # microns
    14: 0.1,                # decimetres
    15: 10.0,               # decametres
    16: 100.0,              # hectometres
    17: 1e9,                # gigametres
    18: 149597870700.0,     # astronomical units
    19: 9.4607304725808e15,  # light years
    20: 3.0856775814913673e16,  # parsecs
    21: 1200.0 / 3937.0,    # US survey feet
    22: 100.0 / 3937.0,     # US survey inches
    23: 3600.0 / 3937.0,    # US survey yards
    24: 6336000.0 / 3937.0,  # US survey miles
}
_IMPERIAL_CODES = {1, 2, 3, 8, 9, 10, 21, 22, 23, 24}

# Well-known CS-MAP keys (AutoCAD/Map 3D coordinate system library). Anything
# else is written as "EPSG-<code>" and resolved through the EPSG alias.
_CSMAP_KEYS: Dict[str, str] = {
    "EPSG:4326": "LL84",
    "EPSG:4171": "RGF93.LL",
    "EPSG:2154": "LAMB93",
    "EPSG:3857": "WGS84.PseudoMercator",
    **{f"EPSG:{3900 + z}": f"RGF93.CC{z}" for z in range(42, 51)},
    **{f"EPSG:{32600 + z}": f"UTM84-{z}N" for z in range(1, 61)},
    **{f"EPSG:{32700 + z}": f"UTM84-{z}S" for z in range(1, 61)},
}
_CSMAP_TO_AUTHID = {v.upper(): k for k, v in _CSMAP_KEYS.items()}


@dataclass
class GeoRef:
    crs: Optional[QgsCoordinateReferenceSystem]
    source: str                 # 'geodata'|'prj'|'header'|'heuristic'|'user'|'none'
    confidence: float = 0.0     # 0..1
    insunits: int = 0           # DXF $INSUNITS code
    unit_scale: float = 1.0     # drawing units -> CRS units
    offset: Tuple[float, float] = (0.0, 0.0)  # true_xy = drawing_xy*unit_scale + offset
    notes: List[str] = field(default_factory=list)

    @property
    def authid(self) -> str:
        return self.crs.authid() if self.crs is not None and self.crs.isValid() else ""

    @property
    def is_identity(self) -> bool:
        return self.unit_scale == 1.0 and tuple(self.offset) == (0.0, 0.0)

    def to_true(self, x: float, y: float) -> Tuple[float, float]:
        return x * self.unit_scale + self.offset[0], y * self.unit_scale + self.offset[1]

    def to_drawing(self, x: float, y: float) -> Tuple[float, float]:
        s = self.unit_scale or 1.0
        return (x - self.offset[0]) / s, (y - self.offset[1]) / s


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _log(msg: str, level=None) -> None:
    QgsMessageLog.logMessage(msg, LOG_TAG, Qgis.Info if level is None else level)


def _set_error(msg: str) -> None:
    global last_error
    last_error = msg
    _log(msg, Qgis.Warning)


def _wkt_variant(name: str):
    """Qgis.CrsWktVariant.<name> (QGIS >= 3.36) with a fallback to the old enum."""
    enum = getattr(Qgis, "CrsWktVariant", None)
    if enum is not None and hasattr(enum, name):
        return getattr(enum, name)
    legacy = {"Wkt2_2019": "WKT2_2019", "Wkt1Esri": "WKT1_ESRI", "Wkt1Gdal": "WKT1_GDAL"}[name]
    return getattr(QgsCoordinateReferenceSystem, legacy)


def crs_to_wkt2(crs: QgsCoordinateReferenceSystem) -> str:
    try:
        return crs.toWkt(_wkt_variant("Wkt2_2019"))
    except Exception:
        return crs.toWkt()


def _quiet_gdal(func):
    """Silence GDAL's 'UseExceptions not set' FutureWarning without touching the global mode."""
    import functools

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            return func(*args, **kwargs)
    return wrapper


@_quiet_gdal
def crs_to_esri_wkt(crs: QgsCoordinateReferenceSystem) -> str:
    try:
        wkt = crs.toWkt(_wkt_variant("Wkt1Esri"))
        if wkt:
            return wkt
    except Exception:
        pass
    try:
        from osgeo import osr
        srs = osr.SpatialReference()
        srs.ImportFromWkt(crs_to_wkt2(crs))
        srs.MorphToESRI()
        return srs.ExportToWkt()
    except Exception:
        return crs.toWkt()


def _crs_from_authid_or_wkt(authid: str = "", wkt: str = "") -> Optional[QgsCoordinateReferenceSystem]:
    if authid:
        crs = QgsCoordinateReferenceSystem(authid)
        if crs.isValid():
            return crs
    if wkt:
        crs = QgsCoordinateReferenceSystem.fromWkt(wkt)
        if crs.isValid():
            return crs
    return None


@_quiet_gdal
def _identify_wkt(wkt: str) -> Optional[QgsCoordinateReferenceSystem]:
    """CRS from (ESRI) WKT, upgraded to its EPSG code when PROJ recognises it."""
    crs = QgsCoordinateReferenceSystem.fromWkt(wkt) if wkt else None
    if crs is not None and crs.isValid() and crs.authid():
        return crs
    try:
        from osgeo import osr
        srs = osr.SpatialReference()
        if srs.ImportFromWkt(wkt) != 0:
            srs.ImportFromESRI([wkt])
        best = None
        for match, conf in srs.FindMatches() or []:
            if conf >= 70 and match.GetAuthorityName(None) == "EPSG":
                best = f"EPSG:{match.GetAuthorityCode(None)}"
                break
        if best:
            cand = QgsCoordinateReferenceSystem(best)
            if cand.isValid():
                return cand
    except Exception:
        pass
    return crs if crs is not None and crs.isValid() else None


def _is_metric_crs(crs: QgsCoordinateReferenceSystem) -> bool:
    try:
        return crs.mapUnits() == Qgis.DistanceUnit.Meters
    except AttributeError:  # pragma: no cover - very old API
        return crs.mapUnits() == QgsUnitTypes.DistanceMeters


def _unit_scale_for(crs: Optional[QgsCoordinateReferenceSystem], insunits: int,
                    notes: Optional[List[str]] = None) -> float:
    """Factor converting drawing units ($INSUNITS) into CRS map units."""
    if crs is None or not crs.isValid():
        # No CRS: honour the drawing units so geometry comes out in metres (what a GIS expects).
        metres = insunits_to_metres(insunits) if insunits else None
        if metres and math.isfinite(metres) and metres != 1.0:
            if notes is not None:
                notes.append(f"Aucun SCR détecté : unités du dessin ($INSUNITS={insunits}) converties en mètres "
                             f"(facteur {metres:g}).")
            return metres
        return 1.0
    if crs.isGeographic():
        if insunits not in (0,) and notes is not None:
            notes.append("SCR géographique : coordonnées du dessin lues en degrés décimaux "
                         f"($INSUNITS={insunits} ignoré).")
        return 1.0
    metres = insunits_to_metres(insunits)
    if metres is None:
        return 1.0
    try:
        if _is_metric_crs(crs):
            crs_m = 1.0
        else:
            try:
                crs_m = QgsUnitTypes.fromUnitToUnitFactor(crs.mapUnits(), Qgis.DistanceUnit.Meters)
            except AttributeError:
                crs_m = QgsUnitTypes.fromUnitToUnitFactor(crs.mapUnits(), QgsUnitTypes.DistanceMeters)
        if not crs_m or not math.isfinite(crs_m):
            return 1.0
        scale = metres / crs_m
    except Exception:
        return 1.0
    if abs(scale - 1.0) < 1e-12:
        return 1.0
    if notes is not None:
        notes.append(f"Unités du dessin $INSUNITS={insunits} : facteur {scale:g} vers les unités du SCR.")
    return scale


def _default_prj_path(dxf_path: str) -> str:
    return os.path.splitext(dxf_path)[0] + ".prj"


def _f(value, default: float = 0.0) -> float:
    try:
        v = float(value)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# public API: units / offset
# ---------------------------------------------------------------------------
def insunits_to_metres(code: int) -> Optional[float]:
    """Metres per drawing unit for a DXF $INSUNITS code (None for unitless/unknown)."""
    try:
        return _INSUNITS_METRES.get(int(code))
    except (TypeError, ValueError):
        return None


def suggest_local_offset(extent: QgsRectangle, crs: Optional[QgsCoordinateReferenceSystem] = None,
                         step: float = 1000.0) -> Tuple[float, float]:
    """
    Local origin for a CAD export: the extent's lower-left corner floored to ``step``
    (1000 m) so that drawing coordinates stay small (< 1e5 for extents < 99 km) and
    positive. Geographic extents (degrees) and empty extents get (0, 0).
    """
    if extent is None or extent.isNull():
        return (0.0, 0.0)
    xmin, ymin, xmax, ymax = extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum()
    if not all(math.isfinite(v) for v in (xmin, ymin, xmax, ymax)):
        return (0.0, 0.0)
    if crs is not None and crs.isValid() and crs.isGeographic():
        return (0.0, 0.0)
    if crs is None and -180.0 <= xmin <= xmax <= 180.0 and -90.0 <= ymin <= ymax <= 90.0:
        return (0.0, 0.0)
    ox = math.floor(xmin / step) * step
    oy = math.floor(ymin / step) * step
    return (float(ox) + 0.0, float(oy) + 0.0)


# ---------------------------------------------------------------------------
# GEODATA coordinate system definition (MapGuide / CS-MAP XML dictionary)
# ---------------------------------------------------------------------------
@_quiet_gdal
def _projjson(crs: QgsCoordinateReferenceSystem) -> dict:
    try:
        from osgeo import osr
        srs = osr.SpatialReference()
        authid = crs.authid()
        if authid.upper().startswith("EPSG:") and authid[5:].isdigit():
            srs.ImportFromEPSG(int(authid[5:]))
        else:
            srs.ImportFromWkt(crs_to_wkt2(crs))
        return json.loads(srs.ExportToPROJJSON())
    except Exception:
        return {}


def _xml_unit(unit) -> str:
    if isinstance(unit, dict):
        unit = unit.get("name", "")
    u = str(unit or "").lower()
    if u in ("metre", "meter", "m"):
        return "Meter"
    if "degree" in u:
        return "degree"
    if u in ("unity", "", "scale unit"):
        return "unity"
    return str(unit)


def build_cs_definition_xml(crs: QgsCoordinateReferenceSystem) -> str:
    """MapGuide coordinate-system dictionary (format used by AutoCAD GEODATA)."""
    authid = crs.authid() or ""
    epsg = authid[5:] if authid.upper().startswith("EPSG:") and authid[5:].isdigit() else ""
    cs_id = _CSMAP_KEYS.get(authid.upper()) or (f"EPSG-{epsg}" if epsg else "QGIS-USER-CRS")
    pj = _projjson(crs)
    base = pj.get("base_crs") if pj.get("type") == "ProjectedCRS" else pj
    datum = (base or {}).get("datum") or {}
    if not datum and (base or {}).get("datum_ensemble"):
        ens = base["datum_ensemble"]
        datum = {"name": ens.get("name", "WGS84"), "ellipsoid": ens.get("ellipsoid", {}),
                 "id": ens.get("id", {})}
    ell = datum.get("ellipsoid") or {}
    a = _f(ell.get("semi_major_axis"), 6378137.0)
    if "semi_minor_axis" in ell:
        b = _f(ell.get("semi_minor_axis"), a)
    else:
        inv_f = _f(ell.get("inverse_flattening"), 298.257223563)
        b = a * (1.0 - 1.0 / inv_f) if inv_f else a
    datum_name = datum.get("name") or "Unknown"
    ell_name = ell.get("name") or "Unknown"
    datum_id = (datum.get("id") or {}).get("code", "")
    ell_id = (ell.get("id") or {}).get("code", "")
    datum_key = "".join(c if c.isalnum() else "-" for c in datum_name)[:40] or "DATUM"
    ell_key = "".join(c if c.isalnum() else "-" for c in ell_name)[:40] or "ELLIPSOID"

    b_rect = crs.bounds()
    if b_rect.isNull() or b_rect.isEmpty():
        b_rect = QgsRectangle(-180, -90, 180, 90)
    domain = (
        "<DomainOfValidity><Extent><GeographicElement><GeographicBoundingBox>"
        f"<WestBoundLongitude>{b_rect.xMinimum():.6f}</WestBoundLongitude>"
        f"<EastBoundLongitude>{b_rect.xMaximum():.6f}</EastBoundLongitude>"
        f"<SouthBoundLatitude>{b_rect.yMinimum():.6f}</SouthBoundLatitude>"
        f"<NorthBoundLatitude>{b_rect.yMaximum():.6f}</NorthBoundLatitude>"
        "</GeographicBoundingBox></GeographicElement></Extent></DomainOfValidity>"
    )
    name = _xml_escape(crs.description() or cs_id)
    lines = [
        '<?xml version="1.0" encoding="UTF-16" standalone="no" ?>',
        '<Dictionary version="1.0" xmlns="http://www.osgeo.org/mapguide/coordinatesystem">',
        "",
    ]
    if crs.isGeographic():
        lines += [
            f'<GeographicCoordinateSystem id="{cs_id}">',
            f"<Name>{cs_id}</Name>",
            f"<Description>{name}</Description>",
            domain,
            f"<DatumId>{datum_key}</DatumId>",
            '<Axis uom="degree">',
            "<CoordinateSystemAxis><AxisOrder>1</AxisOrder><AxisName>Geodetic longitude</AxisName>"
            "<AxisAbbreviation>Lon</AxisAbbreviation><AxisDirection>east</AxisDirection></CoordinateSystemAxis>",
            "<CoordinateSystemAxis><AxisOrder>2</AxisOrder><AxisName>Geodetic latitude</AxisName>"
            "<AxisAbbreviation>Lat</AxisAbbreviation><AxisDirection>north</AxisDirection></CoordinateSystemAxis>",
            "</Axis>",
            "</GeographicCoordinateSystem>",
        ]
    else:
        conv = pj.get("conversion") or {}
        method = _xml_escape((conv.get("method") or {}).get("name", "Unknown"))
        params = []
        for p in conv.get("parameters") or []:
            params.append(
                f"<ParameterValue><OperationParameterId>{_xml_escape(str(p.get('name', '')))}"
                f"</OperationParameterId><Value uom=\"{_xml_unit(p.get('unit'))}\">{p.get('value', 0)!r}"
                "</Value></ParameterValue>"
            )
        uom = "Meter" if _is_metric_crs(crs) else _xml_escape(QgsUnitTypes.toString(crs.mapUnits()))
        lines += [
            f'<ProjectedCoordinateSystem id="{cs_id}">',
            f"<Name>{cs_id}</Name>",
            f"<Description>{name}</Description>",
            domain,
            f"<DatumId>{datum_key}</DatumId>",
            f'<Axis uom="{uom}">',
            "<CoordinateSystemAxis><AxisOrder>1</AxisOrder><AxisName>Easting</AxisName>"
            "<AxisAbbreviation>E</AxisAbbreviation><AxisDirection>East</AxisDirection></CoordinateSystemAxis>",
            "<CoordinateSystemAxis><AxisOrder>2</AxisOrder><AxisName>Northing</AxisName>"
            "<AxisAbbreviation>N</AxisAbbreviation><AxisDirection>North</AxisDirection></CoordinateSystemAxis>",
            "</Axis>",
            "<Conversion><Projection>",
            f"<OperationMethodId>{method}</OperationMethodId>",
            *params,
            "</Projection></Conversion>",
            "</ProjectedCoordinateSystem>",
        ]
    if epsg:
        lines += [
            f'<Alias id="{epsg}" type="CoordinateSystem">',
            f"<ObjectId>{cs_id}</ObjectId>",
            "<Namespace>EPSG Code</Namespace>",
            "</Alias>",
        ]
    lines += [
        "",
        f'<GeodeticDatum id="{datum_key}">',
        f"<Name>{_xml_escape(datum_name)}</Name>",
        "<PrimeMeridianId>Greenwich</PrimeMeridianId>",
        f"<EllipsoidId>{ell_key}</EllipsoidId>",
        "</GeodeticDatum>",
    ]
    if datum_id:
        lines += [f'<Alias id="{datum_id}" type="Datum">', f"<ObjectId>{datum_key}</ObjectId>",
                  "<Namespace>EPSG Code</Namespace>", "</Alias>"]
    lines += [
        "",
        f'<Ellipsoid id="{ell_key}">',
        f"<Name>{_xml_escape(ell_name)}</Name>",
        f'<SemiMajorAxis uom="meter">{a!r}</SemiMajorAxis>',
        f'<SecondDefiningParameter><SemiMinorAxis uom="meter">{b!r}</SemiMinorAxis></SecondDefiningParameter>',
        "</Ellipsoid>",
    ]
    if ell_id:
        lines += [f'<Alias id="{ell_id}" type="Ellipsoid">', f"<ObjectId>{ell_key}</ObjectId>",
                  "<Namespace>EPSG Code</Namespace>", "</Alias>"]
    lines += ["", "</Dictionary>", ""]
    return "\n".join(lines)


def _crs_from_cs_definition(xml_text: str) -> Tuple[Optional[QgsCoordinateReferenceSystem], str]:
    """(crs, cs_id) from a GEODATA coordinate system definition."""
    import re
    if not xml_text:
        return None, ""
    txt = xml_text.replace("^J", "\n")
    cs_id = ""
    m = re.search(r"<(?:Projected|Geographic)CoordinateSystem\s+id=\"([^\"]+)\"", txt)
    if m:
        cs_id = m.group(1)
    for m in re.finditer(r"<Alias\s+id=\"(\d+)\"\s+type=\"CoordinateSystem\"\s*>(.*?)</Alias>", txt, re.S):
        if "EPSG" in m.group(2):
            crs = QgsCoordinateReferenceSystem(f"EPSG:{m.group(1)}")
            if crs.isValid():
                return crs, cs_id
    if cs_id:
        authid = _CSMAP_TO_AUTHID.get(cs_id.upper())
        if not authid and cs_id.upper().startswith("EPSG-") and cs_id[5:].isdigit():
            authid = f"EPSG:{cs_id[5:]}"
        if authid:
            crs = QgsCoordinateReferenceSystem(authid)
            if crs.isValid():
                return crs, cs_id
    # Some producers embed WKT instead of the XML dictionary.
    if txt.lstrip().upper().startswith(("PROJCS", "GEOGCS", "PROJCRS", "GEOGCRS")):
        return _identify_wkt(txt.strip()), cs_id
    return None, cs_id


# ---------------------------------------------------------------------------
# raw extraction (doc -> dict, or fast DXF tag scan -> dict)
# ---------------------------------------------------------------------------
def _raw_from_doc(doc) -> dict:
    raw: dict = {"xrecord": None, "geodata": None, "insunits": None}
    try:
        raw["insunits"] = int(doc.header.get("$INSUNITS", 0))
    except Exception:
        pass
    try:
        xr = doc.rootdict.get(XRECORD_NAME)
        if xr is not None and xr.dxftype() == "XRECORD":
            raw["xrecord"] = [(t.code, t.value) for t in xr.tags]
    except Exception:
        pass
    try:
        gd = doc.modelspace().get_geodata()
        if gd is not None:
            d = gd.dxf
            raw["geodata"] = {
                "coordinate_type": int(d.get("coordinate_type", 3)),
                "design_point": tuple(d.get("design_point", (0, 0, 0)))[:3],
                "reference_point": tuple(d.get("reference_point", (0, 0, 0)))[:3],
                "horizontal_unit_scale": float(d.get("horizontal_unit_scale", 1.0)),
                "horizontal_units": int(d.get("horizontal_units", 1)),
                "north_direction": tuple(d.get("north_direction", (0, 1)))[:2],
                "cs": gd.coordinate_system_definition or "",
            }
    except Exception:
        pass
    return raw


def _file_contains(path: str, tokens: Tuple[bytes, ...], chunk: int = 1 << 22) -> set:
    found = set()
    tail = b""
    keep = max(len(t) for t in tokens)
    try:
        with open(path, "rb") as fh:
            while True:
                buf = fh.read(chunk)
                if not buf:
                    break
                data = tail + buf
                for t in tokens:
                    if t not in found and t in data:
                        found.add(t)
                if len(found) == len(tokens):
                    break
                tail = data[-keep:]
    except OSError:
        pass
    return found


def _read_header_insunits(dxf_path: str) -> Optional[int]:
    try:
        from .cad_import_export import _dxf_header_value
        v = _dxf_header_value(dxf_path, "$INSUNITS")
    except Exception:
        v = None
    try:
        return int(str(v).strip()) if v is not None else None
    except ValueError:
        return None


def _scan_objects(dxf_path: str) -> dict:
    """
    Stream an ASCII DXF and pull out the root-dictionary XRECORD and the GEODATA
    object without building the whole document (the real samples are > 70 MB).
    """
    raw: dict = {"xrecord": None, "geodata": None, "insunits": None}
    in_objects = False
    root_entries: Dict[str, str] = {}
    root_seen = False
    cur_type = None
    cur_tags: List[Tuple[int, str]] = []
    pending_name = None
    xrec_by_handle: Dict[str, list] = {}
    geodata_tags = None

    def flush():
        nonlocal root_seen, geodata_tags
        if cur_type == "DICTIONARY" and not root_seen:
            root_seen = True
        elif cur_type == "XRECORD":
            h = next((v for c, v in cur_tags if c == 5), None)
            if h:
                xrec_by_handle[h.upper()] = cur_tags[:]
        elif cur_type == "GEODATA" and geodata_tags is None:
            geodata_tags = cur_tags[:]

    with open(dxf_path, "rb") as fh:
        it = iter(fh)
        for code_line in it:
            try:
                value_line = next(it)
            except StopIteration:
                break
            try:
                code = int(code_line.strip())
            except ValueError:
                continue
            value = value_line.rstrip(b"\r\n").decode("utf-8", "replace")
            if code == 0:
                if in_objects:
                    flush()
                cur_type = value.strip()
                cur_tags = []
                if cur_type == "EOF":
                    break
                if cur_type == "ENDSEC" and in_objects:
                    in_objects = False
                    cur_type = None
                continue
            if code == 2 and cur_type == "SECTION":
                in_objects = value.strip() == "OBJECTS"
                cur_type = None
                continue
            if not in_objects or cur_type is None:
                continue
            if cur_type == "DICTIONARY" and not root_seen:
                if code == 3:
                    pending_name = value
                elif code in (350, 360) and pending_name is not None:
                    root_entries[pending_name] = value.strip().upper()
                    pending_name = None
                continue
            if cur_type in ("XRECORD", "GEODATA"):
                cur_tags.append((code, value))
        if in_objects:
            flush()

    h = root_entries.get(XRECORD_NAME)
    if h and h in xrec_by_handle:
        tags = xrec_by_handle[h]
        # drop object header: everything up to the AcDbXrecord marker and its 280 flag
        out = []
        started = False
        for c, v in tags:
            if not started:
                if c == 100 and v.strip() == "AcDbXrecord":
                    started = True
                continue
            if c == 280 and not out:
                continue
            out.append((c, v))
        raw["xrecord"] = out
    if geodata_tags is not None:
        g: dict = {"coordinate_type": 3, "design_point": [0.0, 0.0, 0.0], "reference_point": [0.0, 0.0, 0.0],
                   "horizontal_unit_scale": 1.0, "horizontal_units": 1, "north_direction": [0.0, 1.0]}
        cs_parts = []
        in_sub = False
        for c, v in geodata_tags:
            if c == 100:
                in_sub = v.strip() == "AcDbGeoData"
                continue
            if not in_sub:
                continue
            if c == 70:
                g["coordinate_type"] = int(_f(v, 3))
            elif c in (10, 20, 30):
                g["design_point"][(c - 10) // 10] = _f(v)
            elif c in (11, 21, 31):
                g["reference_point"][(c - 11) // 10] = _f(v)
            elif c == 40:
                g["horizontal_unit_scale"] = _f(v, 1.0) or 1.0
            elif c == 91:
                g["horizontal_units"] = int(_f(v, 1))
            elif c == 12:
                g["north_direction"][0] = _f(v)
            elif c == 22:
                g["north_direction"][1] = _f(v, 1.0)
            elif c in (301, 303):
                cs_parts.append(v)
        g["cs"] = "".join(cs_parts).replace("^J", "\n")
        g["design_point"] = tuple(g["design_point"])
        g["reference_point"] = tuple(g["reference_point"])
        g["north_direction"] = tuple(g["north_direction"])
        raw["geodata"] = g
    return raw


def _raw_from_path(dxf_path: str) -> dict:
    with open(dxf_path, "rb") as fh:
        head = fh.read(22)
    if head.startswith(b"AutoCAD Binary DXF"):
        try:
            import ezdxf
            return _raw_from_doc(ezdxf.readfile(dxf_path))
        except Exception as e:
            _set_error(f"Lecture du DXF binaire impossible : {e}")
            return {"xrecord": None, "geodata": None, "insunits": None}
    found = _file_contains(dxf_path, (XRECORD_NAME.encode(), b"ACAD_GEOGRAPHICDATA"))
    raw = _scan_objects(dxf_path) if found else {"xrecord": None, "geodata": None, "insunits": None}
    raw["insunits"] = _read_header_insunits(dxf_path)
    return raw


# ---------------------------------------------------------------------------
# decoding
# ---------------------------------------------------------------------------
def _parse_xrecord(tags) -> dict:
    """Our XRECORD layout: (1, key) followed by its value tag(s); 'wkt2' = run of (3, chunk)."""
    out: dict = {}
    key = None
    wkt_parts: List[str] = []
    for code, value in tags or []:
        if code == 1 and key is None:
            key = str(value)
            if key == XRECORD_VERSION:
                out["version"] = 1
                key = None
            continue
        if key is None:
            continue
        if key == "wkt2":
            if code == 3:
                wkt_parts.append(str(value))
                continue
            key = None
            if code == 1:
                key = str(value)
            continue
        if code in (40, 41, 42):
            out[key] = _f(value)
        elif code in (70, 90):
            out[key] = int(_f(value))
        else:
            out[key] = str(value)
        key = None
    if wkt_parts:
        out["wkt2"] = "".join(wkt_parts)
    return out


def _geo_tools(crs: QgsCoordinateReferenceSystem):
    """(lonlat->crs, crs->lonlat) callables, or None."""
    try:
        from qgis.core import QgsCoordinateTransform, QgsPointXY, QgsProject
        wgs = QgsCoordinateReferenceSystem("EPSG:4326")
        fwd = QgsCoordinateTransform(wgs, crs, QgsProject.instance())
        inv = QgsCoordinateTransform(crs, wgs, QgsProject.instance())

        def to_crs(lon, lat):
            p = fwd.transform(QgsPointXY(lon, lat))
            return p.x(), p.y()

        def to_ll(x, y):
            p = inv.transform(QgsPointXY(x, y))
            return p.x(), p.y()
        return to_crs, to_ll
    except Exception:
        return None


def _grid_north(geo, lon: float, lat: float) -> Optional[Tuple[float, float]]:
    """Unit vector of true north in grid coordinates at (lon, lat)."""
    try:
        x0, y0 = geo[0](lon, lat)
        x1, y1 = geo[0](lon, lat + 1e-4)
        n = math.hypot(x1 - x0, y1 - y0)
        return ((x1 - x0) / n, (y1 - y0) / n) if n > 0 else None
    except Exception:
        return None


def _angle_between(u, v) -> float:
    try:
        return abs(math.remainder(math.atan2(u[1], u[0]) - math.atan2(v[1], v[0]), 2 * math.pi))
    except Exception:
        return 0.0


def _snap_offset(off, zero_tol: float = 1e-9, grid: float = 1e-6) -> Tuple[float, float]:
    """Remove floating noise: |v| < zero_tol -> 0, values within 1e-7 of a micrometre -> rounded."""
    out = []
    for v in off:
        if abs(v) < zero_tol:
            v = 0.0
        else:
            r = round(v / grid) * grid
            if abs(r - v) < grid / 10.0:
                v = float(round(r, 6))
        out.append(v + 0.0)
    return (out[0], out[1])


def _georef_from_xrecord(xr: dict, insunits_hdr: Optional[int]) -> Optional[GeoRef]:
    crs = _crs_from_authid_or_wkt(xr.get("authid", ""), xr.get("wkt2", ""))
    if crs is None:
        return None
    ins = int(xr.get("insunits", insunits_hdr if insunits_hdr is not None else 0))
    notes = [f"SCR lu dans l'XRECORD {XRECORD_NAME} (copie de référence QGIS CAD Suite) : "
             f"{crs.authid() or crs.description()}."]
    if insunits_hdr is not None and insunits_hdr != ins:
        notes.append(f"$INSUNITS de l'en-tête ({insunits_hdr}) différent de celui enregistré ({ins}) : "
                     "l'en-tête a été modifié dans la CAO, il est retenu.")
        ins = insunits_hdr
        scale = _unit_scale_for(crs, ins, notes)
    else:
        scale = _f(xr.get("unit_scale"), 0.0) or _unit_scale_for(crs, ins, notes)
    off = (_f(xr.get("offset_x")), _f(xr.get("offset_y")))
    if off != (0.0, 0.0):
        notes.append(f"Origine locale : X+{off[0]:.3f}, Y+{off[1]:.3f}.")
    if crs.isGeographic():
        notes.append("SCR géographique : coordonnées en degrés décimaux (unités sans dimension).")
    return GeoRef(crs, "geodata", 1.0, ins, scale, off, notes)


def _georef_from_geodata(g: dict, insunits_hdr: Optional[int]) -> Tuple[Optional[GeoRef], str]:
    crs, cs_id = _crs_from_cs_definition(g.get("cs", ""))
    if crs is None:
        return None, cs_id
    notes = [f"SCR lu dans l'objet GEODATA (géolocalisation CAO) : {crs.authid()} [{cs_id}]."]
    ins = insunits_hdr if insunits_hdr is not None else int(g.get("horizontal_units", 0) or 0)
    unit_notes: List[str] = []
    scale = _unit_scale_for(crs, ins, unit_notes)
    hscale = _f(g.get("horizontal_unit_scale"), 1.0) or 1.0
    if not crs.isGeographic() and _is_metric_crs(crs) and abs(hscale - scale) > 1e-12 * max(1.0, scale):
        notes.append(f"Facteur d'unité GEODATA ({hscale:g}) retenu : $INSUNITS={ins} (×{scale:g}) "
                     "contredit la géolocalisation du dessin.")
        scale = hscale
    else:
        notes += unit_notes
    dp = g.get("design_point", (0.0, 0.0, 0.0))
    rp = g.get("reference_point", (0.0, 0.0, 0.0))
    ctype = int(g.get("coordinate_type", 3))
    nd = g.get("north_direction", (0.0, 1.0))
    if ctype in (2, 3) and not crs.isGeographic():
        # AutoCAD GEOGRAPHICLOCATION: reference point = (longitude, latitude) of the
        # design point (WCS); north direction = meridian convergence at that point.
        geo = _geo_tools(crs)
        if geo is None:
            return None, cs_id
        rx, ry = geo[0](rp[0], rp[1])
        off = _snap_offset((rx - dp[0] * scale, ry - dp[1] * scale), zero_tol=0.01)
        exp = _grid_north(geo, rp[0], rp[1])
        if exp is not None and _angle_between(exp, nd) > 1e-3:
            notes.append("Direction du nord GEODATA différente de la convergence du méridien : "
                         "rotation du dessin ignorée (non prise en charge).")
        notes.append(f"Point de référence GEODATA lon={rp[0]:.6f}, lat={rp[1]:.6f} projeté dans le SCR.")
    else:
        # Local grid (or geographic CRS): true = (wcs - design) * scale + reference.
        off = _snap_offset((rp[0] - dp[0] * scale, rp[1] - dp[1] * scale))
        if ctype == 1 and _angle_between((0.0, 1.0), nd) > 1e-9:
            notes.append("Direction du nord GEODATA non verticale : rotation ignorée (non prise en charge).")
    if off != (0.0, 0.0):
        notes.append(f"Origine locale GEODATA : X+{off[0]:.3f}, Y+{off[1]:.3f}.")
    conf = 0.95 if g.get("cs", "").find("EPSG Code") >= 0 else 0.85
    return GeoRef(crs, "geodata", conf, ins, scale, off, notes), cs_id


def _georef_from_prj(prj_path: str, insunits_hdr: Optional[int]) -> Optional[GeoRef]:
    try:
        with open(prj_path, "r", encoding="utf-8", errors="replace") as fh:
            wkt = fh.read().strip()
    except OSError:
        return None
    crs = _identify_wkt(wkt)
    if crs is None:
        return None
    ins = insunits_hdr if insunits_hdr is not None else 0
    notes = [f"SCR lu dans le fichier compagnon {os.path.basename(prj_path)} : {crs.authid() or crs.description()}."]
    scale = _unit_scale_for(crs, ins, notes)
    return GeoRef(crs, "prj", 0.9 if crs.authid() else 0.75, ins, scale, (0.0, 0.0), notes)


def _georef_from_heuristics(dxf_path: str, source_path: Optional[str], insunits_hdr: Optional[int]) -> GeoRef:
    from .cad_import_export import CadInteropManager as M
    ins = insunits_hdr if insunits_hdr is not None else 0
    try:
        h = M.detect_cad_crs_heuristics(source_path or dxf_path, actual_dxf_path=dxf_path)
    except Exception as e:
        return GeoRef(None, "none", 0.0, ins, 1.0, (0.0, 0.0), [f"Détection du SCR impossible : {e}"])
    crs = h.get("crs")
    notes = [str(h.get("reason", ""))]
    conf = max(0.0, min(1.0, float(h.get("confidence", 0)) / 100.0))
    source = "heuristic"
    scale = 1.0
    metres = insunits_to_metres(ins)
    # Header units are applied only when the raw coordinates match no CRS but the
    # scaled ones do (projected coordinates drawn in mm/cm); otherwise the raw
    # coordinates already are in CRS units whatever $INSUNITS claims.
    if h.get("is_local") and metres and metres != 1.0:
        cx, cy = _f(h.get("center_x")), _f(h.get("center_y"))
        cands = M._crs_candidates_for_coords(cx * metres, cy * metres)
        if cands:
            crs = QgsCoordinateReferenceSystem(cands[0][0])
            scale = metres
            source = "header"
            conf = 0.6 if len(cands) == 1 else 0.45
            notes.append(f"$INSUNITS={ins} : coordonnées ×{metres:g} → {cands[0][1]}.")
        elif crs is None or not crs.isValid() or not crs.isGeographic():
            # Local drawing (no CRS, or only the default Lambert-93 guess): still honour the
            # drawing units so lengths come out in metres.
            scale = metres
            notes.append(f"Dessin local sans SCR : unités $INSUNITS={ins} converties en mètres (×{metres:g}).")
    elif metres and metres != 1.0 and not h.get("is_local"):
        notes.append(f"$INSUNITS={ins} ignoré : les coordonnées brutes correspondent déjà au SCR détecté.")
    if crs is not None and crs.isValid() and crs.isGeographic():
        notes.append("SCR géographique : coordonnées en degrés décimaux.")
        # A local CAD drawing near (0,0) also "fits" in degrees. Coordinates sitting exactly on the
        # equator/prime meridian or on whole numbers are a drafting origin, not GPS data.
        cx, cy = _f(h.get("center_x")), _f(h.get("center_y"))
        if abs(cy) < 1e-9 or abs(cx) < 1e-9 or (float(cx).is_integer() and float(cy).is_integer()):
            conf = min(conf, 0.3)
            notes.append("Coordonnées proches de l'origine ou entières : probablement un dessin local, "
                         "pas des degrés — vérifiez le SCR.")
    if h.get("is_local") and source == "heuristic":
        conf = min(conf, 0.25)
    return GeoRef(crs if crs is not None and crs.isValid() else None, source, conf, ins, scale, (0.0, 0.0),
                  [n for n in notes if n])


# ---------------------------------------------------------------------------
# public API: read
# ---------------------------------------------------------------------------
def read_georef(dxf_path: str, prj_path: Optional[str] = None, source_path: Optional[str] = None,
                use_heuristics: bool = True) -> GeoRef:
    """
    Recover CRS, drawing units and local offset of a DXF.
    Priority: our XRECORD > GEODATA > .prj sidecar > $INSUNITS + CadInteropManager heuristics.
    ``source_path``: original file (e.g. the DWG) whose name feeds the heuristic hints when
    ``dxf_path`` is a temporary conversion.
    """
    global last_error
    last_error = ""
    if not dxf_path or not os.path.exists(dxf_path):
        _set_error(f"Fichier DXF introuvable : {dxf_path}")
        return GeoRef(None, "none", 0.0, 0, 1.0, (0.0, 0.0), [last_error])
    try:
        raw = _raw_from_path(dxf_path)
    except Exception as e:
        _set_error(f"Lecture du géoréférencement impossible : {e}")
        raw = {"xrecord": None, "geodata": None, "insunits": None}
    return _resolve(raw, dxf_path, prj_path, source_path, use_heuristics)


def read_georef_from_doc(doc, dxf_path: Optional[str] = None, prj_path: Optional[str] = None,
                         use_heuristics: bool = False) -> GeoRef:
    """Same as read_georef for an already loaded ezdxf document."""
    return _resolve(_raw_from_doc(doc), dxf_path, prj_path, None, use_heuristics and bool(dxf_path))


def _resolve(raw: dict, dxf_path: Optional[str], prj_path: Optional[str], source_path: Optional[str],
             use_heuristics: bool) -> GeoRef:
    ins_hdr = raw.get("insunits")
    extra: List[str] = []
    if raw.get("xrecord"):
        g = _georef_from_xrecord(_parse_xrecord(raw["xrecord"]), ins_hdr)
        if g is not None:
            if raw.get("geodata"):
                gd, _ = _georef_from_geodata(raw["geodata"], ins_hdr)
                if gd is not None and gd.authid != g.authid:
                    g.notes.append(f"GEODATA indique {gd.authid} : l'XRECORD ({g.authid}) fait foi.")
            return g
        extra.append(f"XRECORD {XRECORD_NAME} présent mais illisible.")
    if raw.get("geodata"):
        g, cs_id = _georef_from_geodata(raw["geodata"], ins_hdr)
        if g is not None:
            g.notes = extra + g.notes
            return g
        extra.append(f"GEODATA présent mais SCR non reconnu ({cs_id or 'définition vide'}).")
    if prj_path is None and dxf_path:
        prj_path = _default_prj_path(dxf_path)
        if source_path and not os.path.exists(prj_path):
            prj_path = _default_prj_path(source_path)
    if prj_path and os.path.exists(prj_path):
        g = _georef_from_prj(prj_path, ins_hdr)
        if g is not None:
            g.notes = extra + g.notes
            return g
    if use_heuristics and dxf_path:
        g = _georef_from_heuristics(dxf_path, source_path, ins_hdr)
        g.notes = extra + g.notes
        return g
    ins = ins_hdr if ins_hdr is not None else 0
    return GeoRef(None, "none", 0.0, ins, 1.0, (0.0, 0.0), extra + ["Aucun géoréférencement trouvé."])


# ---------------------------------------------------------------------------
# public API: write
# ---------------------------------------------------------------------------
def write_georef(doc, dxf_path: str, crs: QgsCoordinateReferenceSystem, offset=(0.0, 0.0),
                 insunits: int = 6, save: bool = False) -> bool:
    """
    Georeference an ezdxf document in place: $INSUNITS/$MEASUREMENT/$LUNITS, GEODATA
    (DXF R2010+), XRECORD QGIS_CAD_SUITE_GEOREF in the root dictionary and an ESRI
    .prj sidecar next to ``dxf_path``. The caller saves the document (or pass save=True).
    Geographic CRSs are written unitless ($INSUNITS=0, degrees).
    """
    global last_error
    last_error = ""
    try:
        import ezdxf  # noqa: F401  (availability check)
        from ezdxf.math import Vec3
    except ImportError:
        _set_error("Le module Python 'ezdxf' est requis pour géoréférencer un DXF.")
        return False
    if doc is None or crs is None or not crs.isValid():
        _set_error("Géoréférencement impossible : document ou SCR invalide.")
        return False
    try:
        ox, oy = float(offset[0]), float(offset[1])
    except (TypeError, ValueError, IndexError):
        _set_error(f"Origine locale invalide : {offset!r}")
        return False
    geographic = crs.isGeographic()
    ins = 0 if geographic else int(insunits)
    if not geographic and insunits_to_metres(ins) is None:
        ins = 6
    unit_scale = _unit_scale_for(crs, ins)
    authid = crs.authid()
    wkt2 = crs_to_wkt2(crs)

    try:
        doc.header["$INSUNITS"] = ins
        doc.header["$MEASUREMENT"] = 0 if ins in _IMPERIAL_CODES else 1
        doc.header["$LUNITS"] = 2
    except Exception as e:
        _set_error(f"Écriture des unités d'en-tête impossible : {e}")
        return False

    # Authoritative copy for our reader.
    try:
        tags = [
            (1, XRECORD_VERSION),
            (1, "authid"), (1, authid or ""),
            (1, "description"), (1, crs.description() or ""),
            (1, "offset_x"), (40, ox),
            (1, "offset_y"), (40, oy),
            (1, "insunits"), (70, ins),
            (1, "unit_scale"), (40, unit_scale),
            (1, "units"), (1, "degree" if geographic else QgsUnitTypes.toString(crs.mapUnits())),
            (1, "wkt2"),
        ]
        tags += [(3, wkt2[i:i + 250]) for i in range(0, len(wkt2), 250)] or [(3, "")]
        root = doc.rootdict
        xr = root.get(XRECORD_NAME)
        if xr is None or xr.dxftype() != "XRECORD":
            if xr is not None:
                root.discard(XRECORD_NAME)
            xr = root.add_xrecord(XRECORD_NAME)
        xr.reset(tags)
    except Exception as e:
        _set_error(f"Écriture de l'XRECORD {XRECORD_NAME} impossible : {e}")
        return False

    # GEODATA (AutoCAD geolocation).
    try:
        from ezdxf.lldxf.const import DXF2010
        if doc.dxfversion >= DXF2010:
            msp = doc.modelspace()
            gd = msp.get_geodata() or msp.new_geodata()
            d = gd.dxf
            d.version = 2
            # Same layout as AutoCAD GEOGRAPHICLOCATION: the reference point is a round
            # lon/lat inside the CRS area of use, the design point its WCS position
            # (true = wcs * scale + offset), north = meridian convergence there.
            scale_w = 1.0 if geographic or not unit_scale else unit_scale
            bb = crs.bounds()
            lon0 = round(bb.center().x(), 1) if not bb.isNull() else 0.0
            lat0 = round(bb.center().y(), 1) if not bb.isNull() else 0.0
            north = (0.0, 1.0)
            if geographic:
                d.coordinate_type = gd.GEOGRAPHIC
                if (ox, oy) != (0.0, 0.0):
                    lon0, lat0 = round(ox, 2), round(oy, 2)
                rx, ry = lon0, lat0
            else:
                geo = _geo_tools(crs)
                if geo is None:
                    raise RuntimeError("transformation WGS 84 indisponible")
                d.coordinate_type = gd.PROJECTED_GRID
                if (ox, oy) != (0.0, 0.0):
                    # Reference near the data so the design point stays small too.
                    lon_o, lat_o = geo[1](ox, oy)
                    if math.isfinite(lon_o) and math.isfinite(lat_o):
                        lon0, lat0 = round(lon_o, 2), round(lat_o, 2)
                rx, ry = geo[0](lon0, lat0)
                north = _grid_north(geo, lon0, lat0) or north
            d.design_point = Vec3((rx - ox) / scale_w, (ry - oy) / scale_w, 0.0)
            d.reference_point = Vec3(lon0, lat0, 0.0)
            metres = insunits_to_metres(ins)
            d.horizontal_unit_scale = 1.0 if geographic or metres is None else metres
            d.horizontal_units = ins if ins else 6
            d.vertical_unit_scale = d.horizontal_unit_scale
            d.vertical_units = d.horizontal_units
            d.up_direction = Vec3(0, 0, 1)
            d.north_direction = north
            d.scale_estimation_method = gd.NONE
            d.user_scale_factor = 1.0
            d.sea_level_correction = 0
            d.sea_level_elevation = 0.0
            gd.coordinate_system_definition = build_cs_definition_xml(crs)
        else:
            last_error = ("GEODATA non écrit : le DXF doit être en version R2010 ou plus récente "
                          f"(actuelle : {doc.dxfversion}). XRECORD et .prj écrits.")
            _log(last_error, Qgis.Warning)
    except Exception as e:
        _set_error(f"Écriture de l'objet GEODATA impossible : {e}")
        return False

    if dxf_path:
        try:
            with open(_default_prj_path(dxf_path), "w", encoding="utf-8", newline="") as fh:
                fh.write(crs_to_esri_wkt(crs))
        except OSError as e:
            _set_error(f"Écriture du fichier .prj impossible : {e}")
            return False
        if save:
            try:
                doc.saveas(dxf_path)
            except Exception as e:
                _set_error(f"Enregistrement du DXF impossible : {e}")
                return False
    return True


# ---------------------------------------------------------------------------
# public API: apply to a layer
# ---------------------------------------------------------------------------
def apply_georef_to_layer(layer: QgsVectorLayer, georef: GeoRef) -> bool:
    """
    Bring drawing coordinates to true CRS coordinates in place
    (x*unit_scale + offset, Z scaled by unit_scale) and set the layer CRS.
    In an edit session the changes go through the edit buffer (undoable).
    """
    if layer is None or not layer.isValid() or georef is None:
        _set_error("Couche ou géoréférencement invalide.")
        return False
    s = float(georef.unit_scale or 1.0)
    ox, oy = float(georef.offset[0]), float(georef.offset[1])
    ok = True
    if not (s == 1.0 and ox == 0.0 and oy == 0.0):
        from qgis.PyQt.QtGui import QTransform
        t = QTransform(s, 0.0, 0.0, s, ox, oy)
        changes = {}
        for f in layer.getFeatures():
            g = f.geometry()
            if g is None or g.isNull():
                continue
            g.transform(t, 0.0, s, 0.0, 1.0)
            changes[f.id()] = g
        if changes:
            if layer.isEditable():
                layer.beginEditCommand("Géoréférencement CAO")
                for fid, g in changes.items():
                    ok = layer.changeGeometry(fid, g) and ok
                if ok:
                    layer.endEditCommand()
                else:
                    layer.destroyEditCommand()
            else:
                ok = bool(layer.dataProvider().changeGeometryValues(changes))
            if not ok:
                _set_error(f"Échec de la transformation des géométries de « {layer.name()} ».")
    if georef.crs is not None and georef.crs.isValid():
        layer.setCrs(georef.crs)
    layer.updateExtents()
    layer.triggerRepaint()
    return ok


__all__ = [
    "GeoRef",
    "XRECORD_NAME",
    "read_georef",
    "read_georef_from_doc",
    "write_georef",
    "insunits_to_metres",
    "suggest_local_offset",
    "apply_georef_to_layer",
    "build_cs_definition_xml",
    "crs_to_wkt2",
    "crs_to_esri_wkt",
    "last_error",
]
