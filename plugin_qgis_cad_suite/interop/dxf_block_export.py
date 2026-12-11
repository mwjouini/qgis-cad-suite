# -*- coding: utf-8 -*-
"""
ezdxf writers used by ``CadInteropManager.export_gis_to_cad`` / ``export_to_dxf``.

Two kinds of layers are written into one ezdxf document:

1. Layers created by the CAD import (``cad_suite/role`` custom property): the compact
   writer re-creates real BLOCK definitions (copied from the source drawing with ezdxf's
   Importer) and one INSERT (with its ATTRIBs) per feature of the "Blocs & Insertions"
   layer, skips the exploded copies of those blocks (``Block_Ref``), writes lines as
   LWPOLYLINE (3D only when Z varies), hatches as SOLID HATCH and texts as MTEXT.
   Blocks are kept when the export CRS differs from the source CRS: each INSERT is placed
   at the reprojected point with the local rotation / scale of the projection (the
   historical "blocks become POINTs" gap).
2. Any other GIS layer (``write_gis_layer``): true geometry (cad_geometry: arcs, holes, Z),
   QGIS symbology (cad_symbology: LAYER table, LTYPE, per-entity overrides), feature
   identity and typed attributes (cad_gis_bridge: XDATA + layer schema XRECORD) and the
   layer labels as TEXT / MTEXT on a companion ``<layer>_ETIQ`` DXF layer.

Every coordinate goes through ``_Mapper``: layer CRS -> export CRS, minus the local
offset (``true_xy = drawing_xy + offset``) that keeps big projected coordinates small.
Output is R2018 (UTF-8) so é è à Ø ° round-trip on QGIS 3 and 4 alike.
Writers raise on failure: callers fall back to QgsDxfExport.
"""

import math
import os
import re
import uuid
from typing import Dict, List, Optional, Tuple

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsRenderContext,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsWkbTypes,
)

# OGR LABEL anchor (p:) -> MTEXT attachment point
_OGR_TO_MTEXT_ATTACH = {7: 1, 8: 2, 9: 3, 4: 4, 5: 5, 6: 6, 1: 7, 2: 8, 3: 9, 10: 7, 11: 8, 12: 9}

_BAD_LAYER_CHARS = re.compile(r'[<>/\\":;?*|=`,]')

#: Roles set by the CAD import on the layers it creates.
CAD_IMPORT_ROLES = ("textes", "civils_annot", "habillage", "blocs", "reseaux", "hachures")

#: Frozen / off DXF layer holding the exploded block copies and civil annotation texts
#: (identity only: the CAD import skips it, restore_gis_layers reads it).
HIDDEN_LAYER = "QGIS_CAD_SUITE_SIG"
# Visible DXF layer of the civil (Mensura / Covadis) callouts: the import routes it back
# into "Annotations Assainissement" instead of the plain texts.
CIVIL_LAYER = "QCS_ANNOT_ASSAINISSEMENT"

#: Field holding the stable CAD <-> GIS feature identity.
UID_FIELD = "cad_uid"

#: AutoCAD text height = cap height; QGIS font size = em size (cap height ~0.7 em).
_TEXT_EM_FACTOR = 1.4

# QgsUnitTypes.encodeUnit(distance unit) -> DXF $INSUNITS
_INSUNITS = {"meters": 6, "km": 7, "cm": 5, "mm": 4, "feet": 2, "yd": 10, "mi": 3, "degrees": 0}


def ezdxf_available() -> bool:
    try:
        import ezdxf  # noqa: F401
        return True
    except ImportError:
        return False


def is_cad_import_layer(layer: QgsVectorLayer) -> bool:
    """True for the layers created by ``CadInteropManager.import_cad_drawing``."""
    try:
        return layer.customProperty("cad_suite/role", "") in CAD_IMPORT_ROLES
    except Exception:
        return False


def insunits_for_crs(crs: QgsCoordinateReferenceSystem) -> int:
    """DXF $INSUNITS code matching the map units of ``crs`` (0 = unitless, e.g. degrees)."""
    if crs is None or not crs.isValid():
        return 0
    try:
        return _INSUNITS.get(QgsUnitTypes.encodeUnit(crs.mapUnits()), 0)
    except Exception:
        return 0


def drawing_unit_metres(crs: QgsCoordinateReferenceSystem) -> float:
    """Approximate metres per drawing unit (used to scale paper sizes: dashes, text heights)."""
    if crs is None or not crs.isValid():
        return 1.0
    if crs.isGeographic():
        return 111320.0
    try:
        f = QgsUnitTypes.fromUnitToUnitFactor(crs.mapUnits(), QgsUnitTypes.decodeDistanceUnit("meters")[0])
        return float(f) if f and f > 0 else 1.0
    except Exception:
        return 1.0


def _layer_name(value: Optional[str], fallback: str) -> str:
    name = str(value).strip() if value not in (None, "") else ""
    if not name or name.upper() == "NULL":
        name = fallback
    name = _BAD_LAYER_CHARS.sub("_", name)
    return name[:255] or "0"


def _rgb_to_dxf(color) -> Dict[str, int]:
    """QColor -> {'color': 7} for white/black (paper-adaptive) else {'true_color': int}."""
    if color is None or not color.isValid() or color.alpha() == 0:
        return {}
    r, g, b = color.red(), color.green(), color.blue()
    if (r, g, b) in ((255, 255, 255), (0, 0, 0)):
        return {"color": 7}
    return {"true_color": (r << 16) | (g << 8) | b}


def _mtext_escape(text: str) -> str:
    text = str(text).replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    return text.replace("\r\n", "\n").replace("\n", "\\P")


def _arcs_to_bulges(pts, max_step_deg: float = 5.0, min_segments: int = 4):
    """
    Re-create arcs from linearised vertices: GDAL approximates DXF ARC / CIRCLE / bulged
    LWPOLYLINE segments with equal chords and a constant deflection (4° steps). Runs of
    >= ``min_segments`` such chords are replaced by one bulged segment (<= 180° each).
    Returns [(x, y, bulge)] for LWPOLYLINE 'xyb' format.
    """
    n = len(pts)
    if n < min_segments + 1:
        return [(p[0], p[1], 0.0) for p in pts]
    max_defl = math.radians(max_step_deg)

    def seg(i):
        return pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]

    def defl(i):
        # signed turning angle between segment i and i+1
        ax, ay = seg(i)
        bx, by = seg(i + 1)
        return math.atan2(ax * by - ay * bx, ax * bx + ay * by)

    lens = [math.hypot(*seg(i)) for i in range(n - 1)]
    out = []
    i = 0
    while i < n - 1:
        k = i + 1  # run covers segments i .. k-1
        d0 = defl(i) if (lens[i] > 0 and i + 1 < n - 1) else 0.0
        if 1e-6 < abs(d0) <= max_defl:
            tol_len = lens[i] * 1e-5 + 1e-7
            while (k < n - 1 and abs(lens[k] - lens[i]) <= tol_len
                   and abs(defl(k - 1) - d0) <= 1e-5
                   and (k - i + 1) * abs(d0) <= math.pi + 1e-9):
                k += 1
        nseg = k - i
        if nseg >= min_segments:
            theta = nseg * d0  # equal chords: central angle per chord = deflection
            out.append((pts[i][0], pts[i][1], math.tan(theta / 4.0)))
            i = k
        else:
            out.append((pts[i][0], pts[i][1], 0.0))
            i += 1
    out.append((pts[-1][0], pts[-1][1], 0.0))
    return out


