# -*- coding: utf-8 -*-
"""
CAD <-> GIS Interoperability manager for QGIS CAD Suite.
Supports:
- DWG / DXF import with layer grouping and GeoPackage conversion.
- Compact DXF export (ezdxf: BLOCK definitions + INSERTs, see dxf_block_export.py),
  falling back to QgsDxfExport with CAD layer mapping when ezdxf is unavailable.
- Print layout export to PDF.
"""

import os
import math
import json
import uuid
import datetime
import re
from typing import List, Optional, Union, Dict
from qgis.core import (
    QgsVectorLayer,
    QgsProject,
    QgsRectangle,
    QgsDxfExport,
    QgsLayoutExporter,
    QgsPrintLayout,
    QgsCoordinateReferenceSystem,
    QgsMessageLog,
    QgsFeatureRequest,
    QgsField,
    Qgis,
)

# Semantic Role Constants
CAD_ROLE_LINE = "LINE"
CAD_ROLE_GIS_ARROW = "GIS_ARROW"
CAD_ROLE_LEADER = "LEADER"
CAD_ROLE_SHARED_LEADER = "SHARED_LEADER"
CAD_ROLE_DIMENSION = "DIMENSION"
CAD_ROLE_BLOCK = "BLOCK_INSERT"
CAD_ROLE_TEXT = "TEXT"
CAD_ROLE_POLYGON = "POLYGON"
CAD_ROLE_POINT = "POINT"


def fix_cad_encoding(s: Optional[str]) -> str:
    """
    Fix mojibake or UTF-8 misinterpreted as CP1251 (Cyrillic), Latin-1, or CP1252
    in CAD text, attributes, and layer names.
    Properly decodes:
    - CP1251 misinterpretations: 'HypothГЁse' -> 'Hypothèse', 'Dalle bГ©ton' -> 'Dalle béton',
      'RГ©seau' -> 'Réseau', 'FonГ§age' -> 'Fonçage', 'BT projetГ©' -> 'BT projeté',
      'ArrГЄt' -> 'Arrêt', 'TronГ§ons' -> 'Tronçons', 'EnrobГ©' -> 'Enrobé'
    - Latin-1/CP1252 misinterpretations: 'projetÃ©' -> 'projeté', 'prÃ©sentation' -> 'présentation',
      'HypothÃ¨se' -> 'Hypothèse', 'ArrÃªt' -> 'Arrêt', 'Branchement Ã ' -> 'Branchement à',
      'Ã˜200' -> 'Ø200'
    """
    if not s:
        return ""
    if not isinstance(s, str):
        s = str(s)

    # 1. Cyrillic mojibake check (UTF-8 bytes decoded as CP1251)
    if any("\u0400" <= c <= "\u04ff" for c in s):
        try:
            s = s.encode("cp1251").decode("utf-8")
        except (UnicodeDecodeError, UnicodeEncodeError):
            pass

    # 2. Latin-1 / CP1252 mojibake check (UTF-8 bytes decoded as Latin-1 or CP1252)
    if any(m in s for m in ("Ã", "Â", "â", "\xa0", "\x98")):
        try:
            s = s.encode("latin1").decode("utf-8")
        except (UnicodeDecodeError, UnicodeEncodeError):
            try:
                s = s.encode("cp1252").decode("utf-8")
            except (UnicodeDecodeError, UnicodeEncodeError):
                pass

    # 3. Direct replacement fallback for any residual / edge-case corrupt patterns
    replacements = {
        "ГЁ": "è",
        "Г©": "é",
        "Г§": "ç",
        "ГЄ": "ê",
        "Г ": "à",
        "Г®": "î",
        "ГЇ": "ï",
        "Гґ": "ô",
        "Г»": "û",
        "Г№": "ù",
        "В°": "°",
        "Ã©": "é",
        "Ã¨": "è",
        "Ã§": "ç",
        "Ãª": "ê",
        "Ã ": "à",
        "Ã®": "î",
        "Ã¯": "ï",
        "Ã´": "ô",
        "Ã»": "û",
        "Ã¹": "ù",
        "Ã˜": "Ø",
        "Ã¸": "ø",
        "â€™": "’",
        "â‚¬": "€",
    }
    for bad, good in replacements.items():
        if bad in s:
            s = s.replace(bad, good)

    return s


# Default CAD text height (map units) when the DXF style string carries none.
CAD_DEFAULT_TEXT_HEIGHT = 0.70
# AutoCAD text height = cap height; QGIS font size = em size (cap height ~0.7 em).
CAD_TEXT_EM_FACTOR = 1.4


def _field_type(kind: str):
    """
    Return a field type usable with QgsField(name, type) on QGIS 3 (QVariant.Type)
    and QGIS 4 / Qt6 (QMetaType.Type, ints and QVariant types are rejected).
    """
    try:
        from qgis.PyQt.QtCore import QMetaType
        mt = {
            "string": QMetaType.Type.QString,
            "double": QMetaType.Type.Double,
            "int": QMetaType.Type.Int,
        }[kind]
        QgsField("probe", mt)  # QGIS < 3.38 does not accept QMetaType
        return mt
    except Exception:
        from qgis.PyQt.QtCore import QVariant
        return {"string": QVariant.String, "double": QVariant.Double, "int": QVariant.Int}[kind]


def _dxf_header_value(dxf_path: str, var_name: str, max_lines: int = 20000) -> Optional[str]:
    """Read a $HEADER variable value from an ASCII DXF without parsing the whole file."""
    try:
        with open(dxf_path, "rb") as fh:
            prev = None
            want = False
            for i, raw in enumerate(fh):
                if i > max_lines:
                    break
                line = raw.strip().decode("latin-1", "replace")
                if want and prev is not None:
                    # value line follows its group-code line
                    if prev.strip().isdigit():
                        if int(prev) != 9:
                            return line
                        return None
                if line == var_name:
                    want = True
                    prev = None
                    continue
                if line == "ENDSEC":
                    break
                if want:
                    prev = line
    except OSError:
        pass
    return None


def _dxf_gdal_encoding(dxf_path: str) -> Optional[str]:
    """
    DXF files from AutoCAD 2007+ (AC1021 and later, including all ODA conversions)
    are always UTF-8, but GDAL still honours the legacy $DWGCODEPAGE header and
    produces mojibake (e.g. 'Ø200' -> 'Г200'). Return the encoding GDAL must use,
    or None to let GDAL decide from $DWGCODEPAGE (pre-2007 files).
    """
    ver = _dxf_header_value(dxf_path, "$ACADVER") or ""
    if ver.upper().startswith("AC") and ver[2:].isdigit() and int(ver[2:]) >= 1021:
        return "UTF-8"
    return None


class _GdalConfig:
    """Context manager temporarily setting GDAL config options."""

    def __init__(self, **opts):
        self.opts = opts
        self.old = {}

    def __enter__(self):
        from osgeo import gdal
        for k, v in self.opts.items():
            self.old[k] = gdal.GetConfigOption(k)
            gdal.SetConfigOption(k, v)
        return self

    def __exit__(self, *exc):
        from osgeo import gdal
        for k, v in self.old.items():
            gdal.SetConfigOption(k, v)
        return False


def _parse_ogr_label_style(style: str):
    """
    Parse an OGR LABEL(...) feature style string -> (angle_deg, height, anchor).
    The text payload t:"..." is removed first so that its content can never be
    mistaken for a parameter (e.g. a text containing 'a:12' or 'Pentes:3').
    """
    import re
    angle, height, anchor = 0.0, None, 1
    if not style:
        return angle, height, anchor
    m = re.search(r"LABEL\((.*)\)", style)
    body = m.group(1) if m else style
    body = re.sub(r't:"(?:[^"\\]|\\.)*"', "", body)
    for key, val in re.findall(r"(?:^|,)\s*([a-z]+):([^,]*)", body):
        try:
            if key == "a":
                angle = float(val)
            elif key == "s":
                num = re.match(r"-?[0-9.]+(?:[eE][-+]?\d+)?", val)
                if num:
                    h = float(num.group(0))
                    unit = val[num.end():].strip()
                    # g = georeferenced (map) units; mm/pt are paper units (cannot be honoured in map units)
                    if unit in ("", "g", "m"):
                        height = h
                    elif unit == "cm":
                        height = h / 100.0
            elif key == "p":
                anchor = int(float(val))
        except ValueError:
            continue
    if height is not None and height <= 0:
        height = None
    return angle, height, anchor


def _ogr_to_qgs_geometry(ogr_geom):
    """Convert an OGR geometry to QgsGeometry (WKB fast path, WKT fallback)."""
    from qgis.core import QgsGeometry
    try:
        qg = QgsGeometry()
        qg.fromWkb(bytes(ogr_geom.ExportToIsoWkb()))
        if not qg.isNull():
            return qg
    except Exception:
        pass
    return QgsGeometry.fromWkt(ogr_geom.ExportToIsoWkt())


def _get_ogr_field(f, field_name: str):
    """Safely get OGR field value checking GetFieldIndex >= 0 to avoid GDAL crashes."""
    try:
        idx = f.GetFieldIndex(field_name)
        return f.GetField(idx) if idx >= 0 else None
    except Exception:
        return None


def _memory_layer(geom_type: str, crs: QgsCoordinateReferenceSystem, fields_spec: str, name: str) -> QgsVectorLayer:
    """
    Create a memory layer with an explicit, valid CRS without triggering QGIS's
    'unknown CRS' prompt (custom CRSs without an authid are assigned afterwards).
    """
    auth = crs.authid() if crs and crs.isValid() else ""
    uri = f"{geom_type}?" + (f"crs={auth}&" if auth else "") + fields_spec
    opts = QgsVectorLayer.LayerOptions()
    opts.skipCrsValidation = True
    lyr = QgsVectorLayer(uri, name, "memory", opts)
    if crs and crs.isValid() and lyr.crs() != crs:
        lyr.setCrs(crs)
    return lyr


class SyncSummary(dict):
    """
    Structured synchronization summary report holding updated count,
    conflicts, idempotency details, and errors.
    """
    def __init__(self, updated=0, created=0, skipped=0, conflicts=None, errors=None, details=None):
        conflicts = conflicts or []
        errors = errors or []
        details = details or []
        super().__init__(
            updated=updated,
            created=created,
            skipped=skipped,
            conflicts=conflicts,
            errors=errors,
            details=details,
        )
        self.updated = updated
        self.created = created
        self.skipped = skipped
        self.conflicts = conflicts
        self.errors = errors
        self.details = details

    def __int__(self):
        return self.updated

    def __bool__(self):
        return self.updated > 0 or len(self.conflicts) > 0 or len(self.errors) > 0

    def __ge__(self, other):
        return self.updated >= (int(other) if not isinstance(other, dict) else other.get("updated", 0))

    def __gt__(self, other):
        return self.updated > (int(other) if not isinstance(other, dict) else other.get("updated", 0))

    def __le__(self, other):
        return self.updated <= (int(other) if not isinstance(other, dict) else other.get("updated", 0))

    def __lt__(self, other):
        return self.updated < (int(other) if not isinstance(other, dict) else other.get("updated", 0))

    def __eq__(self, other):
        if isinstance(other, int):
            return self.updated == other
        return super().__eq__(other)