def _same_crs(a: QgsCoordinateReferenceSystem, b: QgsCoordinateReferenceSystem) -> bool:
    if not a.isValid() or not b.isValid():
        return False
    if a == b:
        return True
    return bool(a.authid()) and a.authid() == b.authid()


class _Mapper:
    """
    Layer CRS -> export CRS -> drawing coordinates (minus the local ``offset``).
    ``frame(x, y)`` gives the local rotation / scale of the transformation so that
    block references and texts keep their orientation and size after reprojection.
    """

    def __init__(self, src_crs, dst_crs, ctx, offset=(0.0, 0.0)):
        self.ox, self.oy = float(offset[0] or 0.0), float(offset[1] or 0.0)
        self.ct = None
        if src_crs is not None and src_crs.isValid() and dst_crs is not None and dst_crs.isValid() \
                and not _same_crs(src_crs, dst_crs):
            self.ct = QgsCoordinateTransform(src_crs, dst_crs, ctx)
        self._step = 1e-5 if (src_crs is not None and src_crs.isValid() and src_crs.isGeographic()) else 1.0

    @property
    def identity(self) -> bool:
        return self.ct is None and self.ox == 0.0 and self.oy == 0.0

    def geom(self, geom: QgsGeometry) -> Optional[QgsGeometry]:
        g = QgsGeometry(geom)
        if self.ct is not None:
            try:
                if g.transform(self.ct) != 0:
                    return None
            except Exception:
                return None
        if self.ox or self.oy:
            g.translate(-self.ox, -self.oy)
        return g

    def point(self, x: float, y: float) -> Tuple[float, float]:
        if self.ct is not None:
            p = self.ct.transform(QgsPointXY(x, y))
            x, y = p.x(), p.y()
        return x - self.ox, y - self.oy

    def frame(self, x: float, y: float) -> Tuple[float, float, float, float]:
        """(X, Y, rotation_deg, scale) of the mapping at (x, y)."""
        px, py = self.point(x, y)
        if self.ct is None:
            return px, py, 0.0, 1.0
        d = self._step
        try:
            ax, ay = self.point(x + d, y)
            bx, by = self.point(x, y + d)
        except Exception:
            return px, py, 0.0, 1.0
        rot = math.degrees(math.atan2(ay - py, ax - px))
        s = (math.hypot(ax - px, ay - py) + math.hypot(bx - px, by - py)) / (2.0 * d)
        return px, py, rot, (s if s > 0 else 1.0)


class _SymbolColors:
    """Per-feature symbol colour lookup (renderer started once per layer)."""

    def __init__(self, layer: QgsVectorLayer):
        self.renderer = None
        self.ctx = QgsRenderContext()
        try:
            r = layer.renderer()
            if r is not None:
                self.renderer = r.clone()
                self.renderer.startRender(self.ctx, layer.fields())
        except Exception:
            self.renderer = None

    def color(self, feature):
        if self.renderer is None:
            return None
        try:
            sym = self.renderer.symbolForFeature(feature, self.ctx)
            return sym.color() if sym is not None else None
        except Exception:
            return None

    def close(self):
        if self.renderer is not None:
            try:
                self.renderer.stopRender(self.ctx)
            except Exception:
                pass


def _source_dxf_for(layer: QgsVectorLayer, manager_cls) -> Optional[str]:
    src = layer.customProperty("cad_suite/source_dxf", "")
    if src and os.path.exists(src):
        return src
    orig = layer.customProperty("cad_suite/source_path", "")
    if orig and os.path.exists(orig):
        if orig.lower().endswith(".dxf"):
            return orig
        if orig.lower().endswith(".dwg") and manager_cls is not None:
            return manager_cls.convert_dwg_to_dxf(orig)
    return None


def _float_prop(layer, key: str, default: float) -> float:
    try:
        v = layer.customProperty(key, default)
        return float(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def new_document(export_crs: QgsCoordinateReferenceSystem):
    """Empty R2018 document with units matching ``export_crs``."""
    import ezdxf
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = insunits_for_crs(export_crs)
    doc.header["$MEASUREMENT"] = 1
    return doc


def finalize_document(doc, output_path: str, extent: Optional[QgsRectangle] = None,
                      coord_decimals: Optional[int] = 4) -> None:
    """Set extents / initial view, save to ``output_path`` (atomic) and compact the reals."""
    if extent is not None and not extent.isNull():
        doc.header["$EXTMIN"] = (extent.xMinimum(), extent.yMinimum(), 0)
        doc.header["$EXTMAX"] = (extent.xMaximum(), extent.yMaximum(), 0)
        try:
            # ezdxf copies the modelspace layout extents into the header on save
            msp = doc.modelspace()
            msp.dxf.extmin = (extent.xMinimum(), extent.yMinimum(), 0)
            msp.dxf.extmax = (extent.xMaximum(), extent.yMaximum(), 0)
        except Exception:
            pass
        try:
            doc.set_modelspace_vport(height=max(extent.height(), extent.width() * 0.6, 1e-6) * 1.1,
                                     center=(extent.center().x(), extent.center().y()))
        except Exception:
            pass
    tmp = output_path + ".part"
    doc.saveas(tmp)
    if coord_decimals is not None:
        # ezdxf writes full float repr (17 digits): rounding the world coordinates cuts
        # ~25 % of the file without visible loss.
        _compact_floats(tmp, coord_decimals)
    os.replace(tmp, output_path)


def _prepare_block_mode(doc, layers, manager_cls, _log, stats) -> Dict[str, dict]:
    """Copy the BLOCK definitions referenced by each imported "Blocs & Insertions" layer."""
    import ezdxf
    from ezdxf.addons import Importer

    block_mode: Dict[str, dict] = {}
    for lyr in layers:
        if lyr.customProperty("cad_suite/role", "") != "blocs":
            continue
        imp = lyr.customProperty("cad_suite/import_id", "")
        if not imp or imp in block_mode:
            continue
        src_path = _source_dxf_for(lyr, manager_cls)
        if not src_path:
            _log("Blocs exportés en points : dessin source introuvable.")
            continue
        try:
            src_doc = ezdxf.readfile(src_path)
        except Exception as e:
            _log(f"Blocs exportés en points : lecture du DXF source impossible ({e}).")
            continue
        names = set()
        bn_idx = lyr.fields().indexFromName("Block_Name")
        if bn_idx < 0:
            continue
        for f in lyr.getFeatures(QgsFeatureRequest().setSubsetOfAttributes([bn_idx])):
            n = f[bn_idx]
            if n and str(n) in src_doc.blocks:
                names.add(str(n))
        # Close the set over nested INSERTs and DIMENSION geometry blocks (*D...): the
        # Importer does not follow DIMENSION geometry, and a DIMENSION without its block is
        # re-synthesised differently by readers.
        todo, needed = list(names), set()
        while todo:
            n = todo.pop()
            if n in needed or n not in src_doc.blocks:
                continue
            needed.add(n)
            for x in src_doc.blocks.get(n):
                t = x.dxftype()
                if t == "INSERT":
                    todo.append(x.dxf.name)
                elif t == "DIMENSION" and x.dxf.hasattr("geometry"):
                    todo.append(x.dxf.geometry)
        names = needed
        try:
            importer = Importer(src_doc, doc)
            importer.import_blocks(sorted(names), rename=False)
            importer.finalize()
            # The Importer drops DIMENSION.geometry: re-link each copied DIMENSION to its
            # (copied) geometry block, matching source/target entities by order.
            for n in names:
                if n not in doc.blocks:
                    continue
                s_dims = [x for x in src_doc.blocks.get(n) if x.dxftype() == "DIMENSION"]
                t_dims = [x for x in doc.blocks.get(n) if x.dxftype() == "DIMENSION"]
                for sd, td in zip(s_dims, t_dims):
                    g = sd.dxf.get("geometry")
                    if g and g in doc.blocks and not td.dxf.get("geometry"):
                        td.dxf.geometry = g
            _copy_missing_text_styles(src_doc, doc, (x for n in names if n in doc.blocks for x in doc.blocks.get(n)))
        except Exception as e:
            _log(f"Blocs exportés en points : copie des définitions impossible ({e}).")
            continue
        block_mode[imp] = {
            "src": src_doc,
            "names": {n for n in names if n in doc.blocks},
            # source drawing units -> layer units (set by the import when the drawing was scaled)
            "unit_scale": _float_prop(lyr, "cad_suite/unit_scale", 1.0) or 1.0,
        }
        stats["blocks"] += len(block_mode[imp]["names"])
    stats["block_mode"] = bool(block_mode)
    return block_mode


def write_cad_layers(doc, layers: List[QgsVectorLayer], export_crs: QgsCoordinateReferenceSystem,
                     offset=(0.0, 0.0), manager_cls=None, log=None, stats: Optional[dict] = None,
                     entity_hook=None, hidden_layer: Optional[str] = None,
                     hidden_exploded: bool = True) -> dict:
    """
    Write the layers created by the CAD import into ``doc`` (compact block mode).
    ``entity_hook(entity, layer, feature)`` is called for every entity written
    (used to attach the CAD<->GIS XDATA when requested).
    ``hidden_layer``: when set, the features that block mode would drop (exploded copies
    of block references, tagged ``Block_Ref``) and the civil annotation texts (re-created
    by the import from the Mensura records) are still written, on this frozen / off DXF
    layer, so that every GIS feature carries its uid while the visible drawing stays
    compact and a re-import does not count them twice. ``hidden_exploded=False`` keeps only
    the civil annotation texts there (exploded copies dropped as in plain block mode).
    """
    def _log(msg):
        if log:
            log(msg)

    if stats is None:
        stats = {}
    for k in ("inserts", "blocks", "skipped_exploded", "entities", "points_for_blocks"):
        stats.setdefault(k, 0)
    stats.setdefault("block_mode", False)
    msp = doc.modelspace()
    ctx = QgsProject.instance().transformContext()
    block_mode = _prepare_block_mode(doc, layers, manager_cls, _log, stats)
    created_layers = {}

    def _vertices(pts):
        # Arcs are rebuilt from GDAL's linearisation for a compact drawing, except when the
        # entities carry a uid: their vertices must match the GIS feature exactly (sync).
        if entity_hook is not None:
            return [(p[0], p[1], 0.0) for p in pts]
        return _arcs_to_bulges(pts)
    stats.setdefault("hidden", 0)
    if hidden_layer and hidden_layer not in doc.layers:
        hl = doc.layers.add(hidden_layer, color=8)
        try:
            hl.freeze()
            hl.off()
            hl.dxf.plot = 0
        except Exception:
            pass

    def ensure_layer(name: str, color_attrs: dict):
        if name in created_layers:
            return
        created_layers[name] = True
        if name in doc.layers:
            return
        attrs = {}
        if "true_color" in color_attrs:
            attrs["true_color"] = color_attrs["true_color"]
        else:
            attrs["color"] = color_attrs.get("color", 7)
        doc.layers.add(name, **attrs)

    def add_lines(parts, dxfattribs, out):
        for pts in parts:
            if len(pts) < 2:
                continue
            zs = {round(p[2], 6) for p in pts if len(p) > 2}
            if len(zs) > 1:
                out.append(msp.add_polyline3d([(p[0], p[1], p[2]) for p in pts], dxfattribs=dxfattribs))
            else:
                closed = len(pts) > 2 and pts[0][:2] == pts[-1][:2]
                pl = _vertices(pts)
                if closed:
                    pl = pl[:-1]
                attrs = dict(dxfattribs)
                if zs:
                    attrs["elevation"] = next(iter(zs))
                out.append(msp.add_lwpolyline(pl, format="xyb", close=closed, dxfattribs=attrs))
            stats["entities"] += 1

    # Source INSERTs of each import (blocks layer features by DXF handle): an exploded
    # feature (Block_Ref) carrying a uid is written as its own INSERT of that block.
    src_inserts = {}
    if entity_hook is not None:
        for blyr in layers:
            if blyr.customProperty("cad_suite/role", "") != "blocs":
                continue
            bimp = blyr.customProperty("cad_suite/import_id", "")
            if bimp not in block_mode or "Handle" not in blyr.fields().names():
                continue
            bmap = _Mapper(blyr.crs(), export_crs, ctx, offset)
            for bf in blyr.getFeatures():
                if bf["Handle"]:
                    src_inserts[(bimp, str(bf["Handle"]).upper())] = (bf, bmap)

    def write_insert(bm, bfeat, bmapper, dxf_layer):
        """INSERT of ``bfeat`` (blocks layer feature), or None when its block is unknown."""
        bnames = bfeat.fields().names()
        name = str(bfeat["Block_Name"] or "") if "Block_Name" in bnames else ""
        if bm is None or name not in bm["names"]:
            return None
        g = bfeat.geometry()
        sp = g.asMultiPoint()[0] if g.isMultipart() else g.asPoint()
        px, py, rot_d, sc = bmapper.frame(sp.x(), sp.y())
        us = bm["unit_scale"]
        sx = float(bfeat["Scale_X"] or 1.0) if "Scale_X" in bnames else 1.0
        sy = float(bfeat["Scale_Y"] or 1.0) if "Scale_Y" in bnames else 1.0
        sz = float(bfeat["Scale_Z"] or 1.0) if "Scale_Z" in bnames else 1.0
        rot = float(bfeat["Angle"] or 0.0) if "Angle" in bnames else 0.0
        k = sc * us
        ins = msp.add_blockref(name, (px, py), dxfattribs={
            "layer": dxf_layer, "xscale": (sx or 1.0) * k, "yscale": (sy or 1.0) * k,
            "zscale": (sz or 1.0) * k, "rotation": rot + rot_d,
        })
        _copy_attribs(bm["src"], doc, bfeat, ins, rot_d, k)
        return ins

    for lyr in layers:
        role = lyr.customProperty("cad_suite/role", "")
        imp = lyr.customProperty("cad_suite/import_id", "")
        bm = block_mode.get(imp)
        fields = lyr.fields()
        f_layer = fields.indexFromName("Layer")
        f_bref = fields.indexFromName("Block_Ref")
        f_text = fields.indexFromName("Text")
        f_h = fields.indexFromName("Height")
        f_ang = fields.indexFromName("Angle")
        f_anchor = fields.indexFromName("Anchor")
        f_color = fields.indexFromName("Color")
        mapper = _Mapper(lyr.crs(), export_crs, ctx, offset)
        colors = _SymbolColors(lyr)
        gtype = int(lyr.geometryType())
        is_text_layer = gtype == 0 and f_text >= 0 and role in ("textes", "civils_annot", "")
        is_hatch = role == "hachures"
        try:
            for feat in lyr.getFeatures():
                to_hidden = False
                if bm is not None and f_bref >= 0 and feat[f_bref] not in (None, "") and str(feat[f_bref]).upper() != "NULL":
                    src_ins = src_inserts.get((imp, str(feat[f_bref]).upper()))
                    if src_ins is not None and not hidden_exploded:
                        ins = write_insert(bm, src_ins[0], src_ins[1], hidden_layer or src_ins[0]["Layer"] or "0")
                        if ins is not None:
                            stats["feature_inserts"] = stats.get("feature_inserts", 0) + 1
                            stats["entities"] += 1
                            entity_hook(ins, lyr, feat)
                            continue
                    if not (hidden_layer and hidden_exploded):
                        stats["skipped_exploded"] += 1
                        continue
                    to_hidden = True
                src_geom = feat.geometry()
                if src_geom is None or src_geom.isNull() or src_geom.isEmpty():
                    continue
                if to_hidden:
                    stats["hidden"] += 1
                    dxf_layer = hidden_layer
                elif role == "civils_annot":
                    dxf_layer = CIVIL_LAYER
                else:
                    dxf_layer = _layer_name(feat[f_layer] if f_layer >= 0 else None, lyr.name())
                col = _rgb_to_dxf(colors.color(feat))
                if f_color >= 0 and feat[f_color] not in (None, "") and str(feat[f_color]).startswith("#"):
                    from qgis.PyQt.QtGui import QColor
                    col = _rgb_to_dxf(QColor(str(feat[f_color]))) or col
                ensure_layer(dxf_layer, col)
                attrs = {"layer": dxf_layer}
                written = []

                # --- block insertions (kept as INSERTs even when reprojected)
                if role == "blocs" or gtype == 0:
                    src_pts = src_geom.asMultiPoint() if src_geom.isMultipart() else [src_geom.asPoint()]
                if role == "blocs":
                    sp = src_pts[0]
                    px, py, rot_d, sc = mapper.frame(sp.x(), sp.y())
                    ins = write_insert(bm, feat, mapper, dxf_layer)
                    if ins is not None:
                        stats["inserts"] += 1
                        stats["entities"] += 1
                        written.append(ins)
                    else:
                        written.append(msp.add_point((px, py), dxfattribs=attrs))
                        stats["entities"] += 1
                        stats["points_for_blocks"] += 1
                    if entity_hook:
                        for e in written:
                            entity_hook(e, lyr, feat)
                    continue

                # --- texts
                if is_text_layer:
                    txt = feat[f_text]
                    if txt in (None, "") or str(txt) == "NULL":
                        continue
                    sp = src_pts[0]
                    px, py, rot_d, sc = mapper.frame(sp.x(), sp.y())
                    h = float(feat[f_h]) if f_h >= 0 and feat[f_h] not in (None, "") else 0.7
                    rot = float(feat[f_ang]) if f_ang >= 0 and feat[f_ang] not in (None, "") else 0.0
                    anchor = int(feat[f_anchor]) if f_anchor >= 0 and feat[f_anchor] not in (None, "") else 7
                    e = msp.add_mtext(_mtext_escape(txt), dxfattribs={
                        "layer": dxf_layer, "char_height": (h if h > 0 else 0.7) * sc,
                        "rotation": rot + rot_d, "insert": (px, py),
                        "attachment_point": _OGR_TO_MTEXT_ATTACH.get(anchor, 1),
                    })
                    stats["entities"] += 1
                    if entity_hook:
                        entity_hook(e, lyr, feat)
                    continue

                if gtype == 0:
                    for p in src_pts:
                        px, py = mapper.point(p.x(), p.y())
                        written.append(msp.add_point((px, py), dxfattribs=attrs))
                        stats["entities"] += 1
                    if entity_hook:
                        for e in written:
                            entity_hook(e, lyr, feat)
                    continue

                geom = mapper.geom(src_geom)
                if geom is None:
                    continue
                parts = geom_vertex_parts(geom, gtype == 2)
                if is_hatch and gtype == 2:
                    hatch = msp.add_hatch(dxfattribs=attrs)
                    hatch.set_solid_fill(**({"rgb": ((col["true_color"] >> 16) & 255, (col["true_color"] >> 8) & 255,
                                                     col["true_color"] & 255)} if "true_color" in col else {"color": col.get("color", 7)}))
                    for i, ring in enumerate(parts):
                        if len(ring) >= 4:
                            hatch.paths.add_polyline_path(_vertices(ring)[:-1], is_closed=True,
                                                          flags=1 if i == 0 else 0)
                    stats["entities"] += 1
                    written.append(hatch)
                else:
                    if col:
                        attrs.update(col)
                    add_lines(parts, attrs, written)
                if entity_hook:
                    for e in written:
                        entity_hook(e, lyr, feat)
        finally:
            colors.close()
    return stats


def geom_vertex_parts(geom, is_poly):
    """Vertex lists [(x, y[, z])] of every linear part / polygon ring of a geometry."""
    if QgsWkbTypes.isCurvedType(geom.wkbType()):
        geom = QgsGeometry(geom.constGet().segmentize())
    has_z = QgsWkbTypes.hasZ(geom.wkbType())
    parts = []
    for part in geom.constParts():
        if is_poly:
            rings = [part.exteriorRing()] + [part.interiorRing(i) for i in range(part.numInteriorRings())]
        else:
            rings = [part]
        for ring in rings:
            if ring is None:
                continue
            pts = []
            for v in ring.vertices():
                pts.append((v.x(), v.y(), v.z()) if has_z and not math.isnan(v.z()) else (v.x(), v.y()))
            parts.append(pts)
    return parts


def layers_extent(layers, export_crs, ctx=None) -> QgsRectangle:
    """Combined extent of ``layers`` in ``export_crs`` (null rectangle when empty)."""
    ctx = ctx or QgsProject.instance().transformContext()
    extent = QgsRectangle()
    extent.setNull()
    for lyr in layers:
        try:
            lyr.updateExtents()
            ext = lyr.extent()
        except Exception:
            continue
        if ext.isNull() or (ext.isEmpty() and lyr.featureCount() == 0):
            continue
        try:
            if lyr.crs().isValid() and export_crs.isValid() and not _same_crs(lyr.crs(), export_crs):
                ext = QgsCoordinateTransform(lyr.crs(), export_crs, ctx).transformBoundingBox(ext)
        except Exception:
            continue
        if extent.isNull():
            extent = QgsRectangle(ext)
        else:
            extent.combineExtentWith(ext)
    return extent


def write_dxf(layers: List[QgsVectorLayer], output_path: str,
              export_crs: QgsCoordinateReferenceSystem, extent=None,
              manager_cls=None, log=None) -> dict:
    """Legacy entry point: write ``layers`` (CAD-import layers) to ``output_path``. Raises on failure."""
    doc = new_document(export_crs)
    stats = write_cad_layers(doc, layers, export_crs, (0.0, 0.0), manager_cls, log)
    # round to 0.1 mm (projected metres) / 1e-9 degree (geographic)
    finalize_document(doc, output_path, extent, 9 if export_crs.isGeographic() else 4)
    return stats


# ---------------------------------------------------------------------------
# Generic GIS layers: geometry + symbology + identity/attributes + labels
# ---------------------------------------------------------------------------

def _string_field_type():
    try:
        from qgis.PyQt.QtCore import QMetaType
        from qgis.core import QgsField
        QgsField("probe", QMetaType.Type.QString)  # QGIS < 3.38 rejects QMetaType
        return QMetaType.Type.QString
    except Exception:
        from qgis.PyQt.QtCore import QVariant
        return QVariant.String


def _provider_caps(layer):
    """(can_change_attribute_values, can_add_attributes) for ``layer``'s provider."""
    from qgis.core import Qgis, QgsVectorDataProvider
    try:
        pr = layer.dataProvider()
        caps = pr.capabilities()
        vpc = getattr(Qgis, "VectorProviderCapability", None)
        c_change = getattr(vpc, "ChangeAttributeValues", None) if vpc else QgsVectorDataProvider.ChangeAttributeValues
        c_add = getattr(vpc, "AddAttributes", None) if vpc else QgsVectorDataProvider.AddAttributes
        return bool(caps & c_change), bool(caps & c_add)
    except Exception:
        return False, False


def deterministic_uid(layer: QgsVectorLayer, fid: int) -> str:
    """Stable uid for a feature that cannot store its own (read-only layer)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"qgis-cad-suite:{layer.id()}:{int(fid)}"))


def ensure_feature_uids(layer: QgsVectorLayer, write_back: bool = True) -> Dict[int, str]:
    """
    Return {fid: uid}. Existing non-empty ``cad_uid`` values are kept (duplicates renewed);
    missing ones are created and, when ``write_back`` and the layer can store them, written
    to the ``cad_uid`` field (added if needed; through the edit buffer when the layer is in
    edit mode, otherwise directly to the provider). Read-only layers get deterministic uids
    from layer id + fid.
    """
    idx = layer.fields().indexFromName(UID_FIELD)
    can_change, can_add = _provider_caps(layer)
    writable = bool(write_back) and not layer.readOnly() and can_change and (idx >= 0 or can_add)
    editing = layer.isEditable()
    if writable and idx < 0:
        from qgis.core import QgsField
        fld = QgsField(UID_FIELD, _string_field_type())
        ok = layer.addAttribute(fld) if editing else layer.dataProvider().addAttributes([fld])
        if ok:
            if not editing:
                layer.updateFields()
            idx = layer.fields().indexFromName(UID_FIELD)
        if idx < 0:
            writable = False

    uids: Dict[int, str] = {}
    seen = set()
    changes: Dict[int, dict] = {}
    req = QgsFeatureRequest().setFlags(QgsFeatureRequest.NoGeometry if hasattr(QgsFeatureRequest, "NoGeometry")
                                       else QgsFeatureRequest.Flag.NoGeometry)
    if idx >= 0:
        req.setSubsetOfAttributes([idx])
    else:
        req.setNoAttributes()
    for f in layer.getFeatures(req):
        v = f[idx] if idx >= 0 else None
        s = str(v).strip() if v is not None else ""
        if s and s.upper() != "NULL" and s not in seen:
            uid = s
        elif writable:
            uid = str(uuid.uuid4())
            changes[f.id()] = {idx: uid}
        else:
            uid = deterministic_uid(layer, f.id())
        seen.add(uid)
        uids[f.id()] = uid
    if changes:
        if editing:
            layer.beginEditCommand("Identifiants CAO (cad_uid)")
            for fid, ch in changes.items():
                layer.changeAttributeValue(fid, idx, ch[idx])
            layer.endEditCommand()
        else:
            layer.dataProvider().changeAttributeValues(changes)
    return uids


def _render_unit_name(unit) -> str:
    try:
        return QgsUnitTypes.encodeUnit(unit)
    except Exception:
        return str(unit)


class _LabelSpec:
    __slots__ = ("expr", "filter", "height", "color")

    def __init__(self, expr, flt, height, color):
        self.expr, self.filter, self.height, self.color = expr, flt, height, color


def _label_specs(layer: QgsVectorLayer, symbology_scale: float, unit_m: float, layer_unit_m: float) -> List[_LabelSpec]:
    """Label rules of ``layer`` (simple or rule-based) with text height in drawing units."""
    from qgis.core import QgsExpression
    try:
        if not layer.labelsEnabled() or layer.labeling() is None:
            return []
        lab = layer.labeling()
        pairs = []
        if lab.type() == "simple":
            pairs.append((None, lab.settings()))
        elif lab.type() == "rule-based":
            for rule in lab.rootRule().descendants():
                if rule.settings() is None or not rule.active():
                    continue
                flt = rule.filterExpression() or None
                if rule.isElse():
                    flt = None
                pairs.append((flt, rule.settings()))
    except Exception:
        return []
    out = []
    for flt, s in pairs:
        if s is None or not getattr(s, "drawLabels", True) or not s.fieldName:
            continue
        expr = QgsExpression(s.fieldName if s.isExpression else QgsExpression.quotedColumnRef(s.fieldName))
        if expr.hasParserError():
            continue
        fmt = s.format()
        size = float(fmt.size() or 10.0)
        unit = _render_unit_name(fmt.sizeUnit()).lower()
        if "mapunit" in unit:
            em = size * layer_unit_m / unit_m
        else:
            mm = size * 0.352778 if "point" in unit else size * 25.4 if "inch" in unit \
                else size * 0.264583 if "pixel" in unit else size
            em = mm / 1000.0 * symbology_scale / unit_m
        out.append(_LabelSpec(expr, QgsExpression(flt) if flt else None, em / _TEXT_EM_FACTOR, fmt.color()))
    return out


def _label_anchor(geom: QgsGeometry, gtype: int):
    """(x, y, rotation_deg, alignment) where a label is placed on a (drawing) geometry."""
    if gtype == 0:
        p = geom.asMultiPoint()[0] if geom.isMultipart() else geom.asPoint()
        return p.x(), p.y(), 0.0, "BOTTOM_LEFT"
    if gtype == 1:
        length = geom.length()
        p = geom.interpolate(length / 2.0)
        if p is None or p.isNull():
            return None
        ang = 90.0 - math.degrees(geom.interpolateAngle(length / 2.0))  # clockwise from north -> CCW from east
        ang = (ang + 180.0) % 360.0 - 180.0
        if ang > 90.0:
            ang -= 180.0
        elif ang <= -90.0:
            ang += 180.0
        pt = p.asPoint()
        return pt.x(), pt.y(), ang, "BOTTOM_CENTER"
    p = geom.pointOnSurface()
    if p is None or p.isNull():
        return None
    pt = p.asPoint()
    return pt.x(), pt.y(), 0.0, "MIDDLE_CENTER"


_ALIGN_TO_ATTACH = {"BOTTOM_LEFT": 7, "BOTTOM_CENTER": 8, "MIDDLE_CENTER": 5}


def _add_label(msp, text: str, x: float, y: float, rot: float, align: str, height: float, attribs: dict):
    if "\n" in text or "\r" in text:
        a = dict(attribs)
        a.update({"char_height": height, "rotation": rot, "insert": (x, y),
                  "attachment_point": _ALIGN_TO_ATTACH.get(align, 7)})
        return msp.add_mtext(_mtext_escape(text), dxfattribs=a)
    from ezdxf.enums import TextEntityAlignment
    a = dict(attribs)
    a.update({"height": height, "rotation": rot})
    t = msp.add_text(text, dxfattribs=a)
    t.set_placement((x, y), align=getattr(TextEntityAlignment, align, TextEntityAlignment.BOTTOM_LEFT))
    return t


def _fallback_qgs_to_dxf(msp, geom: QgsGeometry, attribs: dict) -> list:
    """Linear fallback when cad_geometry is unavailable (no true curves / hatches)."""
    out = []
    gtype = int(geom.type())
    if gtype == 0:
        for v in geom.vertices():
            z = v.z() if QgsWkbTypes.hasZ(geom.wkbType()) and not math.isnan(v.z()) else 0.0
            out.append(msp.add_point((v.x(), v.y(), z), dxfattribs=attribs))
        return out
    for pts in geom_vertex_parts(geom, gtype == 2):
        if len(pts) < 2:
            continue
        zs = {round(p[2], 9) for p in pts if len(p) > 2}
        if len(zs) > 1:
            out.append(msp.add_polyline3d([(p[0], p[1], p[2]) for p in pts], dxfattribs=attribs))
            continue
        closed = len(pts) > 2 and pts[0][:2] == pts[-1][:2]
        a = dict(attribs)
        if zs:
            a["elevation"] = next(iter(zs))
        out.append(msp.add_lwpolyline([p[:2] for p in (pts[:-1] if closed else pts)], format="xy",
                                      close=closed, dxfattribs=a))
    return out


def _is_text_like(layer: QgsVectorLayer) -> bool:
    names = layer.fields().names()
    return int(layer.geometryType()) == 0 and "Text" in names and "Height" in names


def _schema_source_info(layer, dxf_layer, label_layer, export_crs, offset, uid_mode) -> dict:
    try:
        src = layer.publicSource()
    except Exception:
        src = ""
    return {
        "layer_id": layer.id(),
        "layer_name": layer.name(),
        "provider": layer.providerType(),
        "source": src,
        "geometry_type": QgsWkbTypes.displayString(layer.wkbType()),
        "crs_authid": layer.crs().authid(),
        "crs_wkt": layer.crs().toWkt(),
        "export_crs_authid": export_crs.authid(),
        "dxf_layer": dxf_layer,
        "label_layer": label_layer or "",
        "offset": [float(offset[0]), float(offset[1])],
        "uid_field": UID_FIELD,
        "uid_mode": uid_mode,
        "text_layer": _is_text_like(layer),
    }


def write_gis_layer(doc, layer: QgsVectorLayer, export_crs: QgsCoordinateReferenceSystem,
                    offset=(0.0, 0.0), options: Optional[dict] = None, used_names: Optional[set] = None,
                    log=None) -> dict:
    """
    Write one GIS layer into ``doc``: geometry (cad_geometry), styles (cad_symbology),
    schema + per-feature XDATA with uid (cad_gis_bridge) and labels (TEXT/MTEXT).
    Missing companion modules degrade gracefully (linear geometry, colour only, no XDATA).
    Returns per-layer stats.
    """
    options = options or {}
    msp = doc.modelspace()
    ctx = QgsProject.instance().transformContext()
    mapper = _Mapper(layer.crs(), export_crs, ctx, offset)
    keep_curves = bool(options.get("keep_curves", True))
    hatch_polygons = bool(options.get("hatch_polygons", False))
    symbology_scale = float(options.get("symbology_scale", 1000.0) or 1000.0)
    unit_m = drawing_unit_metres(export_crs)
    stats = {"layer": layer.name(), "features": 0, "entities": 0, "labels": 0, "xdata": 0, "skipped": 0}

    def _log(msg):
        if log:
            log(msg)

    try:
        from . import cad_geometry
    except Exception:
        cad_geometry = None
    try:
        from . import cad_symbology
    except Exception:
        cad_symbology = None
    try:
        from . import cad_gis_bridge
    except Exception:
        cad_gis_bridge = None
    if cad_geometry is None:
        _log("cad_geometry indisponible : géométries exportées linéarisées.")
    if cad_gis_bridge is None:
        _log("cad_gis_bridge indisponible : export sans XDATA ni schéma.")

    # ---- DXF layer name (unique per GIS layer)
    base = (cad_symbology.dxf_layer_name(layer.name()) if cad_symbology is not None
            else _layer_name(layer.name(), "SIG"))
    dxf_layer = base
    if used_names is not None:
        n = 2
        while dxf_layer.upper() in used_names:
            dxf_layer = f"{base}_{n}"
            n += 1
        used_names.add(dxf_layer.upper())

    # ---- layer table + linetypes
    layer_attribs = {}
    session = None
    colors = None
    if cad_symbology is not None:
        try:
            layer_attribs = cad_symbology.ensure_dxf_styles(doc, layer, dxf_layer, symbology_scale, unit_m) or {}
            session = cad_symbology.StyleSession(layer, None, symbology_scale, unit_m)
            session.start()
        except Exception as e:
            _log(f"Styles DXF de « {layer.name()} » ignorés : {e}")
            session = None
    if dxf_layer not in doc.layers:
        doc.layers.add(dxf_layer)
    if session is None:
        colors = _SymbolColors(layer)
    ltypes_ok = set()

    # ---- identity
    write_uid = bool(options.get("write_uid", True))
    uids = ensure_feature_uids(layer, write_back=write_uid)
    uid_mode = "field" if layer.fields().indexFromName(UID_FIELD) >= 0 else "deterministic"

    # ---- labels
    label_layer = None
    specs = []
    if options.get("labels", True):
        specs = _label_specs(layer, symbology_scale, unit_m, drawing_unit_metres(layer.crs()))
        if specs:
            label_layer = f"{dxf_layer}_ETIQ"[:255]
            if label_layer not in doc.layers:
                doc.layers.add(label_layer, color=7)
    label_ctx = None
    if specs:
        from qgis.core import QgsExpressionContext, QgsExpressionContextUtils
        label_ctx = QgsExpressionContext()
        label_ctx.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
        for sp in specs:
            sp.expr.prepare(label_ctx)
            if sp.filter is not None:
                sp.filter.prepare(label_ctx)

    # ---- schema
    use_xdata = cad_gis_bridge is not None and options.get("xdata", True)
    bridge_key = layer.name()
    if use_xdata:
        try:
            cad_gis_bridge.ensure_appid(doc)
            bridge_key = cad_gis_bridge.bridge_layer_key(doc, layer)
            cad_gis_bridge.write_layer_schema(
                doc, bridge_key, layer.fields(),
                _schema_source_info(layer, dxf_layer, label_layer, export_crs, offset, uid_mode))
        except Exception as e:
            _log(f"Schéma CAO de « {layer.name()} » non écrit : {e}")
            use_xdata = False

    text_like = _is_text_like(layer)
    gtype = int(layer.geometryType())
    names = layer.fields().names()
    try:
        for feat in layer.getFeatures():
            src = feat.geometry()
            if src is None or src.isNull() or src.isEmpty():
                stats["skipped"] += 1
                continue
            geom = mapper.geom(src)
            if geom is None or geom.isNull():
                stats["skipped"] += 1
                continue
            attribs = {"layer": dxf_layer}
            fill = {}
            if session is not None:
                st = session.style(feat)
                over = cad_symbology.style_overrides(st, layer_attribs)
                lt = over.get("linetype")
                if lt and lt not in ltypes_ok:
                    if lt in doc.linetypes or cad_symbology.ensure_linetype(doc, lt):
                        ltypes_ok.add(lt)
                    else:
                        over.pop("linetype", None)
                attribs.update(over)
                if hatch_polygons and gtype == 2:
                    fill = session.fill_style(feat)
            elif colors is not None:
                attribs.update(_rgb_to_dxf(colors.color(feat)))

            entities = []
            if text_like and feat["Text"] not in (None, "") and str(feat["Text"]) != "NULL":
                p = geom.asMultiPoint()[0] if geom.isMultipart() else geom.asPoint()
                sp0 = src.asMultiPoint()[0] if src.isMultipart() else src.asPoint()
                _, _, rot_d, sc = mapper.frame(sp0.x(), sp0.y())
                h = feat["Height"]
                h = float(h) if h not in (None, "") and str(h) != "NULL" else 2.5
                rot = float(feat["Angle"]) if "Angle" in names and feat["Angle"] not in (None, "") \
                    and str(feat["Angle"]) != "NULL" else 0.0
                a = dict(attribs)
                a.update({"char_height": (h if h > 0 else 2.5) * sc, "rotation": rot + rot_d,
                          "insert": (p.x(), p.y()), "attachment_point": 7})
                entities.append(msp.add_mtext(_mtext_escape(feat["Text"]), dxfattribs=a))
            elif cad_geometry is not None:
                entities = cad_geometry.qgs_to_dxf(msp, geom, attribs, keep_curves=keep_curves,
                                                   hatch_polygons=hatch_polygons) or []
                if fill and hatch_polygons:
                    for e in entities:
                        if e.dxftype() == "HATCH":
                            for k in ("color", "true_color", "transparency"):
                                if k in fill:
                                    try:
                                        e.dxf.set(k, fill[k])
                                    except Exception:
                                        pass
            else:
                entities = _fallback_qgs_to_dxf(msp, geom, attribs)
            if not entities:
                stats["skipped"] += 1
                continue
            stats["features"] += 1
            stats["entities"] += len(entities)
            if use_xdata:
                uid = uids.get(feat.id()) or deterministic_uid(layer, feat.id())
                for e in entities:
                    try:
                        cad_gis_bridge.attach_feature_xdata(e, bridge_key, feat, uid)
                        stats["xdata"] += 1
                    except Exception as ex:
                        _log(f"XDATA non écrite ({layer.name()} #{feat.id()}) : {ex}")
                        break

            # ---- labels
            if specs:
                label_ctx.setFeature(feat)
                for sp in specs:
                    if sp.filter is not None and not sp.filter.evaluate(label_ctx):
                        continue
                    val = sp.expr.evaluate(label_ctx)
                    if val is None or str(val) in ("", "NULL"):
                        continue
                    anchor = _label_anchor(geom, gtype)
                    if anchor is None:
                        continue
                    x, y, rot, align = anchor
                    la = {"layer": label_layer}
                    la.update(_rgb_to_dxf(sp.color))
                    _add_label(msp, str(val), x, y, rot, align, max(sp.height, 1e-6), la)
                    stats["labels"] += 1
                    break  # first matching rule wins (one label per feature)
    finally:
        if session is not None:
            session.stop()
        if colors is not None:
            colors.close()
    stats["dxf_layer"] = dxf_layer
    stats["label_layer"] = label_layer
    return stats


# Group codes holding coordinates / other reals (xdata 1010-1059 left untouched).
_COORD_CODES = set(range(10, 40)) | set(range(110, 140))
_REAL_CODES = set(range(40, 60)) | set(range(140, 150)) | set(range(460, 470))


def _fmt(v: float, decimals: int) -> str:
    s = f"{v:.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _compact_floats(path: str, coord_decimals: int = 4, real_decimals: int = 12, other_coord_decimals: int = 9):
    """
    Rewrite an ASCII DXF rounding real values (code/value line pairs). ``coord_decimals``
    applies to the ENTITIES section only (world coordinates in the export CRS); block
    definitions keep ``other_coord_decimals`` because their local units may be scaled up
    by the INSERT (rounding them to 0.1 mm visibly changed splines / hatches).
    """
    other_coord_decimals = max(other_coord_decimals, coord_decimals)
    out_path = path + ".c"
    with open(path, "r", encoding="utf-8", errors="surrogateescape", newline="") as src, \
            open(out_path, "w", encoding="utf-8", errors="surrogateescape", newline="") as dst:
        buf = []
        section = ""
        prev_section_marker = False
        while True:
            code_line = src.readline()
            if not code_line:
                break
            value_line = src.readline()
            code_s = code_line.strip()
            try:
                code = int(code_s)
            except ValueError:
                code = -1
            if code == 2 and prev_section_marker:
                section = value_line.strip()
            prev_section_marker = code == 0 and value_line.strip() == "SECTION"
            if code in _COORD_CODES or code in _REAL_CODES:
                raw = value_line.strip()
                try:
                    v = float(raw)
                    if code in _COORD_CODES:
                        nv = _fmt(v, coord_decimals if section == "ENTITIES" else other_coord_decimals)
                    else:
                        nv = _fmt(v, real_decimals)
                    eol = value_line[len(value_line.rstrip("\r\n")):]
                    value_line = nv + eol
                except ValueError:
                    pass
            if code >= 0:
                # Group codes need no right-alignment padding (AutoCAD, GDAL and ezdxf strip it).
                code_line = code_s + code_line[len(code_line.rstrip("\r\n")):]
            buf.append(code_line)
            buf.append(value_line)
            if len(buf) >= 20000:
                dst.write("".join(buf))
                buf = []
        dst.write("".join(buf))
    os.replace(out_path, path)


def _copy_missing_text_styles(src_doc, doc, entities) -> None:
    """
    The ezdxf Importer does not bring the text STYLEs used by ATTRIBs of INSERTs nested in
    the imported blocks (AutoCAD then reports undefined styles): copy them from the source.
    """
    def add(name):
        if not name or name in doc.styles or name not in src_doc.styles:
            return
        try:
            s = src_doc.styles.get(name)
            doc.styles.add(name, font=s.dxf.get("font", "arial.ttf") or "arial.ttf")
        except Exception:
            pass

    for e in entities:
        try:
            if e.dxf.hasattr("style"):
                add(e.dxf.style)
            if e.dxftype() == "INSERT":
                for a in e.attribs:
                    add(a.dxf.get("style"))
        except Exception:
            continue


def _copy_attribs(src_doc, doc, feat, new_insert, rot_deg: float = 0.0, scale: float = 1.0):
    """
    Copy the ATTRIBs of the source INSERT (by handle) onto ``new_insert``: offsets from
    the source insertion point are rotated by ``rot_deg`` and scaled by ``scale`` (local
    frame of the reprojection / unit scaling), heights scaled, rotations shifted.
    """
    try:
        handle = feat["Handle"] if "Handle" in feat.fields().names() else None
    except Exception:
        handle = None
    if not handle:
        return
    src = src_doc.entitydb.get(str(handle).upper())
    if src is None or src.dxftype() != "INSERT":
        return
    sx, sy = src.dxf.insert[0], src.dxf.insert[1]
    nx, ny = new_insert.dxf.insert[0], new_insert.dxf.insert[1]
    c, s = math.cos(math.radians(rot_deg)), math.sin(math.radians(rot_deg))

    def place(x, y):
        dx, dy = (x - sx) * scale, (y - sy) * scale
        return nx + dx * c - dy * s, ny + dx * s + dy * c

    for a in src.attribs:
        try:
            ip = a.dxf.insert
            attrs = {
                "layer": a.dxf.layer,
                "height": a.dxf.get("height", 1.0) * scale,
                "rotation": a.dxf.get("rotation", 0.0) + rot_deg,
                "halign": a.dxf.get("halign", 0),
                "valign": a.dxf.get("valign", 0),
                "width": a.dxf.get("width", 1.0),
            }
            if a.dxf.hasattr("align_point"):
                ap = a.dxf.align_point
                attrs["align_point"] = place(ap[0], ap[1])
            style = a.dxf.get("style", "Standard")
            if style not in doc.styles and style in src_doc.styles:
                s_style = src_doc.styles.get(style)
                doc.styles.add(style, font=s_style.dxf.get("font", "arial.ttf") or "arial.ttf")
            if style in doc.styles:
                attrs["style"] = style
            if a.dxf.hasattr("color"):
                attrs["color"] = a.dxf.color
            if a.dxf.hasattr("true_color"):
                attrs["true_color"] = a.dxf.true_color
            if a.is_invisible:
                attrs["flags"] = 1
            if a.dxf.layer not in doc.layers:
                doc.layers.add(a.dxf.layer)
            new_insert.add_attrib(a.dxf.tag, a.dxf.text, insert=place(ip[0], ip[1]), dxfattribs=attrs)
        except Exception:
            continue