class CadInteropManager:
    """Manages high-fidelity CAD/GIS import and export workflows."""

    LOG_TAG = "QGIS CAD Suite :: Interop"

    # Semantic Roles
    CAD_ROLE_LINE = CAD_ROLE_LINE
    CAD_ROLE_GIS_ARROW = CAD_ROLE_GIS_ARROW
    CAD_ROLE_LEADER = CAD_ROLE_LEADER
    CAD_ROLE_SHARED_LEADER = CAD_ROLE_SHARED_LEADER
    CAD_ROLE_DIMENSION = CAD_ROLE_DIMENSION
    CAD_ROLE_BLOCK = CAD_ROLE_BLOCK
    CAD_ROLE_TEXT = CAD_ROLE_TEXT
    CAD_ROLE_POLYGON = CAD_ROLE_POLYGON
    CAD_ROLE_POINT = CAD_ROLE_POINT

    def __init__(self, project: Optional[QgsProject] = None):
        self.project = project or QgsProject.instance()

    # -------------------------------------------------------------
    # ODA File Converter Discovery & DWG Conversion
    # -------------------------------------------------------------
    @classmethod
    def find_oda_converter(cls) -> Optional[str]:
        """
        Locate ODAFileConverter executable on the local system.
        Checks QgsSettings and standard program directories.
        """
        import os
        from qgis.core import QgsSettings
        s = QgsSettings()
        saved = s.value("Dwg/odaConverterPath", "")
        if saved:
            if os.path.isfile(saved) and os.path.basename(saved).lower() == "odafileconverter.exe":
                return saved
            cand = os.path.join(saved, "ODAFileConverter.exe")
            if os.path.isfile(cand):
                return cand

        # Standard installation locations
        base_dirs = [
            r"C:\Program Files\ODA",
            r"C:\Program Files (x86)\ODA",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\ODA"),
        ]
        for b_dir in base_dirs:
            if os.path.isdir(b_dir):
                for root, _, files in os.walk(b_dir):
                    for f in files:
                        if f.lower() == "odafileconverter.exe":
                            full = os.path.join(root, f)
                            s.setValue("Dwg/odaConverterPath", os.path.dirname(full))
                            return full
        return None

    # Cache of DWG -> DXF conversions: {(abs_path, mtime, size): dxf_path}
    _dwg_conversion_cache: Dict[tuple, str] = {}
    _temp_dirs: List[str] = []
    # Last user-facing error message (French) produced by an import/export call.
    last_error: str = ""

    @classmethod
    def _set_error(cls, msg: str, level=None):
        cls.last_error = msg
        QgsMessageLog.logMessage(msg, cls.LOG_TAG, level if level is not None else Qgis.Critical)

    @classmethod
    def _cleanup_temp_dirs(cls):
        import shutil
        for d in list(cls._temp_dirs):
            shutil.rmtree(d, ignore_errors=True)
        cls._temp_dirs.clear()
        cls._dwg_conversion_cache.clear()

    @classmethod
    def convert_dwg_to_dxf(cls, dwg_path: str) -> Optional[str]:
        """
        Convert AutoCAD DWG to DXF using ODA File Converter in background.
        Returns the path to the converted DXF file in a private temp directory
        (cleaned up when QGIS exits). Conversions are cached per file version so
        CRS detection and import do not convert the same drawing twice.
        """
        import os
        import shutil
        import subprocess
        import tempfile
        import atexit

        if not dwg_path or not os.path.exists(dwg_path):
            cls._set_error(f"Fichier DWG introuvable : {dwg_path}")
            return None

        abs_path = os.path.abspath(dwg_path)
        st = os.stat(abs_path)
        key = (os.path.normcase(abs_path), st.st_mtime, st.st_size)
        cached = cls._dwg_conversion_cache.get(key)
        if cached and os.path.exists(cached):
            return cached

        oda_exe = cls.find_oda_converter()
        if not oda_exe:
            cls._set_error(
                "ODA File Converter introuvable. Installez ODA File Converter (gratuit) "
                "ou enregistrez le dessin au format DXF pour l'importer.",
                Qgis.Warning,
            )
            return None

        # Work in a private, unique directory: no stale DXF from a previous run can be
        # picked up, and paths with spaces/accents never reach the ODA filter argument.
        if not cls._temp_dirs:
            atexit.register(cls._cleanup_temp_dirs)
        work_dir = tempfile.mkdtemp(prefix="qgis_cad_suite_dwg_")
        cls._temp_dirs.append(work_dir)
        in_dir = os.path.join(work_dir, "in")
        out_dir = os.path.join(work_dir, "out")
        os.makedirs(in_dir)
        os.makedirs(out_dir)
        try:
            shutil.copy2(abs_path, os.path.join(in_dir, "drawing.dwg"))
        except OSError as e:
            cls._set_error(f"Impossible de copier le DWG pour conversion : {e}")
            return None

        # ODAFileConverter <Input Folder> <Output Folder> <Output Version> <Output File Type> <Recurse> <Audit> [filter]
        cmd = [oda_exe, in_dir, out_dir, "ACAD2018", "DXF", "0", "1", "drawing.dwg"]
        # Large drawings need much more than 30 s: allow ~10 s per MB (min 120 s).
        timeout = max(120, int(st.st_size / (1024 * 1024) * 10))
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=creationflags)
            dxf_path = os.path.join(out_dir, "drawing.dxf")
            if os.path.exists(dxf_path) and os.path.getsize(dxf_path) > 0:
                QgsMessageLog.logMessage(
                    f"Conversion DWG -> DXF réussie : {os.path.basename(dwg_path)} ({os.path.getsize(dxf_path)} octets)",
                    cls.LOG_TAG,
                    Qgis.Info,
                )
                cls._dwg_conversion_cache[key] = dxf_path
                return dxf_path
            err = (res.stderr or b"").decode("utf-8", "replace").strip()
            cls._set_error(f"Échec de la conversion ODA du DWG (code {res.returncode}) : {err or 'aucun DXF produit'}")
        except subprocess.TimeoutExpired:
            cls._set_error(f"Conversion ODA interrompue après {timeout} s (dessin trop volumineux ?).")
        except Exception as e:
            cls._set_error(f"Exception lors de la conversion ODA : {e}")

        return None

    @classmethod
    def is_annotation_cad_layer(cls, layer_name: str) -> bool:
        """Check if CAD layer name belongs to annotations, dimensions, titles, or habillage."""
        l_low = fix_cad_encoding(str(layer_name or "")).lower()
        return any(k in l_low for k in [
            "habillage", "texte", "text", "annot", "cote", "dim", "titre",
            "recolement", "récolement", "coupe", "defpoints", "cartouche",
            "altitudes", "pentes", "legende", "légende", "profil", "cadre"
        ])

    @classmethod
    def apply_cad_symbology(
        cls,
        layer: QgsVectorLayer,
        geom_type: str,
        cad_layer_styles: Optional[Dict[str, dict]] = None,
    ):
        """
        Apply high-contrast, professional AutoCAD dark theme symbology:
        - Network lines: ByLayer categorized renderer preserving true CAD colors extracted from DXF
          (Red for Gravitaire, Magenta for Branchements, Cyan for AEP, Green for Telecom/Fibre),
          realistic lineweights (0.9mm for main pipes, 0.55mm for branches), dashed utility styles,
          and NO layer-name text clutter on lines!
        - Annotation frames & leaders: white 0.30mm lines matching AutoCAD habillage boxes and arrows.
        - Text annotations: invisible size 0 marker, rotated typography in MapUnits with dark halo buffer.
        - Block insertions: red circular symbols for regard manholes and cyan markers for network junctions.
        - Hatches: 100% transparent fill (Qt.NoBrush), subtle dashed border (zero fake blue polygons!).
        """
        try:
            from qgis.core import (
                QgsCategorizedSymbolRenderer,
                QgsRendererCategory,
                QgsLineSymbol,
                QgsFillSymbol,
                QgsMarkerSymbol,
                QgsSingleSymbolRenderer,
                QgsPalLayerSettings,
                QgsTextFormat,
                QgsTextBufferSettings,
                QgsVectorLayerSimpleLabeling,
                QgsProperty,
            )
            from ..compat import QColor

            if geom_type in ("LineString", "Lignes", "Lines", "NetworkLines", "Reseaux"):
                f_idx = layer.fields().indexFromName("Layer")
                if f_idx >= 0:
                    vals = [v for v in layer.uniqueValues(f_idx) if v is not None and str(v).strip()]
                    if vals:
                        cad_palette = [
                            QColor("#ffffff"), QColor("#00e5ff"), QColor("#ffff00"),
                            QColor("#00ff66"), QColor("#ff007f"), QColor("#ff9900"),
                            QColor("#3399ff"), QColor("#cc66ff"), QColor("#66ffcc"),
                            QColor("#ff5555"), QColor("#ffee88"), QColor("#20b2aa"),
                            QColor("#ff7f50"), QColor("#a6e22e"), QColor("#88a0b8"),
                            QColor("#f92672"),
                        ]
                        cats = []
                        for i, v in enumerate(vals):
                            v_str = str(v)
                            clean_v = fix_cad_encoding(v_str)
                            v_low = clean_v.lower()
                            st_info = cad_layer_styles.get(clean_v, {}) if cad_layer_styles else {}
                            if not st_info and cad_layer_styles:
                                st_info = cad_layer_styles.get(v, {})
                            col_hex = st_info.get("color")
                            if not col_hex or col_hex == "#000000":
                                if any(k in v_low for k in ["gravitaire", "refoulement", "regard", "bt", "ht", "cl", "canalisation"]):
                                    col_hex = "#ff0000"
                                elif "branchement" in v_low:
                                    col_hex = "#ff00ff"
                                elif "aep" in v_low or "irrigation" in v_low:
                                    col_hex = "#00ffff"
                                elif any(k in v_low for k in ["orange", "fibre", "vis"]):
                                    col_hex = "#00ff00"
                                elif "ep" in v_low:
                                    col_hex = "#0000ff"
                                else:
                                    col_hex = cad_palette[i % len(cad_palette)].name()

                            # Authentic AutoCAD lineweights
                            if any(k in v_low for k in ["gravitaire", "refoulement", "canalisation", "collecteur"]):
                                lwidth = "0.90"
                            elif "branchement" in v_low:
                                lwidth = "0.55"
                            elif any(k in v_low for k in ["dt ", "aep", "orange", "fibre", "bt", "ht", "ep"]):
                                lwidth = "0.45"
                            else:
                                lwidth = "0.30"

                            is_dashed = st_info.get("is_dashed", False) or ("dt " in v_low)
                            lstyle = "dash" if is_dashed else "solid"
                            sym = QgsLineSymbol.createSimple({'line_color': col_hex, 'line_width': lwidth, 'line_style': lstyle})
                            cats.append(QgsRendererCategory(v, sym, clean_v))
                        layer.setRenderer(QgsCategorizedSymbolRenderer("Layer", cats))
                    else:
                        sym = QgsLineSymbol.createSimple({'line_color': '#ff0000', 'line_width': '0.90'})
                        layer.setRenderer(QgsSingleSymbolRenderer(sym))
                else:
                    sym = QgsLineSymbol.createSimple({'line_color': '#ff0000', 'line_width': '0.90'})
                    layer.setRenderer(QgsSingleSymbolRenderer(sym))

                # Physical network lines must NEVER be cluttered with layer-name text labels!
                # However, if this is an interactive CAD drafting layer with Note / MLEADER fields, enable Note labeling!
                field_names = [f.name() for f in layer.fields()]
                # Only sample a few features (never materialise a large layer in memory).
                has_notes = any(f in field_names for f in ("Note", "GIS_Ref")) or any(
                    cls.is_leader_or_annotated_arrow(feat)
                    for feat in layer.getFeatures(QgsFeatureRequest().setLimit(10))
                )
                if has_notes and ("Note" in field_names or "Text" in field_names):
                    pal = QgsPalLayerSettings()
                    pal.fieldName = "Note" if "Note" in field_names else "Text"
                    pal.enabled = True
                    if hasattr(Qgis, "LabelPlacement") and hasattr(Qgis.LabelPlacement, "Line"):
                        pal.placement = Qgis.LabelPlacement.Line
                    elif hasattr(QgsPalLayerSettings, "Line"):
                        pal.placement = QgsPalLayerSettings.Line
                    t_format = QgsTextFormat()
                    t_format.setSize(0.70)
                    t_format.setColor(QColor("#ffffff"))
                    buf = QgsTextBufferSettings()
                    buf.setEnabled(True)
                    buf.setSize(0.12)
                    buf.setColor(QColor("#161b22"))
                    t_format.setBuffer(buf)
                    pal.setFormat(t_format)
                    layer.setLabeling(QgsVectorLayerSimpleLabeling(pal))
                    layer.setLabelsEnabled(True)
                else:
                    layer.setLabelsEnabled(False)

            elif geom_type in ("AnnotLines", "Cadres", "Flèches", "Habillage"):
                # AutoCAD annotation frames, boxes, and leader lines:
                # Dual-layer symbol with subtle dark casing (#161b22, 0.55mm) and crisp white core (#ffffff, 0.30mm).
                # Guarantees maximum legibility on both dark AutoCAD canvas AND light/satellite QGIS canvas!
                from qgis.core import QgsSimpleLineSymbolLayer
                sym = QgsLineSymbol()
                casing = QgsSimpleLineSymbolLayer(QColor("#161b22"), 0.55)
                core = QgsSimpleLineSymbolLayer(QColor("#ffffff"), 0.30)
                sym.changeSymbolLayer(0, casing)
                sym.appendSymbolLayer(core)
                layer.setRenderer(QgsSingleSymbolRenderer(sym))
                layer.setLabelsEnabled(False)

            elif geom_type in ("Polygon", "Surfaces", "Hatch", "Hachures"):
                # ZERO FAKE SOLID POLYGONS: Hatches must NEVER have solid/blue fill obscuring CAD drawings!
                sym = QgsFillSymbol.createSimple({
                    'color': '0,0,0,0',
                    'outline_color': '#557799',
                    'outline_width': '0.25',
                    'outline_style': 'dash'
                })
                layer.setRenderer(QgsSingleSymbolRenderer(sym))
                layer.setLabelsEnabled(False)

            elif geom_type in ("Block", "Blocs", "BLOCK_INSERT"):
                # AutoCAD Block Reference: Red circle for main regards (EU, EP), Blue circle for branchements (BR)
                sym = QgsMarkerSymbol.createSimple({
                    'name': 'circle',
                    'color': '#ff0000',
                    'size': '3.4',
                    'outline_color': '#ffffff',
                    'outline_width': '0.6'
                })
                field_names = [f.name() for f in layer.fields()]
                if "Nom_Regard" in field_names:
                    # Branchements (BR...) in blue, main regards in red. The data-defined key must be
                    # the FillColor property (QGIS 3: PropertyFillColor, QGIS 4: Property.FillColor),
                    # never a raw int (1 is the *angle* property).
                    try:
                        from qgis.core import QgsSymbolLayer
                        prop_enum = getattr(QgsSymbolLayer, "Property", None)
                        fill_key = getattr(prop_enum, "FillColor", None) if prop_enum is not None else None
                        if fill_key is None:
                            fill_key = getattr(QgsSymbolLayer, "PropertyFillColor", None)
                        if fill_key is not None:
                            sym.symbolLayer(0).setDataDefinedProperty(
                                fill_key,
                                QgsProperty.fromExpression(
                                    "CASE WHEN coalesce(\"Nom_Regard\", '') ILIKE 'BR%' "
                                    "THEN '#00a2ff' ELSE '#ff2222' END"
                                ),
                            )
                    except Exception:
                        pass
                layer.setRenderer(QgsSingleSymbolRenderer(sym))
                layer.setLabelsEnabled(False)

            elif geom_type in ("CivilAnnot", "Callouts", "HabillageCallout"):
                # Dedicated Civil Regard Callouts:
                # White framed rectangular callout box with authentic leader line pointing to regard circle!
                sym = QgsMarkerSymbol.createSimple({
                    'name': 'circle',
                    'size': '0.0',
                    'color': '0,0,0,0',
                    'outline_color': '0,0,0,0'
                })
                layer.setRenderer(QgsSingleSymbolRenderer(sym))

                # Cartographic charter (AGENTS.md §2): Calibri 8.5 pt bold #141414, white 1.2 mm
                # halo, SimpleLineCallout 0.35 mm #282828 anchored on the regard.
                from ..styles_layout.label_styles import charter_label_settings
                pal = charter_label_settings("Text", is_expression=False, geometry="point", distance_mm=3.0)
                pal.displayAll = True
                if hasattr(pal, "obstacleSettings"):
                    pal.obstacleSettings().setIsObstacle(False)
                layer.setLabeling(QgsVectorLayerSimpleLabeling(pal))
                layer.setLabelsEnabled(True)

            elif geom_type in ("Text", "Étiquettes", "Texte"):
                # Pure text annotation: INVISIBLE point marker (size 0.0) so no yellow crosses appear!
                sym = QgsMarkerSymbol.createSimple({
                    'name': 'circle',
                    'size': '0.0',
                    'color': '0,0,0,0',
                    'outline_color': '0,0,0,0'
                })
                layer.setRenderer(QgsSingleSymbolRenderer(sym))

                field_names = [f.name() for f in layer.fields()]
                pal = QgsPalLayerSettings()
                pal.fieldName = "Text" if "Text" in field_names else ([f for f in field_names if "text" in f.lower()] or ["cad_id"])[0]
                pal.enabled = True
                pal.displayAll = True
                if hasattr(pal, "obstacleSettings"):
                    pal.obstacleSettings().setIsObstacle(False)
                # CAD texts are anchored exactly on their insertion point: use OverPoint +
                # data-defined position so that DXF alignment (Hali/Vali) and rotation are
                # honoured around the insertion point (QGIS ignores data-defined alignment
                # unless the label position is data-defined too).
                if hasattr(Qgis, "LabelPlacement") and hasattr(Qgis.LabelPlacement, "OverPoint"):
                    pal.placement = Qgis.LabelPlacement.OverPoint
                elif hasattr(QgsPalLayerSettings, "OverPoint"):
                    pal.placement = QgsPalLayerSettings.OverPoint

                # Charter typography (Calibri bold #141414 + white halo, AGENTS.md §2) while the
                # size stays in map units so the drawing's own text heights are honoured.
                from ..styles_layout.label_styles import apply_cad_text_charter_format
                apply_cad_text_charter_format(pal, CAD_DEFAULT_TEXT_HEIGHT)

                props = QgsPalLayerSettings.Property
                ddp = pal.dataDefinedProperties()
                prop_rot = getattr(props, "LabelRotation", None) or getattr(props, "Rotation", None)
                if prop_rot is not None and "Angle" in field_names:
                    # DXF angles are counter-clockwise, QGIS label rotation is clockwise.
                    ddp.setProperty(prop_rot, QgsProperty.fromExpression('-coalesce("Angle", 0)'))
                prop_size = getattr(props, "Size", None)
                if prop_size is not None and "Height" in field_names:
                    # AutoCAD text height is the cap height; a QGIS font size is the em size
                    # (cap height ~0.7 em for standard fonts) -> scale to keep CAD proportions.
                    ddp.setProperty(prop_size, QgsProperty.fromExpression(
                        f'coalesce("Height", {CAD_DEFAULT_TEXT_HEIGHT}) * {CAD_TEXT_EM_FACTOR}'
                    ))
                if "Anchor" in field_names and hasattr(props, "PositionX") and hasattr(props, "Hali"):
                    ddp.setProperty(props.PositionX, QgsProperty.fromExpression("x($geometry)"))
                    ddp.setProperty(props.PositionY, QgsProperty.fromExpression("y($geometry)"))
                    ddp.setProperty(props.Hali, QgsProperty.fromExpression(
                        "CASE WHEN \"Anchor\" IN (2,5,8,11) THEN 'Center' "
                        "WHEN \"Anchor\" IN (3,6,9,12) THEN 'Right' ELSE 'Left' END"
                    ))
                    ddp.setProperty(props.Vali, QgsProperty.fromExpression(
                        "CASE WHEN \"Anchor\" IN (4,5,6) THEN 'Half' "
                        "WHEN \"Anchor\" IN (7,8,9) THEN 'Top' "
                        "WHEN \"Anchor\" IN (1,2,3) THEN 'Bottom' ELSE 'Base' END"
                    ))
                pal.setDataDefinedProperties(ddp)

                layer.setLabeling(QgsVectorLayerSimpleLabeling(pal))
                layer.setLabelsEnabled(True)

            elif geom_type in ("Point", "Points"):
                field_names_lower = [f.name().lower() for f in layer.fields()]
                if "block_name" in field_names_lower:
                    sym = QgsMarkerSymbol.createSimple({'name': 'circle', 'color': '#ff0000', 'size': '3.2', 'outline_color': '#ffffff', 'outline_width': '0.5'})
                elif "text" in field_names_lower:
                    sym = QgsMarkerSymbol.createSimple({'name': 'circle', 'size': '0.0', 'color': '0,0,0,0', 'outline_color': '0,0,0,0'})
                else:
                    sym = QgsMarkerSymbol.createSimple({'name': 'cross_fill', 'color': '#ffd700', 'size': '2.2', 'outline_color': '#ffffff'})
                layer.setRenderer(QgsSingleSymbolRenderer(sym))

            layer.triggerRepaint()
        except Exception as e:
            QgsMessageLog.logMessage(f"Erreur symbologie CAO: {e}", cls.LOG_TAG, Qgis.Warning)

    # -------------------------------------------------------------
    # Intelligent CRS Detection & Coordinate Analysis Heuristics
    # -------------------------------------------------------------
    # French projections recognised by name in file/folder names (token match only).
    _CRS_NAME_HINTS = [
        (r"cc4[2-9]|cc50", None),  # resolved dynamically to EPSG:39xx
        (r"m[eé]ru|oise|beauvais|creil|senlis|compi[eè]gne"
         r"|paris|rouen|caen|[eé]vreux|normandie|ile[ _-]?de[ _-]?france|île[ _-]?de[ _-]?france",
         ("EPSG:3949", "RGF93 v1 / CC49 (Île-de-France / Normandie / Oise)")),
        (r"lille|dunkerque|calais|arras|pas[ _-]?de[ _-]?calais|amiens|somme",
         ("EPSG:3950", "RGF93 v1 / CC50 (Nord / Picardie)")),
        (r"rennes|brest|bretagne", ("EPSG:3948", "RGF93 v1 / CC48 (Bretagne / Centre-Nord)")),
        (r"dijon|nantes|bourgogne", ("EPSG:3947", "RGF93 v1 / CC47 (Bourgogne / Pays de la Loire)")),
        (r"lyon|rh[oô]ne", ("EPSG:3946", "RGF93 v1 / CC46 (Rhône-Alpes)")),
        (r"bordeaux|aquitaine", ("EPSG:3945", "RGF93 v1 / CC45 (Aquitaine)")),
        (r"toulouse|montpellier|occitanie|paca|provence", ("EPSG:3944", "RGF93 v1 / CC44 (Occitanie / Provence)")),
        (r"marseille|bastia|haute[ _-]?corse", ("EPSG:3943", "RGF93 v1 / CC43 (Marseille / Haute-Corse)")),
        (r"ajaccio|corse[ _-]?du[ _-]?sud", ("EPSG:3942", "RGF93 v1 / CC42 (Corse-du-Sud)")),
        # Bare EPSG numbers only with an "epsg" prefix ("lot 4326.dwg" is not WGS 84).
        (r"lambert[ _-]?93|l93|epsg[ _:-]?2154", ("EPSG:2154", "RGF93 v1 / Lambert-93")),
        (r"lambert[ _-]?(?:ii|2)[ _-]?(?:e|etendu|étendu)?|epsg[ _:-]?27572", ("EPSG:27572", "NTF (Paris) / Lambert II étendu")),
        (r"utm[ _-]?30|epsg[ _:-]?(?:32630|25830)", ("EPSG:32630", "WGS 84 / UTM zone 30N")),
        (r"utm[ _-]?31|epsg[ _:-]?(?:32631|25831)", ("EPSG:32631", "WGS 84 / UTM zone 31N")),
        (r"utm[ _-]?32|epsg[ _:-]?(?:32632|25832)", ("EPSG:32632", "WGS 84 / UTM zone 32N")),
        (r"wgs[ _-]?84|epsg[ _:-]?4326", ("EPSG:4326", "WGS 84 (GPS / Géographique)")),
        (r"pseudo[ _-]?mercator|epsg[ _:-]?3857", ("EPSG:3857", "WGS 84 / Pseudo-Mercator")),
    ]

    @classmethod
    def _crs_hint_from_path(cls, file_path: str):
        import os
        import re
        raw_text = (os.path.basename(file_path) + " " + os.path.basename(os.path.dirname(file_path)))
        text = fix_cad_encoding(raw_text).lower()
        for pattern, crs_info in cls._CRS_NAME_HINTS:
            m = re.search(rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])", text)
            if m:
                if crs_info is None:
                    matched = m.group(0).lower()
                    m_zone = re.search(r"cc(4[2-9]|50)", matched)
                    if m_zone:
                        zone = int(m_zone.group(1))
                        return (f"EPSG:{3900 + zone}", f"RGF93 v1 / CC{zone}")
                    zone = int(re.search(r"\d+", matched).group(0))
                    return (f"EPSG:{3900 + zone}", f"RGF93 v1 / CC{zone}")
                return crs_info
        return None

    @classmethod
    def _sample_cad_coordinates(cls, dxf_path: str, max_features: int = 20000):
        """
        Return (median_x, median_y, robust QgsRectangle) of the drawing.
        Uses feature bbox centres and 2%-98% percentiles so that a few stray
        entities (block definitions at 0,0, far-away title blocks...) cannot
        drag the analysed centre into a wrong CRS zone.
        """
        from osgeo import gdal
        from qgis.core import QgsRectangle
        xs, ys = [], []
        gdal.PushErrorHandler("CPLQuietErrorHandler")
        try:
            ds = gdal.OpenEx(dxf_path, gdal.OF_VECTOR, open_options=["INLINE_BLOCKS=NO"])
            if ds is None:
                return None
            lyr = ds.GetLayerByName("entities") or ds.GetLayer(0)
            if lyr is None:
                return None
            n = lyr.GetFeatureCount()
            step = max(1, int(n / max_features)) if n and n > 0 else 1
            for i, f in enumerate(lyr):
                if i % step:
                    continue
                g = f.GetGeometryRef()
                if g is None or g.IsEmpty():
                    continue
                minx, maxx, miny, maxy = g.GetEnvelope()
                if not all(math.isfinite(v) for v in (minx, maxx, miny, maxy)):
                    continue
                xs.append((minx + maxx) / 2.0)
                ys.append((miny + maxy) / 2.0)
            ds = None
        except Exception as e:
            QgsMessageLog.logMessage(f"Analyse des coordonnées CAO impossible : {e}", cls.LOG_TAG, Qgis.Warning)
            return None
        finally:
            gdal.PopErrorHandler()
        if not xs:
            return None
        xs.sort()
        ys.sort()

        def pct(vals, p):
            return vals[min(len(vals) - 1, max(0, int(round(p * (len(vals) - 1)))))]

        rect = QgsRectangle(pct(xs, 0.02), pct(ys, 0.02), pct(xs, 0.98), pct(ys, 0.98))
        return pct(xs, 0.5), pct(ys, 0.5), rect

    @classmethod
    def _to_wgs84(cls, x: float, y: float, epsg: str):
        from qgis.core import QgsCoordinateTransform, QgsPointXY
        try:
            src = QgsCoordinateReferenceSystem(epsg)
            ct = QgsCoordinateTransform(src, QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
            p = ct.transform(QgsPointXY(x, y))
            if math.isfinite(p.x()) and math.isfinite(p.y()):
                return p.x(), p.y()
        except Exception:
            pass
        return None

    @classmethod
    def _crs_candidates_for_coords(cls, cx: float, cy: float, extent=None) -> list:
        """
        Return the list of (epsg, description, kind) CRSs for which the coordinates are
        geographically plausible. Each projected candidate is validated by inverse
        projecting the drawing centre to WGS 84 and checking it falls on its area of
        use (France / the CC zone's latitude band), which removes the classic
        Lambert-93 <-> CC4x confusion (e.g. Lambert-93 in Alsace looked like CC48).
        Candidates are ordered so the closest CC zone is priority #1.
        """
        FR_LON = (-5.8, 10.0)
        FR_LAT = (41.0, 51.6)

        def in_france(ll):
            return bool(ll) and FR_LON[0] <= ll[0] <= FR_LON[1] and FR_LAT[0] <= ll[1] <= FR_LAT[1]

        out = []
        cc_scored = []

        # CC42..CC50: X around 1.7e6, Y = (zone-41)*1e6 + 2e5 at the zone's central latitude
        if 900000 <= cx <= 2500000 and 500000 <= cy <= 9800000:
            for zone in range(42, 51):
                epsg = f"EPSG:{3900 + zone}"
                ll = cls._to_wgs84(cx, cy, epsg)
                if in_france(ll):
                    diff = abs(ll[1] - zone)
                    if diff <= 1.5:
                        cc_scored.append((diff, epsg, f"RGF93 v1 / CC{zone}", "cc"))

            # Sort by distance from zone's central latitude so closest zone is priority #1
            cc_scored.sort(key=lambda item: item[0])

            for _, epsg, desc, kind in cc_scored:
                out.append((epsg, desc, kind))

        if 0 <= cx <= 1400000 and 6000000 <= cy <= 7200000:
            ll = cls._to_wgs84(cx, cy, "EPSG:2154")
            if in_france(ll):
                out.append(("EPSG:2154", "RGF93 v1 / Lambert-93", "l93"))
        if 0 <= cx <= 1300000 and 1500000 <= cy <= 2800000:
            ll = cls._to_wgs84(cx, cy, "EPSG:27572")
            if in_france(ll):
                out.append(("EPSG:27572", "NTF (Paris) / Lambert II étendu", "l2e"))
        # UTM north (Europe): the zone cannot be inferred from easting/northing alone.
        if 160000 <= cx <= 840000 and 3900000 <= cy <= 6000000:
            out.append(("EPSG:32631", "WGS 84 / UTM zone 31N", "utm"))
        # Geographic degrees: only for small extents with fractional spans
        # (a local drawing 0..500 m is NOT WGS 84).
        if -180.0 <= cx <= 180.0 and -90.0 <= cy <= 90.0 and (abs(cx) > 1.0 or abs(cy) > 1.0):
            if extent is None or (extent.width() <= 5.0 and extent.height() <= 5.0
                                  and (extent.width() < 1.0 or extent.height() < 1.0)):
                out.append(("EPSG:4326", "WGS 84 (GPS / Géographique)", "geo"))
        return out

    @classmethod
    def detect_cad_crs_heuristics(
        cls,
        file_path: str,
        actual_dxf_path: Optional[str] = None,
    ) -> dict:
        """
        Analyze coordinates (X, Y) and file metadata to automatically identify
        the true Coordinate Reference System (CRS) with confidence score and reasoning.
        Supports:
        - French Conical Conformal 9 zones CC42..CC50 (EPSG:3942..3950)
        - RGF93 v1 / Lambert-93 (EPSG:2154)
        - NTF / Lambert II étendu (EPSG:27572)
        - WGS 84 / UTM 30N-32N (zone from file name, else 31N with low confidence)
        - WGS 84 (EPSG:4326) / Web Mercator (EPSG:3857, file name hint only)
        Local / unitless drawings (coordinates that match no georeferenced system)
        are flagged with ``is_local=True`` and a low confidence instead of being
        silently placed in a wrong CRS.
        """
        import os

        fn_crs = cls._crs_hint_from_path(file_path)

        target_dxf = actual_dxf_path
        if not target_dxf and file_path.lower().endswith(".dwg"):
            target_dxf = cls.convert_dwg_to_dxf(file_path)
        elif not target_dxf:
            target_dxf = file_path

        extent = None
        cx, cy = 0.0, 0.0
        has_coords = False
        candidates = []
        if target_dxf and os.path.exists(target_dxf):
            sample = cls._sample_cad_coordinates(target_dxf)
            if sample:
                cx, cy, extent = sample
                has_coords = True
                candidates = cls._crs_candidates_for_coords(cx, cy, extent)

        coord_crs = candidates[0][:2] if candidates else None
        coord_kind = candidates[0][2] if candidates else None
        is_local = has_coords and not candidates

        if coord_crs and fn_crs and coord_crs[0] == fn_crs[0]:
            chosen_epsg, chosen_desc = coord_crs
            confidence = 99
            reason = (
                f"Validation croisée optimale : les coordonnées (X={cx:.0f}, Y={cy:.0f}) "
                f"concordent avec '{chosen_desc}' et la mention dans le nom de fichier."
            )
        elif coord_kind == "utm" and fn_crs and "UTM" in fn_crs[1]:
            chosen_epsg, chosen_desc = fn_crs
            confidence = 95
            reason = f"Coordonnées UTM (X={cx:.0f}, Y={cy:.0f}) ; fuseau confirmé par le nom de fichier : {chosen_desc}."
        elif coord_crs and fn_crs and fn_crs[0] in [c[0] for c in candidates]:
            chosen_epsg, chosen_desc = fn_crs
            confidence = 95
            reason = f"Coordonnées (X={cx:.0f}, Y={cy:.0f}) compatibles avec '{chosen_desc}', confirmé par le nom de fichier."
        elif coord_crs:
            chosen_epsg, chosen_desc = coord_crs
            if coord_kind == "utm":
                confidence = 55
                reason = (
                    f"Coordonnées de type UTM (X={cx:.0f}, Y={cy:.0f}) : le fuseau ne peut pas être déduit "
                    f"des coordonnées, fuseau 31N proposé par défaut — à vérifier."
                )
            elif coord_kind == "geo":
                confidence = 70
                reason = f"Coordonnées en degrés décimaux (lon={cx:.5f}, lat={cy:.5f}) : WGS 84 probable."
            else:
                confidence = 92 if len(candidates) == 1 else 75
                reason = (
                    f"Détection métrique : coordonnées (X={cx:.0f}, Y={cy:.0f}) "
                    f"caractéristiques de la projection '{chosen_desc}' (validées par reprojection inverse)."
                )
            # A name hint only breaks ties between candidates the coordinates accept: it
            # never lowers the confidence nor flags the coordinates as incompatible.
        elif fn_crs and not is_local:
            chosen_epsg, chosen_desc = fn_crs
            confidence = 60
            reason = f"Indication textuelle identifiée dans le chemin ou nom du fichier : '{chosen_desc}'."
        else:
            proj_crs = QgsProject.instance().crs()
            if proj_crs.isValid() and not proj_crs.isGeographic() and proj_crs.authid():
                chosen_epsg, chosen_desc = proj_crs.authid(), proj_crs.description()
            else:
                chosen_epsg, chosen_desc = "EPSG:2154", "RGF93 v1 / Lambert-93 (SCR national français)"
            confidence = 25 if is_local else 40
            if is_local:
                reason = (
                    f"Coordonnées locales / non géoréférencées (X={cx:.1f}, Y={cy:.1f}) : aucun système "
                    f"géographique ne correspond. '{chosen_desc}' est proposé par défaut — vérifiez ou "
                    f"géoréférencez le dessin."
                )
                # Common CAD pitfall: projected coordinates drawn in millimetres.
                if cls._crs_candidates_for_coords(cx / 1000.0, cy / 1000.0):
                    reason += " Les coordonnées semblent exprimées en millimètres (x1000)."
            else:
                reason = "Aucune coordonnée exploitable : SCR par défaut proposé (à vérifier)."

        return {
            "crs": QgsCoordinateReferenceSystem(chosen_epsg),
            "epsg": chosen_epsg,
            "desc": chosen_desc,
            "confidence": confidence,
            "reason": reason,
            "extent": extent,
            "center_x": cx,
            "center_y": cy,
            "is_local": is_local,
            "candidates": [c[0] for c in candidates],
            "converted_dxf_path": target_dxf,
        }

    @classmethod
    def reproject_vector_layer(
        cls,
        layer: QgsVectorLayer,
        target_crs: QgsCoordinateReferenceSystem,
        layer_name: Optional[str] = None,
    ) -> Optional[QgsVectorLayer]:
        """
        Geometrically transform and reproject all features in a vector layer
        to a new coordinate reference system using native QgsCoordinateTransform.
        Keeps the exact geometry type (Multi/Z) of the source layer.
        """
        from qgis.core import QgsCoordinateTransform, QgsFeature, QgsWkbTypes

        if not layer or not layer.isValid() or not target_crs or not target_crs.isValid():
            return None

        if layer.crs() == target_crs:
            return layer

        try:
            ct = QgsCoordinateTransform(layer.crs(), target_crs, QgsProject.instance())
            geom_str = QgsWkbTypes.displayString(layer.wkbType())
            out_name = layer_name or f"{layer.name()} ({target_crs.authid()})"
            out_layer = _memory_layer(geom_str, target_crs, "", out_name)
            out_pr = out_layer.dataProvider()
            out_pr.addAttributes(layer.fields().toList())
            out_layer.updateFields()

            new_feats = []
            failed = 0
            for feat in layer.getFeatures():
                nf = QgsFeature(out_layer.fields())
                nf.setAttributes(feat.attributes())
                geom = feat.geometry()
                if geom and not geom.isEmpty():
                    try:
                        geom.transform(ct)
                        nf.setGeometry(geom)
                    except Exception:
                        failed += 1
                        continue
                new_feats.append(nf)
                if len(new_feats) >= 5000:
                    out_pr.addFeatures(new_feats)
                    new_feats = []
            if new_feats:
                out_pr.addFeatures(new_feats)
            out_layer.updateExtents()
            if failed:
                QgsMessageLog.logMessage(
                    f"Reprojection {layer.name()} : {failed} entité(s) hors domaine de validité ignorée(s).",
                    cls.LOG_TAG, Qgis.Warning,
                )
            return out_layer
        except Exception as e:
            cls._set_error(f"Erreur reprojection couche {layer.name()}: {e}")

        return None

    # -------------------------------------------------------------
    # Import Workflows
    # -------------------------------------------------------------
    def import_dwg_dxf(
        self,
        file_path: str,
        target_crs: Optional[QgsCoordinateReferenceSystem] = None,
        output_gpkg: Optional[str] = None,
        reproject_to_crs: Optional[QgsCoordinateReferenceSystem] = None,
    ) -> bool:
        """Instance method: Import CAD drawing and return True if layers were loaded."""
        layers = self.import_cad_drawing(
            file_path=file_path,
            target_crs=target_crs,
            output_gpkg=output_gpkg,
            reproject_to_crs=reproject_to_crs,
        )
        return len(layers) > 0

    @classmethod
    def import_cad_drawing(
        cls,
        file_path: str,
        target_crs: Optional[QgsCoordinateReferenceSystem] = None,
        output_gpkg: Optional[str] = None,
        reproject_to_crs: Optional[QgsCoordinateReferenceSystem] = None,
        keep_curves: bool = True,
        restore_gis: bool = True,
    ) -> List[QgsVectorLayer]:
        """
        Import AutoCAD DWG/DXF file as high-fidelity structured vector layers:
        - Detects and extracts AutoCAD Blocks/Insertions (INSERT) with Block_Name, Scale, Angle, Attributes.
        - Detects and extracts Text & Annotation labels (TEXT/MTEXT) with clean UTF-8 decoding and halo labels.
        - Extracts Lines & Polylines categorized ByLayer using the AutoCAD ACI palette
          (including the exploded geometry of block references).
        - Preserves Hatches with 100% transparent fill (Qt.NoBrush) at the bottom (ZERO fake solid polygons!).
        - Organizes into a structured QGIS Layer Tree Group: 📐 Dessin CAO : {base_name} [{CRS}].
        - Supports GeoPackage storage (.gpkg) and coordinate reprojection.
        - Georeferencing read first from the drawing itself (QGIS_CAD_SUITE XRECORD, GEODATA,
          .prj sidecar: CRS, unit scale and local offset), coordinate heuristics as fallback.
        - Drawings exported by ``export_gis_to_cad`` (XDATA + schema): the original GIS layers
          are rebuilt too (``restore_gis``, true curves when ``keep_curves``), in their own group,
          and appended after the CAD layers in the returned list.

        Never raises: on failure an empty list is returned and ``CadInteropManager.last_error``
        holds a user-facing message.
        """
        cls.last_error = ""
        try:
            return cls._import_cad_drawing_impl(file_path, target_crs, output_gpkg, reproject_to_crs,
                                                keep_curves=keep_curves, restore_gis=restore_gis)
        except Exception as e:
            import traceback
            QgsMessageLog.logMessage(traceback.format_exc(), cls.LOG_TAG, Qgis.Critical)
            cls._set_error(f"Erreur inattendue lors de l'import CAO de {os.path.basename(str(file_path))} : {e}")
            return []

    @staticmethod
    def _explode_ogr_geometry(g):
        """Yield ('line'|'poly', ogr_geometry) linear parts of any OGR geometry (collections exploded)."""
        from osgeo import ogr
        if g is None or g.IsEmpty():
            return
        flat = ogr.GT_Flatten(g.GetGeometryType())
        if flat in (ogr.wkbLineString, ogr.wkbMultiLineString):
            yield "line", g
        elif flat in (ogr.wkbPolygon, ogr.wkbMultiPolygon):
            yield "poly", g
        elif flat in (ogr.wkbCircularString, ogr.wkbCompoundCurve, ogr.wkbMultiCurve):
            yield "line", g.GetLinearGeometry()
        elif flat in (ogr.wkbCurvePolygon, ogr.wkbMultiSurface):
            yield "poly", g.GetLinearGeometry()
        elif flat == ogr.wkbGeometryCollection:
            for i in range(g.GetGeometryCount()):
                yield from CadInteropManager._explode_ogr_geometry(g.GetGeometryRef(i))

    @staticmethod
    def _normalize_geometry(qg, kind: str, want_z: bool):
        """Return a Multi* geometry matching the target layer (Z or 2D), or None if empty/degenerate."""
        if qg is None or qg.isNull() or qg.isEmpty():
            return None
        min_vertices = 2 if kind == "line" else 4
        if qg.constGet().nCoordinates() < min_vertices:
            return None
        qg.convertToMultiType()
        ag = qg.get()
        if want_z and not ag.is3D():
            ag.addZValue(0.0)
        elif not want_z and ag.is3D():
            ag.dropZValue()
        if ag.isMeasure():
            ag.dropMValue()
        return qg

    @classmethod
    def _extract_mensura_civils(cls, actual_dxf_path: str, geom_by_handle: dict) -> dict:
        """
        Parse Mensura / Covadis XRECORDS and civil dictionaries (COVA_RESEVRD-NOEUD) from DXF.
        Extracts manhole/regard attributes: Nom_Regard, TN, Fe, Pr, Chute, Pipe diameter,
        and correlates them with geometrical nodes (INSERT points) by handle and coordinates.
        Returns dict: reg_name -> {name, tn, fe, pr, chute, pipe, layer, x, y, handle}
        """
        if not os.path.exists(actual_dxf_path):
            return {}
        civils = {}
        try:
            # AutoCAD >= 2007 DXF are UTF-8; older ones use their $DWGCODEPAGE (é/è/à/Ø would
            # otherwise become U+FFFD when decoded as UTF-8).
            enc = _dxf_gdal_encoding(actual_dxf_path) or cls._DXF_CODEPAGES.get(
                (_dxf_header_value(actual_dxf_path, "$DWGCODEPAGE") or "").upper(), "cp1252")
            with open(actual_dxf_path, "r", encoding=enc, errors="replace") as f:
                lines = [line.strip() for line in f]

            n = len(lines)
            local_geom = dict(geom_by_handle)

            # Index all geometrical entities by handle if geom_by_handle is partial
            i = 0
            while i < n - 1:
                if i % 20000 == 0:
                    try:
                        from ..compat import QApplication
                        app = QApplication.instance()
                        if app:
                            app.processEvents()
                    except Exception:
                        pass
                c = lines[i]
                v = lines[i + 1]
                i += 2
                if c == "0" and v in ("INSERT", "POINT", "LWPOLYLINE", "POLYLINE"):
                    cur_h = None
                    cur_l = "0"
                    cur_b = ""
                    cur_pts = []
                    while i < n - 1:
                        c2 = lines[i]
                        v2 = lines[i + 1]
                        if c2 == "0":
                            break
                        i += 2
                        if c2 == "5" and not cur_h:
                            cur_h = v2.upper()
                        elif c2 == "8":
                            cur_l = v2
                        elif c2 == "2":
                            cur_b = v2
                        elif c2 == "10":
                            try:
                                px = float(v2)
                                # After i+=2, lines[i] is the NEXT code — check if it's "20" (Y)
                                py = float(lines[i + 1]) if (i + 1 < len(lines) and lines[i] == "20") else 0.0
                                cur_pts.append((px, py))
                            except (ValueError, IndexError):
                                pass
                    if cur_h and (cur_h not in local_geom or not local_geom[cur_h].get("pt")):
                        prev = local_geom.get(cur_h) or {}
                        local_geom[cur_h] = {
                            "pt": cur_pts[0] if cur_pts else prev.get("pt"),
                            "pts": cur_pts or prev.get("pts", []),
                            "layer": prev.get("layer") or cur_l,
                            "bname": prev.get("bname") or cur_b,
                        }

            # Extract dictionaries mapping regard names to XRECORD handles (COVA_RESEVRD-NOEUD)
            reg_dict = {}
            i = 0
            while i < n - 1:
                c = lines[i]
                v = lines[i + 1]
                i += 2
                if c == "0" and v == "DICTIONARY":
                    entries = {}
                    cur_name = None
                    while i < n - 1:
                        c2 = lines[i]
                        v2 = lines[i + 1]
                        if c2 == "0":
                            break
                        i += 2
                        if c2 == "3":
                            cur_name = v2
                        elif c2 == "350" and cur_name:
                            entries[cur_name] = v2.upper()
                            cur_name = None
                    matching = [k for k in entries.keys() if re.match(r"^(?:EU|EP|BR|REG)", k, re.I)]
                    if len(matching) > 5:
                        reg_dict.update(entries)

            # Extract all XRECORDS
            xrecords = {}
            i = 0
            while i < n - 1:
                if i % 20000 == 0:
                    try:
                        from ..compat import QApplication
                        app = QApplication.instance()
                        if app:
                            app.processEvents()
                    except Exception:
                        pass
                c = lines[i]
                v = lines[i + 1]
                i += 2
                if c == "0" and v == "XRECORD":
                    xrec_h = None
                    tags = []
                    while i < n - 1:
                        c2 = lines[i]
                        v2 = lines[i + 1]
                        if c2 == "0":
                            break
                        i += 2
                        if c2 == "5" and not xrec_h:
                            xrec_h = v2.upper()
                        else:
                            tags.append((c2, v2))
                    if xrec_h:
                        xrecords[xrec_h] = tags

            # Correlate regards from dictionary mapping
            for reg_name, xh in reg_dict.items():
                tags = xrecords.get(xh, [])
                tn = None
                fe = None
                pipe = None
                handles = []
                for c2, v2 in tags:
                    if c2 == "1040":
                        try:
                            fl = float(v2)
                            if fl > 0:
                                if tn is None:
                                    tn = fl
                                elif fe is None and fl < tn:
                                    fe = fl
                        except ValueError:
                            pass
                    elif c2 == "1000" and any(m in v2.lower() for m in ["fonte", "pvc", "pehd", "béton", "beton"]):
                        pipe = fix_cad_encoding(v2)
                    elif c2 in ("1005", "330", "350") and v2 != "0":
                        handles.append(v2.upper())

                pt = None
                matched_layer = "EU 1_Regards"
                matched_h = None

                # Pass 1: Prioritize exact INSERT point or regard layer
                for h in handles:
                    g_info = local_geom.get(h)
                    if g_info and g_info.get("pt") and (
                        g_info.get("bname")
                        or "regard" in g_info.get("layer", "").lower()
                        or "branchement" in g_info.get("layer", "").lower()
                    ):
                        pt = g_info["pt"]
                        matched_layer = g_info.get("layer") or matched_layer
                        matched_h = h
                        break

                # Pass 2: Fallback to any handle with valid coordinate
                if not pt:
                    for h in handles:
                        g_info = local_geom.get(h)
                        if g_info and g_info.get("pt"):
                            pt = g_info["pt"]
                            matched_layer = g_info.get("layer") or matched_layer
                            matched_h = h
                            break

                pr = (tn - fe) if (tn is not None and fe is not None) else None
                if pt:
                    clean_name = fix_cad_encoding(reg_name)
                    civils[clean_name] = {
                        "name": clean_name,
                        "tn": tn,
                        "fe": fe,
                        "pr": pr,
                        "chute": 0.0,
                        "pipe": pipe,
                        "layer": matched_layer,
                        "x": pt[0],
                        "y": pt[1],
                        "handle": matched_h,
                    }

            # Also check any standalone XRECORDs with embedded regard names
            for h, tags in xrecords.items():
                texts = [v for c, v in tags if c in ("1000", "1", "3") and v]
                reg_candidates = [t for t in texts if re.match(r"^(?:EU|EP|BR|REG)[\s\d\-_]+", t, re.I)]
                if not reg_candidates:
                    continue
                reg_name = fix_cad_encoding(reg_candidates[0])
                if reg_name in civils:
                    continue
                floats = []
                for c, v in tags:
                    if c in ("1040", "40"):
                        try:
                            floats.append(float(v))
                        except ValueError:
                            pass
                handles = [v.upper() for c, v in tags if c in ("1005", "330", "350") and v != "0"]
                tn = floats[0] if len(floats) > 0 and floats[0] > 0 else None
                fe = None
                for fl in floats[1:]:
                    if tn and 0 < fl < tn:
                        fe = fl
                        break
                pr = (tn - fe) if (tn is not None and fe is not None) else None
                pipe_candidates = [t for t in texts if any(m in t.lower() for m in ["fonte", "pvc", "pehd", "béton", "beton"])]
                pipe = fix_cad_encoding(pipe_candidates[0]) if pipe_candidates else None

                node_pt = None
                node_layer = None
                target_handle = None
                for ref_h in handles:
                    ent_info = local_geom.get(ref_h)
                    if ent_info and ent_info.get("pt"):
                        node_pt = ent_info["pt"]
                        node_layer = ent_info.get("layer")
                        target_handle = ref_h
                        break
                if node_pt:
                    civils[reg_name] = {
                        "name": reg_name,
                        "tn": tn,
                        "fe": fe,
                        "pr": pr,
                        "chute": 0.0,
                        "pipe": pipe,
                        "layer": node_layer or "EU 1_Regards",
                        "x": node_pt[0],
                        "y": node_pt[1],
                        "handle": target_handle,
                    }
        except Exception as e:
            QgsMessageLog.logMessage(f"Civil XRECORD parsing notice: {e}", cls.LOG_TAG, Qgis.Info)
        return civils

    # MTEXT attachment point (1=top-left .. 9=bottom-right) -> OGR LABEL anchor p: (7=top-left .. 3=bottom-right)
    _MTEXT_ATTACH_TO_OGR = {1: 7, 2: 8, 3: 9, 4: 4, 5: 5, 6: 6, 7: 1, 8: 2, 9: 3}

    @staticmethod
    def _strip_hidden_layer(path: str, layer: bytes = b"QGIS_CAD_SUITE_SIG") -> Optional[str]:
        """
        Streamed copy of an ASCII DXF without the ENTITIES of ``layer`` (and the
        ATTRIB / SEQEND entities that follow a dropped INSERT). None on failure.
        """
        import tempfile
        fd, out_path = tempfile.mkstemp(prefix="qgis_cad_suite_gdal_", suffix=".dxf")
        try:
            with open(path, "rb") as fh, os.fdopen(fd, "wb") as out:
                it = iter(fh)
                in_entities = False
                pending_section = False
                buf = []          # current entity (list of raw lines) inside ENTITIES
                drop_chain = False

                def flush_entity():
                    nonlocal drop_chain
                    if not buf:
                        return
                    etype = buf[1].strip()
                    lay = None
                    for i in range(2, len(buf) - 1, 2):
                        if buf[i].strip() == b"8":
                            lay = buf[i + 1].strip()
                            break
                    if etype in (b"ATTRIB", b"SEQEND") and drop_chain:
                        return
                    drop_chain = lay == layer
                    if not drop_chain:
                        out.writelines(buf)

                for code_line in it:
                    val_line = next(it, b"")
                    code = code_line.strip()
                    val = val_line.strip()
                    if in_entities:
                        if code == b"0":
                            flush_entity()
                            buf = []
                            if val == b"ENDSEC":
                                in_entities = False
                                out.write(code_line)
                                out.write(val_line)
                                continue
                            buf = [code_line, val_line]
                        else:
                            buf.append(code_line)
                            buf.append(val_line)
                        continue
                    out.write(code_line)
                    out.write(val_line)
                    if code == b"0" and val == b"SECTION":
                        pending_section = True
                    elif pending_section and code == b"2":
                        in_entities = val == b"ENTITIES"
                        pending_section = False
            return out_path
        except Exception as e:
            QgsMessageLog.logMessage(f"Filtrage du calque masqué impossible : {e}", CadInteropManager.LOG_TAG, Qgis.Warning)
            try:
                os.remove(out_path)
            except OSError:
                pass
            return None

    @staticmethod
    def _scan_bridge_xdata(path: str):
        """
        One streaming pass over an ASCII DXF: {entity handle: bridge uid} for every
        entity carrying QGIS_CAD_SUITE XDATA, and {handle: attributes} for the entities
        of the civil callout layer. No ezdxf load (the drawing can be huge).
        """
        uids, civil, roles = {}, {}, {}
        layer_of = {}   # handle -> bridge layer key
        handle = layer = None
        tags = None
        xrec = None     # XRECORD tags (codes 1/3/40/90) of the current object

        def _next_str(vals, i):
            for c2, v2 in vals[i + 1:]:
                if c2 == 1000:
                    return v2
            return None

        def flush():
            if xrec:
                try:
                    from . import cad_gis_bridge as br
                    abstract = br._from_codes(xrec, br._FROM_XREC)
                    if abstract and abstract[0] == (br._S, br.SCHEMA_MAGIC):
                        pairs = dict(br._decode_pairs(br._TagReader(abstract[1:])))
                        info = json.loads(pairs.get("source_info") or "{}")
                        if pairs.get("layer") and info.get("cad_role"):
                            roles[pairs["layer"]] = info["cad_role"]
                except Exception:
                    pass
            if not handle or not tags:
                return
            vals = tags
            for i, (c, v) in enumerate(vals):
                if c == 1000 and v == "__uid":
                    uids[handle] = _next_str(vals, i)
                elif c == 1000 and v == "__layer":
                    layer_of[handle] = _next_str(vals, i)
                if handle in uids and handle in layer_of:
                    break
            if layer == "QCS_ANNOT_ASSAINISSEMENT":
                try:
                    from . import cad_gis_bridge as br
                    abstract = br._from_codes(vals, br._FROM_XDATA)
                    if abstract and abstract[0] == (br._S, br.XDATA_MAGIC):
                        civil[handle] = {k: v for k, v in br._decode_pairs(br._TagReader(abstract[1:]))
                                         if not k.startswith("__")}
                except Exception:
                    pass

        try:
            with open(path, "rb") as fh:
                it = iter(fh)
                for code_line in it:
                    val = next(it, b"").rstrip(b"\r\n")
                    code = code_line.strip()
                    if code == b"0":
                        flush()
                        handle = layer = None
                        tags = None
                        xrec = [] if val.strip() == b"XRECORD" else None
                    elif xrec is not None and code in (b"1", b"3", b"40", b"90"):
                        c = int(code)
                        xrec.append((c, float(val) if c == 40 else int(val) if c == 90
                                     else val.decode("utf-8", "replace")))
                    elif tags is not None:
                        if code == b"1001":
                            tags = None
                        elif code in (b"1000", b"1002"):
                            tags.append((int(code), val.decode("utf-8", "replace")))
                        elif code == b"1040":
                            tags.append((1040, float(val)))
                        elif code == b"1071":
                            tags.append((1071, int(val)))
                    elif code == b"5" and handle is None:
                        handle = val.strip().decode("ascii", "replace").upper()
                    elif code == b"8" and layer is None:
                        layer = val.strip().decode("utf-8", "replace")
                    elif code == b"1001" and val.strip() == b"QGIS_CAD_SUITE":
                        tags = []
                flush()
        except (OSError, ValueError) as e:
            QgsMessageLog.logMessage(f"Lecture des XDATA du pont impossible : {e}", CadInteropManager.LOG_TAG, Qgis.Warning)
        role_by_handle = {h: roles.get(k) for h, k in layer_of.items() if roles.get(k)}
        return uids, civil, role_by_handle

    @staticmethod
    def _dxf_contains(path: str, token: bytes) -> bool:
        """Fast byte scan of a (possibly huge) DXF for an entity type name."""
        try:
            with open(path, "rb") as fh:
                tail = b""
                while True:
                    chunk = fh.read(8 * 1024 * 1024)
                    if not chunk:
                        return False
                    if token in tail + chunk:
                        return True
                    tail = chunk[-len(token):]
        except OSError:
            return False

    @classmethod
    def _extract_mleader_texts(cls, dxf_path: str) -> list:
        """
        Extract the text content of MULTILEADER entities (model space, and MULTILEADERs
        nested in model-space INSERTs) as (x, y, attrs) tuples for the annotation text
        layer: position = MTEXT insertion point, Angle from the text direction (degrees,
        counter-clockwise), Height = character height, Anchor = OGR anchor of the MTEXT
        attachment point. Needs ezdxf (bundled with QGIS); returns [] when unavailable.
        """
        if not dxf_path or not cls._dxf_contains(dxf_path, b"MULTILEADER"):
            return []
        try:
            import ezdxf
            from ezdxf.tools.text import plain_mtext
        except ImportError:
            return []
        out = []
        try:
            doc = ezdxf.readfile(dxf_path)
        except Exception as e:
            QgsMessageLog.logMessage(f"Lecture MLEADER (ezdxf) impossible : {e}", cls.LOG_TAG, Qgis.Info)
            return []

        def _decode(raw: str) -> str:
            txt = plain_mtext(raw or "", split=False)
            for code, rep in (("%%c", "Ø"), ("%%C", "Ø"), ("%%d", "°"), ("%%D", "°"), ("%%p", "±"), ("%%P", "±")):
                txt = txt.replace(code, rep)
            return fix_cad_encoding(txt.replace("⌀", "Ø")).strip()

        def _collect(entity, layer_name=None):
            try:
                ctx = entity.context
                mt = ctx.mtext
            except Exception:
                return
            if mt is None:
                # Block-content MLEADER: use its block attribute values as text.
                try:
                    vals = [a.text for a in (ctx.block and entity.block_attribs or []) if a.text]
                except Exception:
                    vals = []
                if not vals or ctx.block is None:
                    return
                ins = ctx.block.insert
                text = _decode("\\P".join(vals))
                angle, height, anchor = 0.0, float(ctx.char_height or CAD_DEFAULT_TEXT_HEIGHT), 5
            else:
                ins = mt.insert
                text = _decode(mt.default_content)
                d = mt.text_direction
                angle = math.degrees(math.atan2(d[1], d[0])) if d is not None else 0.0
                height = float(ctx.char_height or CAD_DEFAULT_TEXT_HEIGHT)
                anchor = cls._MTEXT_ATTACH_TO_OGR.get(int(mt.alignment or 1), 7)
            if not text:
                return
            out.append((float(ins[0]), float(ins[1]), {
                "Text": text,
                "Layer": fix_cad_encoding(layer_name or entity.dxf.layer),
                "Angle": angle,
                "Height": height if height > 0 else CAD_DEFAULT_TEXT_HEIGHT,
                "Anchor": anchor,
                "Entity_Type": "MLEADER",
                "Block_Ref": "",
            }))

        msp = doc.modelspace()
        for e in msp.query("MULTILEADER"):
            _collect(e)
        # MULTILEADERs drawn inside blocks inserted in model space
        blocks_with_ml = {b.name for b in doc.blocks if not b.is_any_layout and any(
            x.dxftype() == "MULTILEADER" for x in b)}
        if blocks_with_ml:
            for ins in msp.query("INSERT"):
                if ins.dxf.name not in blocks_with_ml:
                    continue
                try:
                    for ve in ins.virtual_entities():
                        if ve.dxftype() == "MULTILEADER":
                            lyr = ve.dxf.layer if ve.dxf.layer != "0" else ins.dxf.layer
                            _collect(ve, lyr)
                except Exception:
                    continue
        return out

    @classmethod
    def _import_cad_drawing_impl(
        cls,
        file_path: str,
        target_crs: Optional[QgsCoordinateReferenceSystem],
        output_gpkg: Optional[str],
        reproject_to_crs: Optional[QgsCoordinateReferenceSystem],
        keep_curves: bool = True,
        restore_gis: bool = True,
    ) -> List[QgsVectorLayer]:
        import re
        from osgeo import gdal
        from qgis.core import QgsFeature, QgsGeometry, QgsPointXY, QgsRectangle

        if not file_path or not os.path.exists(file_path):
            cls._set_error(f"Fichier CAO introuvable : {file_path}")
            return []

        ext = os.path.splitext(file_path)[1].lower()
        if ext not in (".dxf", ".dwg"):
            cls._set_error(f"Format non pris en charge ({ext}) : seuls les fichiers DXF et DWG sont acceptés.")
            return []
        actual_dxf_path = file_path

        # If DWG, convert to DXF first (cached: the CRS dialog may already have converted it)
        if ext == ".dwg":
            converted = cls.convert_dwg_to_dxf(file_path)
            if not converted:
                cls._set_error(
                    f"Impossible de convertir le fichier DWG « {os.path.basename(file_path)} ». "
                    + (cls.last_error or "")
                )
                return []
            actual_dxf_path = converted

        base_name = os.path.splitext(os.path.basename(file_path))[0]
        imported_layers = []

        # Georeferencing stored in the drawing (XRECORD > GEODATA > .prj), heuristics as
        # fallback. unit_scale / offset bring drawing coordinates to true CRS coordinates.
        georef = cls._read_drawing_georef(file_path, actual_dxf_path)

        # Determine effective source CRS (always explicit and valid: never an "unknown CRS" layer)
        effective_crs = target_crs
        if not effective_crs or not effective_crs.isValid():
            if georef is not None and georef.crs is not None and georef.crs.isValid():
                effective_crs = georef.crs
                if georef.source in ("heuristic", "none") and georef.confidence < 0.6:
                    QgsMessageLog.logMessage(
                        f"SCR du dessin incertain ({georef.confidence * 100:.0f}%) : {' '.join(georef.notes)}",
                        cls.LOG_TAG, Qgis.Warning,
                    )
            else:
                detection = cls.detect_cad_crs_heuristics(file_path, actual_dxf_path)
                effective_crs = detection.get("crs")
                if detection.get("is_local") or detection.get("confidence", 0) < 60:
                    QgsMessageLog.logMessage(
                        f"SCR du dessin incertain ({detection.get('confidence')}%) : {detection.get('reason')}",
                        cls.LOG_TAG, Qgis.Warning,
                    )
        if not effective_crs or not effective_crs.isValid():
            effective_crs = QgsProject.instance().crs()
        if not effective_crs or not effective_crs.isValid():
            effective_crs = QgsCoordinateReferenceSystem("EPSG:2154")

        # AutoCAD >= 2007 DXF are UTF-8 whatever $DWGCODEPAGE says.
        enc = _dxf_gdal_encoding(actual_dxf_path)
        gdal_opts = {"DXF_ENCODING": enc} if enc else {}

        BATCH = 5000

        # GDAL reads a copy without the plugin's hidden layer: its per-feature INSERTs only
        # carry XDATA for restore_gis_layers, and inlining them would cost minutes.
        gdal_dxf_path = actual_dxf_path
        if cls._dxf_contains(actual_dxf_path, b"QGIS_CAD_SUITE_SIG"):
            gdal_dxf_path = cls._strip_hidden_layer(actual_dxf_path) or actual_dxf_path

        # Suppress noisy CPL warnings during extraction
        gdal.PushErrorHandler("CPLQuietErrorHandler")
        try:
            with _GdalConfig(**gdal_opts):
                # -------------------------------------------------------------
                # Pass 1: Extract AutoCAD Blocks & Insertions (DXF_INLINE_BLOCKS=FALSE)
                # -------------------------------------------------------------
                block_layer = None
                geom_by_handle = {}
                insert_handles = set()  # handles of top-level INSERTs (tag their inlined geometry)
                with _GdalConfig(DXF_INLINE_BLOCKS="FALSE", DXF_CLOSED_LINE_AS_POLYGON="FALSE"):
                    ds_blocks = gdal.OpenEx(gdal_dxf_path, gdal.OF_VECTOR, open_options=["INLINE_BLOCKS=NO", "CLOSED_LINE_AS_POLYGON=NO"])
                if ds_blocks is None:
                    cls._set_error(f"Le fichier DXF « {os.path.basename(file_path)} » est illisible ou corrompu.")
                    return []
                ent_b = ds_blocks.GetLayerByName("entities")
                if ent_b:
                    for f in ent_b:
                        h = str(_get_ogr_field(f, "EntityHandle") or "").upper()
                        g = f.GetGeometryRef()
                        if h and g and not g.IsEmpty():
                            geom_by_handle[h] = {
                                "pt": (g.GetX(), g.GetY()) if g.GetGeometryName() == "POINT" else None,
                                "layer": fix_cad_encoding(str(_get_ogr_field(f, "Layer") or "0")),
                                "bname": fix_cad_encoding(str(_get_ogr_field(f, "BlockName") or "")),
                            }

                # Parse Civil Engineering Metadata from Mensura / Covadis XRECORDS
                civil_records = cls._extract_mensura_civils(actual_dxf_path, geom_by_handle)
                civil_by_handle = {c["handle"]: c for c in civil_records.values() if c.get("handle")}

                if ent_b:
                    ent_b.ResetReading()
                    b_lyr = _memory_layer(
                        "Point", effective_crs,
                        "field=cad_id:string&field=Block_Name:string&field=Layer:string"
                        "&field=Scale_X:double&field=Scale_Y:double&field=Scale_Z:double"
                        "&field=Angle:double&field=Attributes:string&field=Entity_Type:string"
                        "&field=Nom_Regard:string&field=TN:double&field=Fe:double&field=Pr:double&field=Chute:double&field=Tuyau:string"
                        "&field=Handle:string",
                        f"{base_name} - Blocs & Insertions",
                    )
                    b_feats = []
                    b_count = 0
                    _b_ev = 0
                    for f in ent_b:
                        _b_ev += 1
                        if _b_ev % 1000 == 0:
                            try:
                                from ..compat import QApplication
                                app = QApplication.instance()
                                if app:
                                    app.processEvents()
                            except Exception:
                                pass
                        bname = _get_ogr_field(f, "BlockName")
                        sub = str(_get_ogr_field(f, "SubClasses") or "")
                        if not (bname or "AcDbBlockReference" in sub):
                            continue
                        if str(_get_ogr_field(f, "Layer") or "") == "QGIS_CAD_SUITE_SIG":
                            continue  # per-feature INSERT copies written by export_gis_to_cad
                        g = f.GetGeometryRef()
                        if g is None or g.IsEmpty() or g.GetGeometryName() != "POINT":
                            continue
                        h = str(_get_ogr_field(f, "EntityHandle") or "").upper()
                        gx, gy = g.GetX(), g.GetY()
                        qf = QgsFeature(b_lyr.fields())
                        qf.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(gx, gy)))
                        qf["cad_id"] = str(uuid.uuid4())

                        # Match with Civil Record if available
                        c_info = civil_by_handle.get(h)
                        if not c_info:
                            for c in civil_records.values():
                                if abs(c["x"] - gx) < 0.2 and abs(c["y"] - gy) < 0.2:
                                    c_info = c
                                    break
                        # Block_Name always keeps the real block definition name (needed to
                        # re-export INSERT entities that reference their BLOCK definition).
                        qf["Block_Name"] = fix_cad_encoding(str(bname or "BLOC"))
                        qf["Handle"] = h
                        if c_info:
                            qf["Nom_Regard"] = c_info["name"]
                            qf["TN"] = c_info["tn"] or 0.0
                            qf["Fe"] = c_info["fe"] or 0.0
                            qf["Pr"] = c_info["pr"] or 0.0
                            qf["Chute"] = c_info["chute"] or 0.0
                            qf["Tuyau"] = c_info["pipe"] or ""
                        else:
                            qf["Nom_Regard"] = ""
                            qf["TN"] = 0.0
                            qf["Fe"] = 0.0
                            qf["Pr"] = 0.0
                            qf["Chute"] = 0.0
                            qf["Tuyau"] = ""

                        qf["Layer"] = fix_cad_encoding(str(_get_ogr_field(f, "Layer") or "0"))
                        scale = _get_ogr_field(f, "BlockScale")
                        if scale and len(scale) >= 3:
                            qf["Scale_X"] = float(scale[0])
                            qf["Scale_Y"] = float(scale[1])
                            qf["Scale_Z"] = float(scale[2])
                        else:
                            qf["Scale_X"] = 1.0
                            qf["Scale_Y"] = 1.0
                            qf["Scale_Z"] = 1.0
                        qf["Angle"] = float(_get_ogr_field(f, "BlockAngle") or 0.0)
                        qf["Attributes"] = fix_cad_encoding(str(_get_ogr_field(f, "BlockAttributes") or ""))
                        qf["Entity_Type"] = "INSERT"
                        insert_handles.add(h)
                        b_feats.append(qf)
                        b_count += 1
                        if len(b_feats) >= BATCH:
                            b_lyr.dataProvider().addFeatures(b_feats)
                            b_feats = []
                    if b_feats:
                        b_lyr.dataProvider().addFeatures(b_feats)
                    if b_count:
                        b_lyr.updateExtents()
                        block_layer = b_lyr
                ds_blocks = None

                # -------------------------------------------------------------
                # Pass 2: Inlined entities (styles, texts, annotation lines,
                # network lines incl. exploded block geometry, hatches)
                # -------------------------------------------------------------
                # Drawings exported by this plugin: entity handle -> feature uid (parts of
                # one multipart feature are merged back) and the civil callout attributes.
                uid_by_handle, civil_xdata, role_by_handle = {}, {}, {}
                if cls._dxf_contains(actual_dxf_path, b"QGIS_CAD_SUITE"):
                    uid_by_handle, civil_xdata, role_by_handle = cls._scan_bridge_xdata(actual_dxf_path)
                civil_from_dxf = []  # (x, y, text, handle) on the plugin's civil layer
                cad_layer_styles = {}
                texts = []          # (x, y, attrs)
                lines_annot = []    # (QgsGeometry, attrs)
                lines_net = []
                polys = []
                z_flags = {"annot": False, "net": False, "poly": False}
                seen_texts = set()

                with _GdalConfig(DXF_INLINE_BLOCKS="TRUE", DXF_CLOSED_LINE_AS_POLYGON="FALSE"):
                    ds_inlined = gdal.OpenEx(gdal_dxf_path, gdal.OF_VECTOR, open_options=["INLINE_BLOCKS=YES", "CLOSED_LINE_AS_POLYGON=NO"])
                ent_i = ds_inlined.GetLayerByName("entities") if ds_inlined else None
                # INSERTs on the plugin's hidden layer (one per exploded GIS feature): their
                # inlined geometry and ATTRIBs duplicate the visible INSERT.
                hidden_inserts = {h for h, gi in geom_by_handle.items() if gi.get("layer") == "QGIS_CAD_SUITE_SIG"}
                in_hidden_insert = False
                if ent_i:
                    _ev_count = 0
                    current_insert = ""
                    for f in ent_i:
                        _ev_count += 1
                        if _ev_count % 1500 == 0:
                            try:
                                from ..compat import QApplication
                                app = QApplication.instance()
                                if app:
                                    app.processEvents()
                            except Exception:
                                pass
                        raw_cad_layer = str(_get_ogr_field(f, "Layer") or "0")
                        cad_layer = fix_cad_encoding(raw_cad_layer)
                        if hidden_inserts:
                            h_cur = str(_get_ogr_field(f, "EntityHandle") or "").upper()
                            if h_cur in hidden_inserts:
                                in_hidden_insert = True
                                continue
                            if in_hidden_insert and "AcDbAttribute" in str(_get_ogr_field(f, "SubClasses") or ""):
                                continue
                            in_hidden_insert = False
                        if raw_cad_layer == "QGIS_CAD_SUITE_SIG":
                            # identity copies written by export_gis_to_cad (frozen layer):
                            # the drawing content itself comes from the INSERTs
                            continue
                        st = f.GetStyleString() or ""

                        # --- CAD layer style (ByLayer colours resolved by GDAL in the style string)
                        existing = cad_layer_styles.get(cad_layer)
                        if not existing or existing.get("color") in (None, "#000000", "#ffffff"):
                            ltype = str(_get_ogr_field(f, "Linetype") or "")
                            m_col = re.search(r"(?:c|fc):(#[0-9a-fA-F]{6})", st)
                            col = m_col.group(1).lower() if m_col else None
                            if not col or col == "#000000":
                                l_low = cad_layer.lower()
                                if any(k in l_low for k in ["gravitaire", "refoulement", "regard", "bt", "ht", "cl", "canalisation"]):
                                    col = "#ff0000"
                                elif "branchement" in l_low:
                                    col = "#ff00ff"
                                elif "aep" in l_low or "irrigation" in l_low:
                                    col = "#00ffff"
                                elif any(k in l_low for k in ["orange", "fibre", "vis"]):
                                    col = "#00ff00"
                                elif "ep" in l_low:
                                    col = "#0000ff"
                                else:
                                    col = "#ffffff"
                            is_dashed = ("p:" in st and "PEN(" in st) or any(
                                d in ltype.lower() for d in ["cache", "dash", "pointille", "hidden", "tiret"]
                            ) or "dt " in cad_layer.lower()
                            style_dict = {"color": col, "is_dashed": is_dashed}
                            cad_layer_styles[cad_layer] = style_dict
                            cad_layer_styles[raw_cad_layer] = style_dict

                        sub = str(_get_ogr_field(f, "SubClasses") or "")
                        # Geometry exploded from a top-level INSERT carries the INSERT handle;
                        # its ATTRIBs (own handles) immediately follow it. Tag both so the DXF
                        # export can write the INSERT once instead of the exploded copy.
                        e_handle = str(_get_ogr_field(f, "EntityHandle") or "").upper()
                        if e_handle and e_handle in insert_handles:
                            current_insert = e_handle
                            block_ref = e_handle
                        elif "AcDbAttribute" in sub and current_insert:
                            block_ref = current_insert
                        else:
                            current_insert = ""
                            block_ref = ""
                        g = f.GetGeometryRef()
                        if g is None or g.IsEmpty():
                            continue
                        gname = g.GetGeometryName()

                        # --- Text annotations (TEXT / MTEXT / ATTRIB / dimension texts)
                        txt = _get_ogr_field(f, "Text")
                        if raw_cad_layer == "QCS_ANNOT_ASSAINISSEMENT" and txt and gname == "POINT":
                            civil_from_dxf.append((g.GetX(), g.GetY(), fix_cad_encoding(str(txt)), e_handle))
                            continue
                        if txt and str(txt).strip() and str(txt) != "SOLID" and gname == "POINT":
                            key = (round(g.GetX(), 2), round(g.GetY(), 2), txt)
                            if key not in seen_texts:
                                seen_texts.add(key)
                                angle, h_size, anchor = _parse_ogr_label_style(st)
                                texts.append((g.GetX(), g.GetY(), {
                                    "Text": fix_cad_encoding(txt),
                                    "Layer": cad_layer,
                                    "Angle": angle,
                                    "Height": h_size if h_size is not None else CAD_DEFAULT_TEXT_HEIGHT,
                                    "Anchor": anchor,
                                    "Entity_Type": (
                                        "MLEADER" if "AcDbMLeader" in sub
                                        else "MTEXT" if "AcDbMText" in sub else "TEXT"
                                    ),
                                    "Block_Ref": block_ref,
                                }))
                            continue

                        is_annot = cls.is_annotation_cad_layer(cad_layer) or "MLeader" in sub or "Leader" in sub
                        has_z = False
                        if g.Is3D() if hasattr(g, "Is3D") else g.GetCoordinateDimension() == 3:
                            env = g.GetEnvelope3D()
                            has_z = env[4] != 0.0 or env[5] != 0.0

                        f_uid = uid_by_handle.get(e_handle, "") if (e_handle and not block_ref) else ""
                        if f_uid:
                            # exported CAD layer recorded in the bridge schema wins over the
                            # entity-type guess (a LEADER comes back as a plain polyline)
                            f_role = role_by_handle.get(e_handle)
                            if f_role == "habillage":
                                is_annot = True
                            elif f_role == "reseaux":
                                is_annot = False
                        line_parts, poly_parts = [], []
                        for kind, part in cls._explode_ogr_geometry(g):
                            (line_parts if kind == "line" else poly_parts).append(part)

                        if line_parts:
                            qg = _ogr_to_qgs_geometry(line_parts[0])
                            if len(line_parts) > 1:
                                qg = QgsGeometry.collectGeometry([qg] + [_ogr_to_qgs_geometry(p) for p in line_parts[1:]])
                            if is_annot:
                                lines_annot.append((qg, {"Layer": cad_layer, "Entity_Type": "ANNOT_LINE", "Block_Ref": block_ref,
                                                         "_uid": f_uid}))
                                z_flags["annot"] |= has_z
                            else:
                                lines_net.append((qg, {
                                    "Layer": cad_layer,
                                    "Linetype": str(_get_ogr_field(f, "Linetype") or ""),
                                    "Entity_Type": "NETWORK_LINE",
                                    "Block_Ref": block_ref,
                                    "_uid": f_uid,
                                }))
                                z_flags["net"] |= has_z
                        if poly_parts:
                            qg = _ogr_to_qgs_geometry(poly_parts[0])
                            if len(poly_parts) > 1:
                                qg = QgsGeometry.collectGeometry([qg] + [_ogr_to_qgs_geometry(p) for p in poly_parts[1:]])
                            m_fc = re.search(r"fc:(#[0-9a-fA-F]{6})", st)
                            polys.append((qg, {
                                "Layer": cad_layer, "Entity_Type": "HATCH", "Block_Ref": block_ref,
                                "Color": m_fc.group(1).lower() if m_fc else cad_layer_styles.get(cad_layer, {}).get("color", ""),
                                "_uid": f_uid,
                            }))
                            z_flags["poly"] |= has_z
                ds_inlined = None
        finally:
            gdal.PopErrorHandler()
            if gdal_dxf_path != actual_dxf_path:
                try:
                    os.remove(gdal_dxf_path)
                except OSError:
                    pass

        # MULTILEADER texts (leader lines are already in the annotation lines layer).
        # GDAL only translates some MULTILEADERs (none nested in blocks): add the missing
        # ones, and upgrade the GDAL copies to Entity_Type MLEADER.
        try:
            def _norm(s):
                return re.sub(r"\s+", "", str(s or "").replace("⌀", "Ø"))

            ml_texts = cls._extract_mleader_texts(actual_dxf_path)
            if ml_texts:
                grid = {}
                for idx, (tx, ty, ta) in enumerate(texts):
                    grid.setdefault((round(tx), round(ty)), []).append(idx)
                added = 0
                for mx, my, ma in ml_texts:
                    found = None
                    for gx in (round(mx) - 1, round(mx), round(mx) + 1):
                        for gy in (round(my) - 1, round(my), round(my) + 1):
                            for idx in grid.get((gx, gy), []):
                                tx, ty, ta = texts[idx]
                                if abs(tx - mx) <= 1.0 and abs(ty - my) <= 1.0 and _norm(ta["Text"]) == _norm(ma["Text"]):
                                    found = idx
                    if found is not None:
                        texts[found][2]["Entity_Type"] = "MLEADER"
                    else:
                        texts.append((mx, my, ma))
                        added += 1
                if added:
                    QgsMessageLog.logMessage(f"{added} texte(s) de MLEADER ajouté(s) aux annotations.", cls.LOG_TAG, Qgis.Info)
        except Exception as e:
            QgsMessageLog.logMessage(f"Extraction des textes MLEADER ignorée : {e}", cls.LOG_TAG, Qgis.Warning)

        def merge_by_uid(items):
            """Entities sharing a bridge uid are the parts of one exported feature."""
            out, slot = [], {}
            for qg, attrs in items:
                uid = attrs.pop("_uid", "")
                if not uid:
                    out.append((qg, attrs))
                    continue
                if uid in slot:
                    slot[uid][0].append(qg)
                else:
                    slot[uid] = ([qg], attrs)
                    out.append(slot[uid])
            merged = []
            for qg, attrs in out:
                if isinstance(qg, list):
                    qg = qg[0] if len(qg) == 1 else QgsGeometry.collectGeometry(
                        [p for g in qg for p in (g.asGeometryCollection() if g.isMultipart() else [g])])
                merged.append((qg, attrs))
            return merged

        lines_annot = merge_by_uid(lines_annot)
        lines_net = merge_by_uid(lines_net)
        polys = merge_by_uid(polys)

        # Civil callouts written by export_gis_to_cad on their own DXF layer.
        if civil_from_dxf and not civil_records:
            def _num(label, text):
                m = re.search(label + r"\s*:\s*(-?\d+(?:[.,]\d+)?)", text)
                return float(m.group(1).replace(",", ".")) if m else None
            for cx, cy, ctext, ch in civil_from_dxf:
                xd = civil_xdata.get(ch) or {}
                civil_records["qcs_" + (ch or str(len(civil_records)))] = {
                    "handle": ch, "x": cx, "y": cy,
                    "name": ctext.split("\n")[0].strip(),
                    "tn": _num("TN", ctext), "fe": _num("Fe", ctext), "pr": _num("Pr", ctext),
                    "chute": _num("Chute", ctext),
                    "pipe": str(xd.get("Tuyau") or "") if xd.get("Tuyau") not in (None, "NULL") else "",
                }

        def build_layer(geom_type, z_key, items, fields_spec, label):
            if not items:
                return None
            want_z = z_flags.get(z_key, False)
            lyr = _memory_layer(geom_type + ("Z" if want_z else ""), effective_crs, fields_spec, f"{base_name} - {label}")
            kind = "poly" if "Polygon" in geom_type else "line"
            batch = []
            count = 0
            for qg, attrs in items:
                qg = cls._normalize_geometry(qg, kind, want_z)
                if qg is None:
                    continue
                qf = QgsFeature(lyr.fields())
                qf.setGeometry(qg)
                qf["cad_id"] = str(uuid.uuid4())
                for k, v in attrs.items():
                    qf[k] = v
                batch.append(qf)
                count += 1
                if len(batch) >= BATCH:
                    lyr.dataProvider().addFeatures(batch)
                    batch = []
            if batch:
                lyr.dataProvider().addFeatures(batch)
            if not count:
                return None
            lyr.updateExtents()
            return lyr

        annot_text_lyr = None
        if texts:
            t_lyr = _memory_layer(
                "Point", effective_crs,
                "field=cad_id:string&field=Text:string&field=Layer:string"
                "&field=Angle:double&field=Height:double&field=Entity_Type:string&field=Anchor:integer"
                "&field=Block_Ref:string",
                f"{base_name} - Annotations (Textes)",
            )
            batch = []
            for x, y, attrs in texts:
                qf = QgsFeature(t_lyr.fields())
                qf.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
                qf["cad_id"] = str(uuid.uuid4())
                for k, v in attrs.items():
                    qf[k] = v
                batch.append(qf)
                if len(batch) >= BATCH:
                    t_lyr.dataProvider().addFeatures(batch)
                    batch = []
            if batch:
                t_lyr.dataProvider().addFeatures(batch)
            t_lyr.updateExtents()
            annot_text_lyr = t_lyr

        annot_lines_lyr = build_layer(
            "MultiLineString", "annot", lines_annot,
            "field=cad_id:string&field=Layer:string&field=Entity_Type:string&field=Block_Ref:string",
            "Annotations (Cadres & Flèches)",
        )
        network_lines_lyr = build_layer(
            "MultiLineString", "net", lines_net,
            "field=cad_id:string&field=Layer:string&field=Linetype:string&field=Entity_Type:string"
            "&field=Block_Ref:string",
            "Réseaux & Géométrie CAO",
        )
        hatch_lyr = build_layer(
            "MultiPolygon", "poly", polys,
            "field=cad_id:string&field=Layer:string&field=Entity_Type:string&field=Block_Ref:string"
            "&field=Color:string",
            "Hachures CAO",
        )

        # Fallback if no line was extracted via the inlined pass
        if not network_lines_lyr and not annot_lines_lyr and not annot_text_lyr and not block_layer and not hatch_lyr:
            opts = QgsVectorLayer.LayerOptions()
            opts.skipCrsValidation = True
            line_uri = f"{actual_dxf_path}|layername=entities|geometrytype=LineString"
            fallback_line = QgsVectorLayer(line_uri, f"{base_name} - Lignes & Géométrie", "ogr", opts)
            if fallback_line.isValid() and next(fallback_line.getFeatures(), None) is not None:
                fallback_line.setCrs(effective_crs)
                network_lines_lyr = fallback_line

        # Candidate layers in explicit hierarchical order:
        # Top: Annotations Assainissement (callouts with TN, Fe, Pr, Chute)
        # Next: Annotations (Textes) (readable on top)
        # Next: Annotations (Cadres & Flèches) (white boxes & leader lines)
        # Next: Blocs & Insertions (manholes, junctions)
        # Next: Réseaux & Géométrie CAO (bold colored network lines, no text clutter!)
        # Bottom: Hachures CAO (100% transparent fill, never covers lines)
        annot_civil_lyr = None
        if civil_records:
            c_lyr = _memory_layer(
                "Point", effective_crs,
                "field=cad_id:string&field=Text:string&field=Nom_Regard:string&field=TN:double&field=Fe:double&field=Pr:double&field=Chute:double&field=Tuyau:string",
                f"{base_name} - Annotations Assainissement (Regards TN / Fe / Pr)",
            )
            c_feats = []
            for c_info in civil_records.values():
                gx, gy = c_info["x"], c_info["y"]
                qf = QgsFeature(c_lyr.fields())
                qf.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(gx, gy)))
                qf["cad_id"] = str(uuid.uuid4())
                lines_txt = [c_info["name"]]
                if c_info.get("tn") is not None:
                    lines_txt.append(f"TN : {c_info['tn']:.2f}")
                if c_info.get("fe") is not None:
                    lines_txt.append(f"Fe : {c_info['fe']:.2f}")
                if c_info.get("pr") is not None:
                    lines_txt.append(f"Pr : {c_info['pr']:.2f}")
                if c_info.get("chute") is not None and c_info["chute"] > 0:
                    lines_txt.append(f"Chute : {c_info['chute']:.2f}")
                elif c_info.get("chute") == 0.0:
                    lines_txt.append("Chute : 0.00")
                qf["Text"] = "\n".join(lines_txt)
                qf["Nom_Regard"] = c_info["name"]
                qf["TN"] = c_info["tn"] or 0.0
                qf["Fe"] = c_info["fe"] or 0.0
                qf["Pr"] = c_info["pr"] or 0.0
                qf["Chute"] = c_info["chute"] or 0.0
                qf["Tuyau"] = c_info["pipe"] or ""
                c_feats.append(qf)
            if c_feats:
                c_lyr.dataProvider().addFeatures(c_feats)
                c_lyr.updateExtents()
                annot_civil_lyr = c_lyr

        raw_candidates = []
        # Order = layer tree order (top first): plain CAD texts stay on top.
        if annot_text_lyr:
            raw_candidates.append((annot_text_lyr, "Text", "Annotations (Textes)", "textes"))
        if annot_civil_lyr:
            raw_candidates.append((annot_civil_lyr, "CivilAnnot", "Annotations Assainissement (Regards TN / Fe / Pr)", "civils_annot"))
        if annot_lines_lyr:
            raw_candidates.append((annot_lines_lyr, "AnnotLines", "Annotations (Cadres & Flèches)", "habillage"))
        if block_layer:
            raw_candidates.append((block_layer, "Block", "Blocs & Insertions", "blocs"))
        if network_lines_lyr:
            raw_candidates.append((network_lines_lyr, "NetworkLines", "Réseaux & Géométrie CAO", "reseaux"))
        if hatch_lyr:
            raw_candidates.append((hatch_lyr, "Polygon", "Hachures CAO", "hachures"))

        if not raw_candidates:
            cls._set_error(f"Aucune entité graphique exploitable dans « {os.path.basename(file_path)} ».", Qgis.Warning)
            return []

        # Local (non georeferenced) drawing in mm / cm / ...: honour $INSUNITS so that the
        # layers come in CRS units (metres) -- georeferenced coordinates are never rescaled.
        if georef is not None and georef.source in ("heuristic", "none") and georef.is_identity \
                and (georef.source == "none" or georef.confidence <= 0.25) and not effective_crs.isGeographic():
            try:
                from .cad_georef import insunits_to_metres
                # metric sub-units only: inches/feet in a local drawing are mostly template
                # defaults (GDAL / acad.dwt) rather than the real drawing unit.
                m = insunits_to_metres(georef.insunits) if georef.insunits in (4, 5, 14) else None
            except Exception:
                m = None
            if m and m != 1.0:
                import dataclasses
                georef = dataclasses.replace(georef, unit_scale=m, notes=list(georef.notes) + [
                    f"Dessin local : unités $INSUNITS={georef.insunits} converties en mètres (×{m:g})."])

        # Drawing units / local origin -> true CRS coordinates (memory layers, in place).
        unit_scale, g_offset = 1.0, (0.0, 0.0)
        if georef is not None and not georef.is_identity:
            unit_scale, g_offset = float(georef.unit_scale or 1.0), tuple(georef.offset)
            cls._apply_georef_to_layers([c[0] for c in raw_candidates], georef, effective_crs)

        # Reproject layers if conversion requested
        do_reproject = (
            reproject_to_crs is not None
            and reproject_to_crs.isValid()
            and reproject_to_crs != effective_crs
        )

        import_id = str(uuid.uuid4())
        for lyr, g_type, g_label, g_suffix in raw_candidates:
            final_layer = lyr
            if do_reproject:
                reprojected = cls.reproject_vector_layer(
                    lyr,
                    target_crs=reproject_to_crs,
                    layer_name=f"{base_name} - {g_label} ({reproject_to_crs.authid()})",
                )
                if reprojected:
                    final_layer = reprojected
                else:
                    QgsMessageLog.logMessage(
                        f"Reprojection impossible pour '{g_label}' : calque conservé dans {effective_crs.authid()} "
                        f"(reprojection à la volée par QGIS).",
                        cls.LOG_TAG, Qgis.Warning,
                    )

            # Export to persistent GeoPackage database if requested
            if output_gpkg:
                gpkg_lyr = cls._write_layer_to_gpkg(
                    final_layer, output_gpkg, f"{base_name}_{g_suffix}", f"{base_name} - {g_label}"
                )
                if gpkg_lyr is not None:
                    final_layer = gpkg_lyr

            cls.apply_cad_symbology(final_layer, g_type, cad_layer_styles=cad_layer_styles)
            # Provenance used by the DXF export to write real BLOCK definitions + INSERTs.
            final_layer.setCustomProperty("cad_suite/import_id", import_id)
            final_layer.setCustomProperty("cad_suite/role", g_suffix)
            final_layer.setCustomProperty("cad_suite/source_path", os.path.abspath(file_path))
            final_layer.setCustomProperty("cad_suite/source_dxf", os.path.abspath(actual_dxf_path))
            final_layer.setCustomProperty("cad_suite/source_crs", effective_crs.toWkt())
            final_layer.setCustomProperty("cad_suite/source_crs_authid", effective_crs.authid())
            final_layer.setCustomProperty("cad_suite/unit_scale", unit_scale)
            final_layer.setCustomProperty("cad_suite/offset", f"{g_offset[0]!r},{g_offset[1]!r}")
            if georef is not None:
                final_layer.setCustomProperty("cad_suite/georef_source", georef.source)
            imported_layers.append(final_layer)

        # Add layers to project in a dedicated Layer Group
        if imported_layers:
            root = QgsProject.instance().layerTreeRoot()
            final_crs = reproject_to_crs if do_reproject else effective_crs
            group_name = f"📐 Dessin CAO : {base_name} [{final_crs.authid() or final_crs.description()}]"
            grp = root.findGroup(group_name)
            if not grp:
                grp = root.addGroup(group_name)

            for lyr in imported_layers:
                QgsProject.instance().addMapLayer(lyr, False)
                grp.addLayer(lyr)
                if "Hachures" in lyr.name():
                    node = grp.findLayer(lyr.id())
                    if node:
                        node.setItemVisibilityChecked(False)

            # Harmonize project CRS if project was unconfigured, empty, or using default CRS
            proj = QgsProject.instance()
            cur_crs = proj.crs()
            if final_crs and final_crs.isValid():
                is_fresh_project = (len(proj.mapLayers()) <= len(imported_layers))
                if not cur_crs.isValid() or cur_crs.authid() in ("", "EPSG:4326") or is_fresh_project:
                    proj.setCrs(final_crs)

            # Map canvas destination CRS and extent synchronization to prevent empty black void
            canvas = None
            try:
                from qgis.utils import iface
                canvas = iface.mapCanvas() if iface else None
            except Exception:
                canvas = None

            if canvas:
                try:
                    if final_crs and final_crs.isValid():
                        canvas.setDestinationCrs(final_crs)
                    combined_extent = QgsRectangle()
                    combined_extent.setNull()
                    for lyr in imported_layers:
                        if lyr.isValid() and not lyr.extent().isEmpty():
                            combined_extent.combineExtentWith(lyr.extent())
                    if not combined_extent.isNull() and not combined_extent.isEmpty():
                        combined_extent.scale(1.08)
                        canvas.setExtent(combined_extent)
                    canvas.refresh()
                except Exception as ex:
                    QgsMessageLog.logMessage(f"Synchronisation canevas : {ex}", cls.LOG_TAG, Qgis.Warning)

            QgsMessageLog.logMessage(
                f"Import CAO réussi : {len(imported_layers)} calques créés dans le groupe '{group_name}' (SCR: {final_crs.authid()})",
                cls.LOG_TAG,
                Qgis.Info,
            )

            # Original GIS layers carried by our XDATA / schema (round trip).
            cls.last_restored_layers = []
            if restore_gis and cls._dxf_contains(actual_dxf_path, b"QGIS_CAD_SUITE"):
                restored = cls._restore_gis_layers_from_dxf(
                    file_path, actual_dxf_path, effective_crs, final_crs if do_reproject else None,
                    keep_curves, base_name, {lyr.name() for lyr in imported_layers},
                )
                cls.last_restored_layers = restored
                imported_layers.extend(restored)

        return imported_layers

    # -------------------------------------------------------------
    # Georeferencing / round-trip helpers (CAD <-> GIS bridge)
    # -------------------------------------------------------------
    # Original GIS layers rebuilt by the last import (see import_cad_drawing).
    last_restored_layers: List[QgsVectorLayer] = []

    @classmethod
    def _read_drawing_georef(cls, file_path: str, actual_dxf_path: str):
        """cad_georef.read_georef for a drawing (sidecar .prj looked up next to the DWG too)."""
        try:
            from .cad_georef import read_georef
        except Exception as e:
            QgsMessageLog.logMessage(f"Module de géoréférencement indisponible : {e}", cls.LOG_TAG, Qgis.Warning)
            return None
        prj = os.path.splitext(file_path)[0] + ".prj"
        try:
            g = read_georef(actual_dxf_path, prj_path=prj if os.path.exists(prj) else None,
                            source_path=file_path)
        except Exception as e:
            QgsMessageLog.logMessage(f"Lecture du géoréférencement impossible : {e}", cls.LOG_TAG, Qgis.Warning)
            return None
        # Header units only rescale towards a projected CRS in metric sub-units (mm/cm/dm):
        # inches/feet are template defaults (GDAL, acad.dwt) and a local drawing scaled
        # into "degrees" is a false positive. Fall back to the plain heuristics then.
        if g is not None and g.source == "header" and (
                g.insunits not in (4, 5, 14) or (g.crs is not None and g.crs.isGeographic())):
            return None
        return g

    @classmethod
    def detect_drawing_georef(cls, file_path: str, actual_dxf_path: Optional[str] = None) -> dict:
        """
        Same dict as ``detect_cad_crs_heuristics`` but georeferencing stored in the drawing
        (XRECORD / GEODATA / .prj) wins: confidence 100 %, reason from the georef notes,
        plus ``georef`` (cad_georef.GeoRef or None). Used by the CRS import dialog.
        """
        target = actual_dxf_path
        if not target and str(file_path).lower().endswith(".dwg"):
            target = cls.convert_dwg_to_dxf(file_path)
        elif not target:
            target = file_path
        georef = cls._read_drawing_georef(file_path, target) if target and os.path.exists(target) else None
        if georef is not None and georef.source in ("geodata", "prj", "user") \
                and georef.crs is not None and georef.crs.isValid():
            crs = georef.crs
            label = {"geodata": "géoréférencement intégré au dessin", "prj": "fichier .prj compagnon",
                     "user": "SCR utilisateur"}[georef.source]
            reason = f"SCR lu dans le dessin ({label}) : {crs.authid() or crs.description()}."
            if not georef.is_identity:
                reason += (f" Unités ×{georef.unit_scale:g}, origine locale "
                           f"({georef.offset[0]:.3f}, {georef.offset[1]:.3f}).")
            return {
                "crs": crs, "epsg": crs.authid(), "desc": crs.description(),
                "confidence": int(round(max(0.9, georef.confidence) * 100)),
                "reason": reason, "extent": None, "center_x": 0.0, "center_y": 0.0,
                "is_local": False, "candidates": [crs.authid()], "converted_dxf_path": target,
                "georef": georef,
            }
        det = cls.detect_cad_crs_heuristics(file_path, target)
        det["georef"] = georef
        if georef is not None and georef.source == "header" and georef.crs is not None and georef.crs.isValid():
            det.update({"crs": georef.crs, "epsg": georef.crs.authid(), "desc": georef.crs.description(),
                        "confidence": int(round(georef.confidence * 100)), "is_local": False,
                        "reason": " ".join(georef.notes)})
        return det

    @classmethod
    def _apply_georef_to_layers(cls, layers, georef, crs) -> None:
        """Scale / offset freshly imported memory layers to true coordinates (texts heights too)."""
        import dataclasses
        try:
            from .cad_georef import apply_georef_to_layer
        except Exception:
            return
        g = dataclasses.replace(georef, crs=crs)
        s = float(georef.unit_scale or 1.0)
        for lyr in layers:
            if lyr is None or lyr.providerType() != "memory":
                continue
            if not apply_georef_to_layer(lyr, g):
                QgsMessageLog.logMessage(f"Géoréférencement non appliqué à « {lyr.name()} ».", cls.LOG_TAG, Qgis.Warning)
                continue
            h_idx = lyr.fields().indexFromName("Height")
            if s != 1.0 and h_idx >= 0:
                changes = {}
                for f in lyr.getFeatures(QgsFeatureRequest().setSubsetOfAttributes([h_idx])):
                    v = f[h_idx]
                    if v not in (None, "") and str(v) != "NULL":
                        changes[f.id()] = {h_idx: float(v) * s}
                if changes:
                    lyr.dataProvider().changeAttributeValues(changes)
        QgsMessageLog.logMessage(
            f"Géoréférencement appliqué ({georef.source}) : unités ×{georef.unit_scale:g}, "
            f"origine ({georef.offset[0]:.3f}, {georef.offset[1]:.3f}).", cls.LOG_TAG, Qgis.Info)

    @classmethod
    def _restore_gis_layers_from_dxf(cls, file_path, actual_dxf_path, crs, reproject_to, keep_curves,
                                     base_name, taken_names=()) -> List[QgsVectorLayer]:
        """Rebuild the original GIS layers (XDATA + schema) in a dedicated layer group."""
        try:
            from .cad_gis_bridge import restore_gis_layers
        except Exception as e:
            QgsMessageLog.logMessage(f"Restauration des couches SIG indisponible : {e}", cls.LOG_TAG, Qgis.Warning)
            return []
        try:
            layers = restore_gis_layers(actual_dxf_path, crs=crs, keep_curves=keep_curves) or []
        except Exception as e:
            QgsMessageLog.logMessage(f"Restauration des couches SIG impossible : {e}", cls.LOG_TAG, Qgis.Warning)
            return []
        out = []
        for lyr in layers:
            if lyr is None or not lyr.isValid():
                continue
            if reproject_to is not None and reproject_to.isValid() and lyr.crs() != reproject_to:
                lyr = cls.reproject_vector_layer(lyr, reproject_to, lyr.name()) or lyr
            if lyr.name() in taken_names:  # same name as a CAD layer of this import
                lyr.setName(f"{lyr.name()} (SIG restauré)")
            lyr.setCustomProperty("cad_suite/role", "gis_restored")
            lyr.setCustomProperty("cad_suite/source_path", os.path.abspath(file_path))
            out.append(lyr)
        if out:
            root = QgsProject.instance().layerTreeRoot()
            fcrs = out[0].crs()
            gname = f"🔁 Couches SIG restaurées : {base_name} [{fcrs.authid() or fcrs.description()}]"
            grp = root.findGroup(gname)
            if grp is None:
                grp = root.insertGroup(0, gname)
            for lyr in out:
                QgsProject.instance().addMapLayer(lyr, False)
                grp.addLayer(lyr)
            QgsMessageLog.logMessage(f"{len(out)} couche(s) SIG d'origine restaurée(s) depuis les XDATA.",
                                     cls.LOG_TAG, Qgis.Info)
        return out

    @classmethod
    def convert_dxf_to_dwg(cls, dxf_path: str, dwg_path: str, version: str = "ACAD2018") -> bool:
        """Convert a DXF into a DWG with ODA File Converter (``version`` e.g. ACAD2018)."""
        import shutil
        import subprocess
        import tempfile

        if not dxf_path or not os.path.exists(dxf_path):
            cls._set_error(f"Fichier DXF introuvable : {dxf_path}")
            return False
        oda_exe = cls.find_oda_converter()
        if not oda_exe:
            cls._set_error(
                "ODA File Converter introuvable : l'export DWG est impossible. Installez ODA File "
                "Converter (gratuit) ou exportez au format DXF.", Qgis.Warning)
            return False
        work = tempfile.mkdtemp(prefix="qgis_cad_suite_dxf2dwg_")
        try:
            in_dir, out_dir = os.path.join(work, "in"), os.path.join(work, "out")
            os.makedirs(in_dir)
            os.makedirs(out_dir)
            shutil.copyfile(dxf_path, os.path.join(in_dir, "drawing.dxf"))
            cmd = [oda_exe, in_dir, out_dir, version, "DWG", "0", "1", "drawing.dxf"]
            size = os.path.getsize(dxf_path)
            timeout = max(120, int(size / (1024 * 1024) * 10))
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            try:
                res = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=flags)
            except subprocess.TimeoutExpired:
                cls._set_error(f"Conversion ODA DXF -> DWG interrompue après {timeout} s.")
                return False
            out = os.path.join(out_dir, "drawing.dwg")
            if not os.path.exists(out) or os.path.getsize(out) == 0:
                err = (res.stderr or b"").decode("utf-8", "replace").strip()
                cls._set_error(f"Échec de la conversion ODA DXF -> DWG (code {res.returncode}) : {err or 'aucun DWG produit'}")
                return False
            os.makedirs(os.path.dirname(os.path.abspath(dwg_path)), exist_ok=True)
            tmp = dwg_path + ".part"
            shutil.copyfile(out, tmp)
            os.replace(tmp, dwg_path)
            return True
        except Exception as e:
            cls._set_error(f"Exception lors de la conversion ODA DXF -> DWG : {e}")
            return False
        finally:
            shutil.rmtree(work, ignore_errors=True)

    @classmethod
    def export_gis_to_cad(
        cls,
        layers: List[QgsVectorLayer],
        output_path: str,
        crs: Optional[QgsCoordinateReferenceSystem] = None,
        fmt: str = "dxf",
        options: Optional[dict] = None,
    ) -> bool:
        """
        Round-trippable GIS -> DXF/DWG export (ezdxf):
        - true geometry (arcs/bulges, circles, holes, Z) through ``cad_geometry``;
        - QGIS symbology (LAYER table, LTYPE, per-entity overrides) through ``cad_symbology``;
        - feature identity + typed attributes (APPID, schema XRECORD, per-feature XDATA with
          a stable uid, written back to a ``cad_uid`` field when the layer can store it)
          through ``cad_gis_bridge``;
        - georeferencing (GEODATA, XRECORD, $INSUNITS, .prj sidecar) through ``cad_georef``,
          with a local origin when coordinates exceed 1e5 (``options['offset']``: True/auto,
          False, or an explicit (x, y));
        - layer labels as TEXT/MTEXT on ``<layer>_ETIQ``;
        - layers created by the CAD import keep real BLOCK definitions + INSERTs, also when
          reprojected.
        ``fmt='dwg'`` converts the DXF with ODA File Converter (ACAD2018); the .prj stays next
        to the DWG. Options: offset, keep_curves (True), hatch_polygons (False), labels (True),
        xdata (True), xdata_cad_layers (True), identity_copies (False: also write the
        exploded block copies / civil texts of imported drawings, with their uid, on a frozen
        layer -- complete identity but ~15x larger files), write_uid (True), symbology_scale (1000),
        coord_decimals (9; 4 when only CAD-import layers), dwg_version ('ACAD2018').
        Returns False (never raises) on failure; see ``last_error``. Statistics of the last
        export are in ``last_export_stats``.
        """
        cls.last_error = ""
        try:
            return cls._export_gis_to_cad_impl(layers, output_path, crs, fmt, dict(options or {}))
        except Exception as e:
            import traceback
            QgsMessageLog.logMessage(traceback.format_exc(), cls.LOG_TAG, Qgis.Critical)
            cls._set_error(f"Échec de l'export CAO : {e}")
            return False

    last_export_stats: dict = {}

    @classmethod
    def _export_gis_to_cad_impl(cls, layers, output_path, crs, fmt, options) -> bool:
        import shutil
        import tempfile
        from . import dxf_block_export as dbx

        fmt = (fmt or "").lower().lstrip(".") or os.path.splitext(str(output_path))[1].lower().lstrip(".") or "dxf"
        if fmt not in ("dxf", "dwg"):
            cls._set_error(f"Format d'export CAO non pris en charge : {fmt} (DXF ou DWG).")
            return False
        if not output_path:
            cls._set_error("Chemin de sortie CAO non défini.")
            return False
        if not str(output_path).lower().endswith("." + fmt):
            output_path = os.path.splitext(str(output_path))[0] + "." + fmt
        if not dbx.ezdxf_available():
            cls._set_error("Le module Python 'ezdxf' est requis pour l'export CAO aller-retour.")
            return False

        vec_layers = [
            lyr for lyr in (layers or [])
            if isinstance(lyr, QgsVectorLayer) and lyr.isValid() and lyr.isSpatial()
        ]
        # Geometry-less tables travel as XRECORD rows (no CAD entity can carry them).
        table_layers = [
            lyr for lyr in (layers or [])
            if isinstance(lyr, QgsVectorLayer) and lyr.isValid() and not lyr.isSpatial()
        ]
        if not vec_layers:
            cls._set_error("Aucun calque vectoriel valide à exporter.", Qgis.Warning)
            return False
        export_crs = crs if (crs and crs.isValid()) else QgsProject.instance().crs()
        if not export_crs.isValid():
            export_crs = vec_layers[0].crs()
        ctx = QgsProject.instance().transformContext()
        extent = dbx.layers_extent(vec_layers, export_crs, ctx)
        if extent.isNull():
            cls._set_error("Les calques à exporter ne contiennent aucune entité.", Qgis.Warning)
            return False
        if extent.width() == 0 or extent.height() == 0:
            extent.grow(1.0)

        # ---- local origin
        opt_off = options.get("offset", True)
        offset = (0.0, 0.0)
        if isinstance(opt_off, (tuple, list)) and len(opt_off) >= 2:
            offset = (float(opt_off[0]), float(opt_off[1]))
        elif opt_off is True or opt_off is None:
            big = max(abs(extent.xMinimum()), abs(extent.xMaximum()), abs(extent.yMinimum()), abs(extent.yMaximum()))
            if big > 1e5 and not export_crs.isGeographic():
                try:
                    from .cad_georef import suggest_local_offset
                    offset = tuple(suggest_local_offset(extent, export_crs))
                except Exception:
                    offset = (math.floor(extent.xMinimum() / 1000.0) * 1000.0,
                              math.floor(extent.yMinimum() / 1000.0) * 1000.0)
                # Extent mixing true coordinates and stray objects near 0,0: no origin can keep
                # the drawing small, keep true coordinates rather than an arbitrary shift.
                if max(extent.xMaximum() - offset[0], extent.yMaximum() - offset[1]) > 1e6:
                    QgsMessageLog.logMessage(
                        "Origine locale non appliquée : l'emprise des calques dépasse 1 000 km "
                        "(objets isolés loin des données ?).", cls.LOG_TAG, Qgis.Warning)
                    offset = (0.0, 0.0)

        def _log(m):
            QgsMessageLog.logMessage(m, cls.LOG_TAG, Qgis.Info)

        cad_layers = [lyr for lyr in vec_layers if dbx.is_cad_import_layer(lyr)]
        gis_layers = [lyr for lyr in vec_layers if not dbx.is_cad_import_layer(lyr)]
        doc = dbx.new_document(export_crs)
        stats = {"gis_layers": [], "offset": offset, "format": fmt}

        hook = None
        bridge = None
        if cad_layers and options.get("xdata_cad_layers", True) and options.get("xdata", True):
            try:
                from . import cad_gis_bridge as bridge
                bridge.ensure_appid(doc)
                uid_maps = {}

                def hook(entity, lyr, feat):
                    m = uid_maps.get(lyr.id())
                    if m is None:
                        m = uid_maps[lyr.id()] = dbx.ensure_feature_uids(lyr, write_back=False)
                    bridge.attach_feature_xdata(entity, bridge.bridge_layer_key(doc, lyr), feat, m.get(feat.id()) or
                                                dbx.deterministic_uid(lyr, feat.id()))
            except Exception as e:
                _log(f"XDATA des calques CAO ignorées : {e}")
                hook = None
        if cad_layers:
            if hook is not None and bridge is not None:
                for lyr in cad_layers:
                    role = lyr.customProperty("cad_suite/role", "")
                    info = dbx._schema_source_info(
                        lyr, dbx.CIVIL_LAYER if role == "civils_annot" else "", None,
                        export_crs, offset, "deterministic")
                    info["cad_role"] = role
                    bridge.write_layer_schema(doc, bridge.bridge_layer_key(doc, lyr), lyr.fields(), info)
            stats["cad"] = dbx.write_cad_layers(doc, cad_layers, export_crs, offset, manager_cls=cls,
                                                log=_log, entity_hook=hook,
                                                hidden_layer=dbx.HIDDEN_LAYER if hook is not None else None,
                                                hidden_exploded=bool(options.get("identity_copies", False)))
        used = {name.upper() for name in (lt.dxf.name for lt in doc.layers)}
        for lyr in gis_layers:
            stats["gis_layers"].append(dbx.write_gis_layer(doc, lyr, export_crs, offset, options, used, _log))
        if table_layers and options.get("xdata", True):
            stats["tables"] = {}
            try:
                from . import cad_gis_bridge as tbridge
                tbridge.ensure_appid(doc)
                for lyr in table_layers:
                    key = tbridge.bridge_layer_key(doc, lyr)
                    tbridge.write_layer_schema(doc, key, lyr.fields(), dbx._schema_source_info(
                        lyr, "", None, export_crs, offset, "none"))
                    stats["tables"][lyr.name()] = tbridge.write_table_rows(doc, key, lyr)
            except Exception as e:
                _log(f"Tables sans géométrie non écrites : {e}")

        # ---- georeferencing (GEODATA + XRECORD + header units + .prj next to the final file)
        georef_ok = False
        try:
            from .cad_georef import write_georef
            georef_ok = write_georef(doc, output_path, export_crs, offset, dbx.insunits_for_crs(export_crs) or 6)
            if not georef_ok:
                from . import cad_georef
                _log(f"Géoréférencement non écrit : {cad_georef.last_error}")
        except Exception as e:
            _log(f"Géoréférencement non écrit : {e}")
        stats["georef"] = georef_ok

        local_ext = QgsRectangle(extent.xMinimum() - offset[0], extent.yMinimum() - offset[1],
                                 extent.xMaximum() - offset[0], extent.yMaximum() - offset[1])
        decimals = options.get("coord_decimals")
        if decimals is None:
            # 0.1 mm only for a plain CAD re-export; entities carrying a uid keep full
            # precision so that an unedited drawing syncs with no geometry change.
            decimals = 4 if (cad_layers and not gis_layers and hook is None and not export_crs.isGeographic()) else (
                12 if export_crs.isGeographic() else 9)
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        if fmt == "dxf":
            dbx.finalize_document(doc, output_path, local_ext, decimals)
        else:
            work = tempfile.mkdtemp(prefix="qgis_cad_suite_export_")
            try:
                tmp_dxf = os.path.join(work, "drawing.dxf")
                dbx.finalize_document(doc, tmp_dxf, local_ext, decimals)
                if options.get("keep_dxf"):
                    shutil.copyfile(tmp_dxf, os.path.splitext(output_path)[0] + ".dxf")
                if not cls.convert_dxf_to_dwg(tmp_dxf, output_path, options.get("dwg_version", "ACAD2018")):
                    return False
            finally:
                shutil.rmtree(work, ignore_errors=True)
        cls.last_export_stats = stats
        n_ent = sum(s.get("entities", 0) for s in stats["gis_layers"]) + stats.get("cad", {}).get("entities", 0)
        QgsMessageLog.logMessage(
            f"Export CAO ({fmt.upper()}) : {output_path} — {n_ent} entités, {len(gis_layers)} couche(s) SIG, "
            f"{len(cad_layers)} calque(s) CAO, origine locale ({offset[0]:.0f}, {offset[1]:.0f}).",
            cls.LOG_TAG, Qgis.Info)
        return os.path.exists(output_path) and os.path.getsize(output_path) > 0

    @staticmethod
    def _gpkg_table_name(name: str) -> str:
        """Sanitised GeoPackage table name (ASCII letters/digits/underscore, accents folded)."""
        import unicodedata
        s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode("ascii")
        s = "".join(c if c.isalnum() else "_" for c in s).strip("_").lower()
        while "__" in s:
            s = s.replace("__", "_")
        if not s or s[0].isdigit():
            s = "cad_" + s
        return s[:60]

    @classmethod
    def _write_layer_to_gpkg(cls, layer: QgsVectorLayer, gpkg_path: str, table_name: str,
                             display_name: Optional[str] = None) -> Optional[QgsVectorLayer]:
        """Write one layer into a GeoPackage (QGIS 3 & 4 API) and return the reloaded GPKG layer."""
        from qgis.core import QgsVectorFileWriter
        try:
            gpkg_dir = os.path.dirname(os.path.abspath(gpkg_path))
            os.makedirs(gpkg_dir, exist_ok=True)
            tbl = cls._gpkg_table_name(table_name)

            save_opts = QgsVectorFileWriter.SaveVectorOptions()
            save_opts.driverName = "GPKG"
            save_opts.layerName = tbl
            save_opts.fileEncoding = "UTF-8"
            save_opts.actionOnExistingFile = (
                QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteLayer
                if os.path.exists(gpkg_path)
                else QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteFile
            )
            res = QgsVectorFileWriter.writeAsVectorFormatV3(
                layer, gpkg_path, QgsProject.instance().transformContext(), save_opts
            )
            no_err = QgsVectorFileWriter.WriterError.NoError if hasattr(QgsVectorFileWriter, "WriterError") else 0
            if res[0] != no_err:
                cls._set_error(f"Écriture GeoPackage échouée pour '{layer.name()}' : {res[1]}", Qgis.Warning)
                return None
            opts = QgsVectorLayer.LayerOptions()
            opts.skipCrsValidation = True
            gpkg_lyr = QgsVectorLayer(f"{gpkg_path}|layername={tbl}", display_name or layer.name(), "ogr", opts)
            if not gpkg_lyr.isValid():
                cls._set_error(f"Calque GeoPackage illisible après écriture : {tbl}", Qgis.Warning)
                return None
            if layer.crs().isValid() and gpkg_lyr.crs() != layer.crs():
                gpkg_lyr.setCrs(layer.crs())
            QgsMessageLog.logMessage(f"Calque CAO sauvegardé dans GeoPackage: {tbl}", cls.LOG_TAG, Qgis.Info)
            return gpkg_lyr
        except Exception as ex:
            cls._set_error(f"Export GeoPackage non bloquant : {ex}", Qgis.Warning)
            return None

    # -------------------------------------------------------------
    # CAD <-> GIS Interoperability Utilities
    # -------------------------------------------------------------
    @classmethod
    def convert_gis_to_cad(
        cls,
        layer: QgsVectorLayer,
        layer_name: Optional[str] = None,
    ) -> Optional[QgsVectorLayer]:
        """
        Convert any QGIS GIS vector layer into an editable CAD drafting layer.
        Ensures full CAD schema (cad_id, Layer, Color, Linetype, Lineweight, Elevation,
        Cad_Type, Entity_Type, Text, Note, Arrowhead, GIS_Ref, Length_m, Area_m2),
        intelligently migrates GIS attribute labels into CAD annotation notes,
        applies AutoCAD dark ByLayer categorized symbology with halo labeling, and starts an editing session.
        """
        if not layer or not layer.isValid():
            return None

        if layer_name:
            layer.setName(layer_name)

        from qgis.core import QgsField, QgsVectorDataProvider

        pr = layer.dataProvider()
        caps = pr.capabilities()
        vpc = getattr(Qgis, "VectorProviderCapability", None)
        cap_add = getattr(vpc, "AddAttributes", None) if vpc else getattr(QgsVectorDataProvider, "AddAttributes")
        cap_change = getattr(vpc, "ChangeAttributeValues", None) if vpc else getattr(QgsVectorDataProvider, "ChangeAttributeValues")
        if not (caps & cap_add) or not (caps & cap_change):
            cls._set_error(
                f"La couche « {layer.name()} » est en lecture seule (format {pr.name()}) : "
                f"exportez-la d'abord en GeoPackage pour la convertir en calque CAO.",
                Qgis.Warning,
            )
            return None

        if not layer.isEditable() and not layer.startEditing():
            cls._set_error(f"Impossible de passer la couche « {layer.name()} » en mode édition.", Qgis.Warning)
            return None

        existing_names = [f.name().lower() for f in layer.fields()]

        new_fields = []
        # QGIS 4 / Qt6 rejects QVariant types and ints in QgsField(): use QMetaType when available
        string_type = _field_type("string")
        double_type = _field_type("double")

        schema_defs = [
            ("cad_id", string_type),
            ("entity_semantic", string_type),
            ("source_layer_id", string_type),
            ("source_layer_name", string_type),
            ("source_pk_name", string_type),
            ("source_pk_val", string_type),
            ("sync_mode", string_type),
            ("sync_timestamp", string_type),
            ("Layer", string_type),
            ("Color", string_type),
            ("Linetype", string_type),
            ("Lineweight", double_type),
            ("Elevation", double_type),
            ("Cad_Type", string_type),
            ("Entity_Type", string_type),
            ("Text", string_type),
            ("Note", string_type),
            ("Arrowhead", string_type),
            ("GIS_Ref", string_type),
            ("Length_m", double_type),
            ("Area_m2", double_type),
        ]

        for fname, ftype in schema_defs:
            if fname.lower() not in existing_names:
                new_fields.append(QgsField(fname, ftype))

        if new_fields:
            pr.addAttributes(new_fields)
            layer.updateFields()

        layer_name = layer.name()
        f_idx_cad_id = layer.fields().indexFromName("cad_id")
        f_idx_sem = layer.fields().indexFromName("entity_semantic")
        f_idx_s_lid = layer.fields().indexFromName("source_layer_id")
        f_idx_s_lname = layer.fields().indexFromName("source_layer_name")
        f_idx_s_pkname = layer.fields().indexFromName("source_pk_name")
        f_idx_s_pkval = layer.fields().indexFromName("source_pk_val")
        f_idx_sync_mode = layer.fields().indexFromName("sync_mode")
        f_idx_sync_ts = layer.fields().indexFromName("sync_timestamp")
        f_idx_layer = layer.fields().indexFromName("Layer")
        f_idx_color = layer.fields().indexFromName("Color")
        f_idx_ltype = layer.fields().indexFromName("Linetype")
        f_idx_etype = layer.fields().indexFromName("Entity_Type")
        f_idx_text = layer.fields().indexFromName("Text")
        f_idx_note = layer.fields().indexFromName("Note")
        f_idx_gis_ref = layer.fields().indexFromName("GIS_Ref")
        f_idx_len = layer.fields().indexFromName("Length_m")
        f_idx_area = layer.fields().indexFromName("Area_m2")

        # Detect best GIS label field to populate CAD annotation notes
        all_fnames = {f.name().lower(): f.name() for f in layer.fields()}
        gis_label_col = None
        for candidate in ["nom", "name", "label", "identifiant", "id", "code", "section", "numero", "type", "libelle", "ref"]:
            if candidate in all_fnames and candidate not in ["cad_id", "entity_type", "color", "linetype", "layer"]:
                gis_label_col = all_fnames[candidate]
                break

        if not gis_label_col:
            for k, orig_name in all_fnames.items():
                if k in ["cad_id", "entity_type", "color", "linetype", "layer", "text", "note", "arrowhead", "gis_ref", "cad_type"]:
                    continue
                if any(cand in k for cand in ["id", "nom", "name", "num", "code", "parcell", "ref", "label"]):
                    gis_label_col = orig_name
                    break

        if not gis_label_col:
            cad_standard_fields = {
                "cad_id", "entity_semantic", "source_layer_id", "source_layer_name",
                "source_pk_name", "source_pk_val", "sync_mode", "sync_timestamp",
                "layer", "color", "linetype", "lineweight", "elevation", "cad_type",
                "entity_type", "text", "note", "arrowhead", "gis_ref", "length_m", "area_m2"
            }
            for f in layer.fields():
                if f.name().lower() not in cad_standard_fields:
                    gis_label_col = f.name()
                    break

        # Detect primary key attribute for durable linkage
        pk_name = "id"
        pk_indexes = layer.primaryKeyAttributes() if hasattr(layer, "primaryKeyAttributes") else []
        if pk_indexes and pk_indexes[0] < layer.fields().count():
            pk_name = layer.fields().at(pk_indexes[0]).name()
        else:
            for cand in ["id", "fid", "code", "identifiant", "gid", "numero", "objectid"]:
                if cand in all_fnames:
                    pk_name = all_fnames[cand]
                    break

        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

        for feat in layer.getFeatures():
            updates = {}
            if f_idx_cad_id >= 0 and not feat["cad_id"]:
                updates[f_idx_cad_id] = str(uuid.uuid4())
            if f_idx_s_lid >= 0 and not feat["source_layer_id"]:
                updates[f_idx_s_lid] = layer.id()
            if f_idx_s_lname >= 0 and not feat["source_layer_name"]:
                updates[f_idx_s_lname] = layer_name
            if f_idx_s_pkname >= 0 and not feat["source_pk_name"]:
                updates[f_idx_s_pkname] = pk_name
            pk_val = str(feat[pk_name]) if pk_name in [f.name() for f in layer.fields()] else str(feat.id())
            if f_idx_s_pkval >= 0 and not feat["source_pk_val"]:
                updates[f_idx_s_pkval] = pk_val
            if f_idx_sync_mode >= 0 and not feat["sync_mode"]:
                updates[f_idx_sync_mode] = "BIDIRECTIONAL"
            if f_idx_sync_ts >= 0 and not feat["sync_timestamp"]:
                updates[f_idx_sync_ts] = now_iso
            if f_idx_gis_ref >= 0 and not feat["GIS_Ref"]:
                updates[f_idx_gis_ref] = f"{layer.id()}:{pk_name}={pk_val}"

            if f_idx_layer >= 0 and not feat["Layer"]:
                updates[f_idx_layer] = layer_name
            if f_idx_color >= 0 and not feat["Color"]:
                updates[f_idx_color] = "#00e5ff"
            if f_idx_ltype >= 0 and not feat["Linetype"]:
                updates[f_idx_ltype] = "Continuous"

            # Determine default Entity_Type from geometry
            geom = feat.geometry()
            if f_idx_etype >= 0 and not feat["Entity_Type"]:
                if geom and not geom.isEmpty():
                    t = geom.type()
                    if t == Qgis.GeometryType.Line:
                        updates[f_idx_etype] = "LINE"
                    elif t == Qgis.GeometryType.Polygon:
                        updates[f_idx_etype] = "POLYGON"
                    elif t == Qgis.GeometryType.Point:
                        updates[f_idx_etype] = "POINT"

            # Intelligent label migration from GIS attributes
            if gis_label_col and (f_idx_text >= 0 or f_idx_note >= 0):
                val = feat[gis_label_col]
                if val is not None and str(val).strip():
                    if f_idx_text >= 0 and not feat["Text"]:
                        updates[f_idx_text] = str(val)
                    if f_idx_note >= 0 and not feat["Note"]:
                        updates[f_idx_note] = str(val)

            # Metric geometry attributes
            if geom and not geom.isEmpty():
                if f_idx_len >= 0 and geom.type() == Qgis.GeometryType.Line and not feat["Length_m"]:
                    updates[f_idx_len] = round(geom.length(), 3)
                if f_idx_area >= 0 and geom.type() == Qgis.GeometryType.Polygon and not feat["Area_m2"]:
                    updates[f_idx_area] = round(geom.area(), 3)

            # Assign semantic role
            if f_idx_sem >= 0 and not feat["entity_semantic"]:
                updates[f_idx_sem] = cls.classify_entity_semantic(feat, layer)

            if updates:
                layer.changeAttributeValues(feat.id(), updates)

        if layer.isEditable():
            layer.commitChanges()
            layer.startEditing()

        geom_type_str = {0: "Point", 1: "LineString", 2: "Polygon"}.get(int(layer.geometryType()), "LineString")
        cls.apply_cad_symbology(layer, geom_type_str)

        QgsMessageLog.logMessage(f"Couche SIG convertie en calque CAO : {layer_name}", cls.LOG_TAG, Qgis.Info)
        return layer

    @classmethod
    def _is_arrow_part(cls, part) -> bool:
        """Return True if part is an authentic closed triangular or sharp V arrowhead."""
        if not part or len(part) not in (3, 4):
            return False
        # Closed triangle: 4 points where first == last
        if len(part) == 4 and (
            part[0] == part[3] or math.hypot(part[0].x() - part[3].x(), part[0].y() - part[3].y()) < 1e-3
        ):
            return True
        # Open sharp V-shape: 3 points with acute angle (< 90 deg) at apex part[1]
        if len(part) == 3:
            v1_dx = part[0].x() - part[1].x()
            v1_dy = part[0].y() - part[1].y()
            v2_dx = part[2].x() - part[1].x()
            v2_dy = part[2].y() - part[1].y()
            len1 = math.hypot(v1_dx, v1_dy)
            len2 = math.hypot(v2_dx, v2_dy)
            if len1 > 1e-4 and len2 > 1e-4:
                cos_a = (v1_dx * v2_dx + v1_dy * v2_dy) / (len1 * len2)
                if cos_a > 0.3:  # angle < 72 deg
                    return True
        return False

    @classmethod
    def _has_arrow_geometry(cls, feature) -> bool:
        """Check if feature geometry contains an arrowhead subpart (triangular or V-shape)."""
        geom = feature.geometry() if hasattr(feature, "geometry") else feature
        if not geom or geom.isEmpty() or not geom.isMultipart():
            return False
        try:
            lines = geom.asMultiPolyline()
        except Exception:
            return False
        if len(lines) < 2:
            return False

        arrow_part = None
        line_part = None
        for part in lines:
            if cls._is_arrow_part(part):
                arrow_part = part
            elif len(part) in (2, 3, 4, 5):
                line_part = part

        if arrow_part and line_part:
            tip = arrow_part[0] if len(arrow_part) == 4 else arrow_part[1]
            d_start = math.hypot(tip.x() - line_part[0].x(), tip.y() - line_part[0].y())
            d_end = math.hypot(tip.x() - line_part[-1].x(), tip.y() - line_part[-1].y())
            if d_start < 1e-3 or d_end < 1e-3:
                return True
        return False

    @classmethod
    def classify_entity_semantic(cls, feature, layer: Optional[QgsVectorLayer] = None) -> str:
        """
        Intelligently classify a CAD or GIS feature into its true semantic role
        using structured native evidence (entity types, schema conventions,
        labeling/annotation configs, and morphology fallback).
        """
        fnames = [f.name().lower() for f in feature.fields()] if hasattr(feature, "fields") else []
        def get_val(key):
            for k in [key, key.lower(), key.upper()]:
                if k.lower() in fnames:
                    try:
                        return feature[k]
                    except Exception:
                        pass
            return None

        # 1. Explicit semantic role if already stamped
        explicit_role = str(get_val("entity_semantic") or "").strip().upper()
        if explicit_role in (
            CAD_ROLE_LINE,
            CAD_ROLE_GIS_ARROW,
            CAD_ROLE_LEADER,
            CAD_ROLE_SHARED_LEADER,
            CAD_ROLE_DIMENSION,
            CAD_ROLE_BLOCK,
            CAD_ROLE_TEXT,
            CAD_ROLE_POLYGON,
            CAD_ROLE_POINT,
        ):
            return explicit_role

        ent_type = str(get_val("Entity_Type") or "").upper()
        cad_type = str(get_val("Cad_Type") or "").upper()
        arrow = str(get_val("Arrowhead") or "").strip()
        text = str(get_val("Text") or get_val("Note") or "").strip()
        gis_ref = str(get_val("GIS_Ref") or "").strip()

        # 2. Native CAD entity types
        if any(k in ent_type for k in ("DIMENSION", "DIMLIN", "DIMLINEAR", "DIMALIGNED", "DIMANGULAR", "DIMRADIUS", "DIMRAD")) or cad_type == "DIMENSION":
            return CAD_ROLE_DIMENSION

        if any(k in ent_type for k in ("INSERT", "BLOCK")) or cad_type in ("INSERT", "BLOCK"):
            return CAD_ROLE_BLOCK

        if any(k in ent_type for k in ("TEXT", "MTEXT")) or cad_type in ("TEXT", "MTEXT"):
            return CAD_ROLE_TEXT

        if any(k in ent_type for k in ("LEADER", "MLEADER", "QLEADER")) or any(k in cad_type for k in ("LEADER", "MLEADER", "QLEADER")):
            geom = feature.geometry() if hasattr(feature, "geometry") else None
            if geom and not geom.isEmpty() and geom.isMultipart():
                try:
                    lines = geom.asMultiPolyline()
                    arrow_count = sum(1 for p in lines if cls._is_arrow_part(p))
                    if arrow_count > 1:
                        return CAD_ROLE_SHARED_LEADER
                except Exception:
                    pass
            return CAD_ROLE_LEADER

        # 3. GIS directional arrow vs CAD Leader
        has_arrow = (arrow and arrow.lower() not in ("none", "", "null")) or cls._has_arrow_geometry(feature)
        gis_flow_indicators = {"flow", "debit", "sens", "direction", "vitesse", "azimuth", "angle", "bearing", "heading"}
        has_flow_attr = any(cand in fnames for cand in gis_flow_indicators)

        if has_arrow:
            if has_flow_attr and not text and not gis_ref:
                return CAD_ROLE_GIS_ARROW
            return CAD_ROLE_LEADER

        # 4. QGIS layer labeling and callout configurations
        if layer is not None:
            if layer.__class__.__name__ == "QgsAnnotationLayer":
                return CAD_ROLE_LEADER
            if hasattr(layer, "labeling") and layer.labeling():
                sub_provs = layer.labeling().subProviders() if hasattr(layer.labeling(), "subProviders") else []
                for sp in sub_provs:
                    if hasattr(sp, "callout") and sp.callout() and sp.callout().enabled():
                        if has_arrow or text:
                            return CAD_ROLE_LEADER

        # 5. Geometric morphology fallback
        geom = feature.geometry() if hasattr(feature, "geometry") else None
        if geom and not geom.isEmpty():
            gt = geom.type()
            if gt == Qgis.GeometryType.Line:
                if has_arrow:
                    if has_flow_attr and not text and not gis_ref:
                        return CAD_ROLE_GIS_ARROW
                    return CAD_ROLE_LEADER
                return CAD_ROLE_LINE
            elif gt == Qgis.GeometryType.Polygon:
                return CAD_ROLE_POLYGON
            elif gt == Qgis.GeometryType.Point:
                return CAD_ROLE_POINT

        return CAD_ROLE_LINE

    @classmethod
    def is_leader_or_annotated_arrow(cls, feature) -> bool:
        """
        Intelligently distinguish an Arrow with Note (LEADER/MLEADER)
        from a pure geometric line or GIS directional arrow using
        structured native evidence.
        """
        return cls.classify_entity_semantic(feature) in (CAD_ROLE_LEADER, CAD_ROLE_SHARED_LEADER)

    @classmethod
    def is_simple_line(cls, feature) -> bool:
        """Return True if the feature is a purely geometric line without annotation notes or arrows."""
        return cls.classify_entity_semantic(feature) == CAD_ROLE_LINE

    @classmethod
    def sync_cad_leaders_to_gis(
        cls, cad_layer: QgsVectorLayer, preview_only: bool = False
    ) -> SyncSummary:
        """
        Synchronize modified CAD leader notes or attributes back to their
        associated source GIS features using durable layer UUID and primary key matching.
        Supports transaction rollback, conflict detection, and preview mode.
        """
        summary = SyncSummary()
        if not cad_layer or not cad_layer.isValid():
            summary.errors.append("Calque CAO invalide ou non défini.")
            return summary

        project = QgsProject.instance()

        fnames = [f.name().lower() for f in cad_layer.fields()]
        has_s_lid = "source_layer_id" in fnames
        has_s_pkname = "source_pk_name" in fnames
        has_s_pkval = "source_pk_val" in fnames

        # Group operations by target layer to handle atomic transactions per layer
        target_layers_touched = {}

        for feat in cad_layer.getFeatures():
            if not cls.is_leader_or_annotated_arrow(feat):
                continue

            cad_id = str(feat["cad_id"]) if "cad_id" in fnames and feat["cad_id"] else str(feat.id())
            note_val = feat["Note"] if "note" in fnames else (feat["Text"] if "text" in fnames else None)
            if note_val is None:
                continue
            note_str = str(note_val).strip()

            source_layer_id = str(feat["source_layer_id"] or "").strip() if has_s_lid else ""
            source_layer_name = str(feat["source_layer_name"] or "").strip() if "source_layer_name" in fnames else ""
            source_pk_name = str(feat["source_pk_name"] or "").strip() if has_s_pkname else ""
            source_pk_val = str(feat["source_pk_val"] or "").strip() if has_s_pkval else ""
            gis_ref = str(feat["GIS_Ref"] or "").strip() if "gis_ref" in fnames else ""

            # Resolve target layer
            target_layer = None
            if source_layer_id:
                target_layer = project.mapLayer(source_layer_id)

            if not target_layer or not isinstance(target_layer, QgsVectorLayer):
                # Fallback to source_layer_name
                if source_layer_name:
                    for lyr in project.mapLayers().values():
                        if lyr.name() == source_layer_name and isinstance(lyr, QgsVectorLayer):
                            target_layer = lyr
                            break

            if not target_layer or not isinstance(target_layer, QgsVectorLayer):
                # Fallback to parsing legacy GIS_Ref (Format "LayerName:FID" or "LayerID:PK=Val")
                if gis_ref and ":" in gis_ref:
                    p_layer, p_target = gis_ref.split(":", 1)
                    p_layer = p_layer.strip()
                    target_layer = project.mapLayer(p_layer)
                    if not target_layer:
                        for lyr in project.mapLayers().values():
                            if lyr.name() == p_layer and isinstance(lyr, QgsVectorLayer):
                                target_layer = lyr
                                break
                    if not source_pk_name and "=" in p_target:
                        source_pk_name, source_pk_val = p_target.split("=", 1)
                    elif not source_pk_val:
                        source_pk_val = p_target

            if not target_layer or not isinstance(target_layer, QgsVectorLayer):
                summary.conflicts.append(f"Couche source introuvable pour repère CAD {cad_id} (Ref: {gis_ref})")
                continue

            # Resolve target feature in target_layer
            target_feat = None
            if source_pk_name and source_pk_val:
                # Query by attribute
                escaped_val = source_pk_val.replace("'", "''")
                req = QgsFeatureRequest().setFilterExpression(f'"{source_pk_name}" = \'{escaped_val}\'')
                for f in target_layer.getFeatures(req):
                    target_feat = f
                    break
                if not target_feat:
                    try:
                        num_val = int(source_pk_val)
                        req_num = QgsFeatureRequest().setFilterExpression(f'"{source_pk_name}" = {num_val}')
                        for f in target_layer.getFeatures(req_num):
                            target_feat = f
                            break
                    except ValueError:
                        pass

            if not target_feat and source_pk_val:
                # Try as integer FID
                try:
                    int_fid = int(source_pk_val)
                    f = target_layer.getFeature(int_fid)
                    if f and f.isValid():
                        target_feat = f
                except ValueError:
                    pass

            if not target_feat:
                summary.conflicts.append(f"Entité SIG introuvable pour {target_layer.name()} PK {source_pk_name}={source_pk_val}")
                continue

            # Identify target field in target layer to update
            tf_names = {f.name().lower(): f.name() for f in target_layer.fields()}
            candidate_col = None
            for c in ["note", "remarque", "description", "label", "nom", "name", "obs"]:
                if c in tf_names:
                    candidate_col = tf_names[c]
                    break

            if not candidate_col:
                summary.conflicts.append(f"Aucun champ de note/libellé compatible dans la couche SIG {target_layer.name()}")
                continue

            col_idx = target_layer.fields().indexFromName(candidate_col)
            if col_idx < 0:
                continue

            old_val = str(target_feat[candidate_col] or "").strip()
            if old_val == note_str:
                summary.skipped += 1
                continue

            # Change detected
            summary.details.append({
                "cad_id": cad_id,
                "layer_id": target_layer.id(),
                "layer_name": target_layer.name(),
                "feature_id": target_feat.id(),
                "pk_name": source_pk_name,
                "pk_val": source_pk_val,
                "field": candidate_col,
                "old_val": old_val,
                "new_val": note_str,
            })

            if not preview_only:
                if target_layer.id() not in target_layers_touched:
                    target_layers_touched[target_layer.id()] = target_layer
                    if not target_layer.isEditable():
                        target_layer.startEditing()
                    target_layer.beginEditCommand("CAD Sync Leader Note")

                target_layer.changeAttributeValue(target_feat.id(), col_idx, note_str)

            summary.updated += 1

        if not preview_only and target_layers_touched:
            for lyr in target_layers_touched.values():
                try:
                    lyr.endEditCommand()
                    lyr.commitChanges()
                    lyr.startEditing()
                    lyr.triggerRepaint()
                except Exception as ex:
                    try:
                        lyr.destroyEditCommand()
                        lyr.rollBack()
                    except Exception:
                        pass
                    summary.errors.append(f"Erreur de transaction sur {lyr.name()}: {ex}")

        return summary

    @classmethod
    def generate_feature_leaders(
        cls,
        layer: QgsVectorLayer,
        label_field: Optional[str] = None,
        leader_layer_name: Optional[str] = None,
    ) -> Optional[QgsVectorLayer]:
        """
        Generate an accompanying CAD annotation layer containing intelligent Leaders (Arrows with Notes)
        pointing directly to each GIS feature's centroid and displaying its GIS attribute information.
        Stamps durable provenance (cad_id UUID, source_layer_id UUID, source_pk_name, source_pk_val).
        """
        if not layer or not layer.isValid():
            return None

        from qgis.core import QgsPointXY, QgsFeature
        from ..core.cadengine import CadEngine

        engine = CadEngine()
        crs_auth = layer.crs().authid()
        name = leader_layer_name or f"Repères_{layer.name()}"
        uri = (
            f"MultiLineString?crs={crs_auth}"
            f"&field=cad_id:string&field=entity_semantic:string&field=Layer:string&field=Color:string"
            f"&field=Linetype:string&field=Lineweight:double&field=Elevation:double"
            f"&field=Cad_Type:string&field=Entity_Type:string&field=Text:string"
            f"&field=Note:string&field=Arrowhead:string&field=GIS_Ref:string"
            f"&field=source_layer_id:string&field=source_layer_name:string"
            f"&field=source_pk_name:string&field=source_pk_val:string"
            f"&field=Length_m:double&field=Text_X:double&field=Text_Y:double"
        )
        ldr_layer = QgsVectorLayer(uri, name, "memory")
        if not ldr_layer.isValid():
            return None

        ldr_layer.startEditing()

        # Find best label field if not specified
        fnames = {f.name().lower(): f.name() for f in layer.fields()}
        if not label_field:
            for candidate in ["nom", "name", "label", "id", "identifiant", "section", "numero", "surface", "ref"]:
                if candidate in fnames:
                    label_field = fnames[candidate]
                    break
            if not label_field:
                for k, orig_name in fnames.items():
                    if any(cand in k for cand in ["id", "nom", "name", "num", "code", "parcell", "ref", "label"]):
                        label_field = orig_name
                        break

        # Detect primary key attribute for durable linkage
        pk_name = "id"
        pk_indexes = layer.primaryKeyAttributes() if hasattr(layer, "primaryKeyAttributes") else []
        if pk_indexes and pk_indexes[0] < layer.fields().count():
            pk_name = layer.fields().at(pk_indexes[0]).name()
        else:
            for cand in ["id", "fid", "code", "identifiant", "gid", "numero"]:
                if cand in fnames:
                    pk_name = fnames[cand]
                    break

        new_features = []
        for feat in layer.getFeatures():
            geom = feat.geometry()
            if not geom or geom.isEmpty():
                continue
            centroid = geom.centroid().asPoint()
            extent = geom.boundingBox()
            offset_dist = max(10.0, max(extent.width(), extent.height()) * 0.4)
            p_arrow = QgsPointXY(centroid.x(), centroid.y())
            p_elbow = QgsPointXY(centroid.x() + offset_dist, centroid.y() + offset_dist * 0.7)

            val = feat[label_field] if label_field and label_field in [f.name() for f in layer.fields()] else f"ID {feat.id()}"
            note_str = str(val).strip() if (val is not None and str(val).strip()) else f"{layer.name()} #{feat.id()}"

            leader_geom, attrs = engine.create_leader(p_arrow, p_elbow, text=note_str)

            pk_val = str(feat[pk_name]) if pk_name in [f.name() for f in layer.fields()] else str(feat.id())
            attrs["cad_id"] = str(uuid.uuid4())
            attrs["entity_semantic"] = CAD_ROLE_LEADER
            attrs["source_layer_id"] = layer.id()
            attrs["source_layer_name"] = layer.name()
            attrs["source_pk_name"] = pk_name
            attrs["source_pk_val"] = pk_val
            attrs["GIS_Ref"] = f"{layer.id()}:{pk_name}={pk_val}"

            nf = QgsFeature(ldr_layer.fields())
            nf.setGeometry(leader_geom)
            for k, v in attrs.items():
                if k in [f.name() for f in ldr_layer.fields()]:
                    nf[k] = v
            new_features.append(nf)

        ldr_layer.dataProvider().addFeatures(new_features)
        ldr_layer.commitChanges()
        cls.apply_cad_symbology(ldr_layer, "LineString")

        QgsProject.instance().addMapLayer(ldr_layer)
        return ldr_layer

    @classmethod
    def export_cad_to_gpkg(cls, layers: List[QgsVectorLayer], gpkg_path: str) -> bool:
        """
        Export a list of CAD vector layers to a structured, persistent GeoPackage database.
        Seamlessly preserves all CAD attributes (Entity_Type, Text, Arrowhead, Layer, etc.)
        enabling bidirectional roundtrip and distinct GIS querying of arrows with notes vs simple lines.
        Table names are sanitised (accents, spaces, '&', parentheses) and de-duplicated so
        that two layers with the same name never overwrite each other.
        """
        cls.last_error = ""
        if not layers or not gpkg_path:
            cls._set_error("Aucun calque à exporter vers GeoPackage.", Qgis.Warning)
            return False

        success_count = 0
        used = set()
        for lyr in layers:
            if not isinstance(lyr, QgsVectorLayer) or not lyr.isValid():
                continue
            tbl = cls._gpkg_table_name(lyr.name())
            base, n = tbl, 2
            while tbl in used:
                tbl = f"{base}_{n}"
                n += 1
            used.add(tbl)
            if cls._write_layer_to_gpkg(lyr, gpkg_path, tbl) is not None:
                success_count += 1

        return success_count > 0

    # -------------------------------------------------------------
    # DXF Export Workflows
    # -------------------------------------------------------------
    @staticmethod
    def _dxf_codec(preferred: str = "CP1252") -> str:
        """Pick a DXF codepage supported by QgsDxfExport (CP1252 keeps French accents / Ø / ° readable in AutoCAD R2000+)."""
        try:
            available = [str(e) for e in QgsDxfExport.encodings()]
        except Exception:
            return preferred
        for cand in (preferred, preferred.upper(), "CP1252", "windows-1252", "ISO-8859-1"):
            for a in available:
                if a.lower() == cand.lower():
                    return a
        return available[0] if available else preferred

    _DXF_CODEPAGES = {
        "ANSI_1250": "cp1250", "ANSI_1251": "cp1251", "ANSI_1252": "cp1252", "ANSI_1253": "cp1253",
        "ANSI_1254": "cp1254", "ANSI_1255": "cp1255", "ANSI_1256": "cp1256", "ANSI_1257": "cp1257",
        "ANSI_1258": "cp1258", "ISO8859-1": "latin-1", "ISO8859-15": "iso8859-15",
    }

    @classmethod
    def _fix_dxf_export_encoding(cls, path: str):
        """
        QGIS 4 (Qt6, no QTextCodec) writes DXF strings as UTF-8 while declaring an ANSI
        $DWGCODEPAGE in an AC1018 file, so AutoCAD/GDAL show 'RÃ©seau' instead of 'Réseau'.
        Re-encode such files into the declared codepage, escaping characters outside it
        as DXF unicode sequences (\\U+XXXX). Files already in the codepage are left untouched.
        """
        import codecs
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
            if raw.isascii():
                return
            codec = cls._DXF_CODEPAGES.get((_dxf_header_value(path, "$DWGCODEPAGE") or "").upper())
            if not codec:
                return
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                return  # already written in the ANSI codepage (QGIS 3)

            def _dxf_escape(err):
                return "".join("\\U+%04X" % ord(c) for c in err.object[err.start:err.end]), err.end

            try:
                codecs.lookup_error("qgis_cad_dxf_unicode")
            except LookupError:
                codecs.register_error("qgis_cad_dxf_unicode", _dxf_escape)
            data = text.encode(codec, errors="qgis_cad_dxf_unicode")
            tmp = path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except Exception as e:
            QgsMessageLog.logMessage(f"Correction d'encodage DXF ignorée : {e}", cls.LOG_TAG, Qgis.Warning)

    @classmethod
    def _export_to_dxf_impl(
        cls,
        layers: List[QgsVectorLayer],
        output_path: str,
        crs: Optional[QgsCoordinateReferenceSystem] = None,
        symbology_scale: float = 1000.0,
        encoding: str = "CP1252",
    ) -> bool:
        cls.last_error = ""
        try:
            return cls._export_to_dxf_core(layers, output_path, crs, symbology_scale, encoding)
        except Exception as e:
            import traceback
            QgsMessageLog.logMessage(traceback.format_exc(), cls.LOG_TAG, Qgis.Critical)
            cls._set_error(f"Échec de l'export DXF : {e}")
            return False

    @classmethod
    def _export_to_dxf_core(cls, layers, output_path, crs, symbology_scale, encoding) -> bool:
        from qgis.core import QgsMapSettings, QgsCoordinateTransform, QgsRectangle
        from qgis.PyQt.QtCore import QFile

        if not output_path:
            cls._set_error("Chemin de sortie DXF non défini.")
            return False
        if not output_path.lower().endswith(".dxf"):
            output_path += ".dxf"

        vec_layers = [
            l for l in (layers or [])
            if isinstance(l, QgsVectorLayer) and l.isValid() and l.isSpatial()
        ]
        if not vec_layers:
            cls._set_error("Aucun calque vectoriel valide à exporter en DXF.", Qgis.Warning)
            return False

        export_crs = crs if (crs and crs.isValid()) else QgsProject.instance().crs()
        if not export_crs.isValid():
            export_crs = vec_layers[0].crs()

        # Full extent of all layers in the export CRS
        extent = QgsRectangle()
        ctx = QgsProject.instance().transformContext()
        for l in vec_layers:
            l.updateExtents()
            ext = l.extent()
            if ext.isNull() or ext.isEmpty() and l.featureCount() == 0:
                continue
            try:
                if l.crs().isValid() and l.crs() != export_crs:
                    ext = QgsCoordinateTransform(l.crs(), export_crs, ctx).transformBoundingBox(ext)
            except Exception:
                continue
            if extent.isNull():
                extent = QgsRectangle(ext)
            else:
                extent.combineExtentWith(ext)
        if extent.isNull():
            cls._set_error("Les calques à exporter ne contiennent aucune entité.", Qgis.Warning)
            return False
        if extent.width() == 0 or extent.height() == 0:
            extent.grow(1.0)

        out_dir = os.path.dirname(os.path.abspath(output_path))
        os.makedirs(out_dir, exist_ok=True)

        # Preferred path: ezdxf round-trip writer (export_gis_to_cad: real BLOCK definitions +
        # INSERTs for imported drawings, true curves / styles / XDATA / labels / georeferencing
        # for GIS layers, R2018 UTF-8). True coordinates are kept (no local origin) and no
        # field is added to the user's layers. Falls back to QgsDxfExport on failure.
        from .dxf_block_export import ezdxf_available
        if ezdxf_available():
            try:
                ok = cls._export_gis_to_cad_impl(
                    vec_layers, output_path, export_crs, "dxf",
                    {"offset": False, "write_uid": False, "xdata_cad_layers": False,
                     "symbology_scale": symbology_scale},
                )
                if ok:
                    return True
                QgsMessageLog.logMessage(
                    f"Export DXF ezdxf impossible ({cls.last_error}), repli sur QgsDxfExport.", cls.LOG_TAG, Qgis.Warning
                )
                cls.last_error = ""
            except Exception as e:
                QgsMessageLog.logMessage(
                    f"Export DXF compact (ezdxf) impossible, repli sur QgsDxfExport : {e}", cls.LOG_TAG, Qgis.Warning
                )
                for p in (output_path + ".part",):
                    if os.path.exists(p):
                        try:
                            os.remove(p)
                        except OSError:
                            pass

        ms = QgsMapSettings()
        ms.setLayers(vec_layers)
        ms.setDestinationCrs(export_crs)
        ms.setExtent(extent)
        ms.setTransformContext(ctx)

        dxf = QgsDxfExport()
        dxf.setMapSettings(ms)
        if hasattr(dxf, "setDestinationCrs"):
            dxf.setDestinationCrs(export_crs)
        elif hasattr(dxf, "setCrs"):
            dxf.setCrs(export_crs)
        dxf.setExtent(extent)
        dxf.setSymbologyScale(symbology_scale)
        if hasattr(Qgis, "FeatureSymbologyExport"):
            dxf.setSymbologyExport(Qgis.FeatureSymbologyExport.PerSymbolLayer)
        else:
            dxf.setSymbologyExport(QgsDxfExport.SymbolLayerSymbology)
        if hasattr(dxf, "setLayerTitleAsName"):
            dxf.setLayerTitleAsName(False)

        # Use the CAD "Layer" attribute as DXF layer name so CAD layers round-trip
        dxf_layers = [QgsDxfExport.DxfLayer(l, l.fields().indexFromName("Layer")) for l in vec_layers]
        dxf.addLayers(dxf_layers)

        qfile = QFile(output_path)
        try:
            res = dxf.writeToFile(qfile, cls._dxf_codec(encoding))
        finally:
            if qfile.isOpen():
                qfile.close()

        success = QgsDxfExport.ExportResult.Success if hasattr(QgsDxfExport, "ExportResult") else 0
        if res == success and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
            cls._fix_dxf_export_encoding(output_path)
            QgsMessageLog.logMessage(f"DXF exporté avec succès : {output_path}", cls.LOG_TAG, Qgis.Info)
            return True
        cls._set_error(f"Échec de l'export DXF (code {res}) : {output_path}")
        return False

    def export_to_dxf(
        self,
        arg1: Union[str, List[QgsVectorLayer]],
        arg2: Union[str, List[QgsVectorLayer], None] = None,
        crs: Optional[QgsCoordinateReferenceSystem] = None,
        symbology_scale: float = 1000.0,
    ) -> bool:
        """
        Flexible DXF export supporting both:
        - export_to_dxf(output_path, layers)
        - export_to_dxf(layers, output_path)
        Returns False (never raises) on failure; see ``last_error``.
        """
        if isinstance(arg1, str):
            output_path = arg1
            layers = arg2
        else:
            layers = arg1
            output_path = arg2

        if layers is None:
            layers = [l for l in (self.project or QgsProject.instance()).mapLayers().values() if isinstance(l, QgsVectorLayer)]

        return self._export_to_dxf_impl(list(layers), output_path, crs, symbology_scale)

    # -------------------------------------------------------------
    # PDF Export Workflows
    # -------------------------------------------------------------
    @classmethod
    def _export_to_pdf_impl(
        cls,
        layout: QgsPrintLayout,
        output_path: str,
        dpi: int = 300,
    ) -> bool:
        if not layout:
            QgsMessageLog.logMessage("Invalid layout supplied for PDF export.", cls.LOG_TAG, Qgis.Critical)
            return False

        try:
            out_dir = os.path.dirname(os.path.abspath(output_path))
            os.makedirs(out_dir, exist_ok=True)
            exporter = QgsLayoutExporter(layout)
            settings = QgsLayoutExporter.PdfExportSettings()
            settings.dpi = dpi
            settings.rasterizeWholeImage = False  # Keep vector crispness for CAD prints
            res = exporter.exportToPdf(output_path, settings)
        except Exception as e:
            cls._set_error(f"Échec de l'export PDF : {e}")
            return False
        if res == (QgsLayoutExporter.ExportResult.Success if hasattr(QgsLayoutExporter, "ExportResult") else 0):
            QgsMessageLog.logMessage(f"CAD PDF successfully generated: {output_path}", cls.LOG_TAG, Qgis.Info)
            return True
        else:
            QgsMessageLog.logMessage(f"PDF export failed with code: {res}", cls.LOG_TAG, Qgis.Critical)
            return False

    def export_to_pdf(
        self,
        arg1: Union[str, QgsPrintLayout],
        arg2: Union[str, None] = None,
        dpi: int = 300,
    ) -> bool:
        """
        Flexible PDF export supporting both:
        - export_to_pdf(output_path, title_string)
        - export_to_pdf(layout, output_path, dpi=300)
        """
        if isinstance(arg1, str):
            output_path = arg1
            title = str(arg2) if arg2 else "Plan CAO - QGIS CAD Suite"
            from ..styles_layout.layout_templates import CadLayoutTemplateManager
            layout = CadLayoutTemplateManager.create_cad_a3_layout(
                layout_name="Export_CAD_A3",
                project_title=title,
            )
        elif isinstance(arg1, QgsPrintLayout):
            layout = arg1
            output_path = str(arg2)
        else:
            QgsMessageLog.logMessage("Invalid arguments for export_to_pdf.", self.LOG_TAG, Qgis.Critical)
            return False

        return self._export_to_pdf_impl(layout, output_path, dpi)


# Official class alias for backward and cross-module compatibility
CadImportExport = CadInteropManager

__all__ = ["CadInteropManager", "CadImportExport", "fix_cad_encoding"]
