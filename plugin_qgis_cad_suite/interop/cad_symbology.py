# -*- coding: utf-8 -*-
"""Symbologie QGIS <-> DXF (couleur, type de ligne, epaisseur, transparence).

Moitie "style" du pont CAO <-> SIG :

* ``feature_dxf_style``  : style DXF equivalent a l'apparence d'une entite
  (tous types de moteurs de rendu : symbole unique, categorise, gradue,
  par regles, couleurs definies par donnees).
* ``ensure_dxf_styles``  : cree la couche DXF (table LAYER) et les LTYPE
  (vrai motif de tirets) puis renvoie le style "ByLayer" dominant.
* ``dxf_style_to_symbol``: symbole QGIS equivalent a un style lu dans un DXF.
* ``nearest_lineweight`` : epaisseur normalisee AutoCAD la plus proche.

Conventions
-----------
* Les epaisseurs DXF sont en centiemes de mm (``lineweight=25`` -> 0.25 mm).
* Couleur : ACI exact quand la couleur RGB existe dans la palette AutoCAD,
  sinon ``true_color`` (entier 0xRRGGBB). Le noir (0,0,0) est ecrit en ACI 7
  (convention AutoCAD : blanc/noir selon le fond) et relu comme noir ; le
  blanc pur est ecrit en ``true_color`` pour que l'aller-retour reste exact.
* Les motifs de tirets sont convertis du papier (mm) vers les unites du dessin
  par ``scale`` (denominateur d'echelle, 1000 = 1/1000) et ``drawing_unit_m``
  (metres par unite de dessin).
* ezdxf est importe paresseusement ; sans lui les fonctions DXF renvoient
  ``None``/``False`` et ``last_error`` contient un message en francais.
"""

import hashlib
from typing import Dict, List, Optional, Sequence, Tuple

from qgis.core import (
    Qgis,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsFillSymbol,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsRenderContext,
    QgsSimpleFillSymbolLayer,
    QgsSimpleLineSymbolLayer,
    QgsSimpleMarkerSymbolLayer,
    QgsSymbolLayer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor

last_error: str = ""

#: Epaisseurs AutoCAD standard (centiemes de mm).
AUTOCAD_LINEWEIGHTS: Tuple[int, ...] = (
    0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80, 90, 100,
    106, 120, 140, 158, 200, 211,
)

DEFAULT_SCALE = 1000.0
DEFAULT_WIDTH_MM = 0.25
_SAMPLE_LIMIT = 2000
_STYLE_KEYS = ("color", "true_color", "linetype", "lineweight", "transparency")

# Motifs Qt (multiples de l'epaisseur du trait) -> [trait, vide, ...]
_QT_PATTERNS = {
    "DashLine": [4.0, 2.0],
    "DotLine": [1.0, 2.0],
    "DashDotLine": [4.0, 2.0, 1.0, 2.0],
    "DashDotDotLine": [4.0, 2.0, 1.0, 2.0, 1.0, 2.0],
}

# Types de ligne AutoCAD usuels (motif en mm papier, repli quand LTYPE absent)
_STD_LTYPES_MM = {
    "DASHED": [12.7, 6.35],
    "HIDDEN": [6.35, 3.175],
    "CENTER": [31.75, 6.35, 6.35, 6.35],
    "PHANTOM": [31.75, 6.35, 6.35, 6.35, 6.35, 6.35],
    "DOT": [0.0, 6.35],
    "DASHDOT": [12.7, 6.35, 0.0, 6.35],
    "DIVIDE": [12.7, 6.35, 0.0, 6.35, 0.0, 6.35],
    "BORDER": [12.7, 6.35, 12.7, 6.35, 0.0, 6.35],
}
_CONTINUOUS = ("", "CONTINUOUS", "BYLAYER", "BYBLOCK")

_LTYPE_REGISTRY: Dict[str, List[float]] = {}


def _set_error(msg: str) -> None:
    global last_error
    last_error = msg


def _ezdxf_colors():
    try:
        from ezdxf import colors
        return colors
    except Exception as exc:  # pragma: no cover - ezdxf absent
        _set_error("ezdxf est indisponible : %s" % exc)
        return None


# ---------------------------------------------------------------------------
# Epaisseurs
# ---------------------------------------------------------------------------

def nearest_lineweight(mm: float) -> int:
    """Epaisseur AutoCAD standard (centiemes de mm) la plus proche de ``mm``."""
    try:
        mm = float(mm)
    except (TypeError, ValueError):
        return 25
    if mm != mm or mm <= 0:
        return 0
    target = mm * 100.0
    return min(AUTOCAD_LINEWEIGHTS, key=lambda lw: (abs(lw - target), lw))


# ---------------------------------------------------------------------------
# Couleurs
# ---------------------------------------------------------------------------

_ACI_BY_RGB: Optional[Dict[int, int]] = None
_ACI_RGB: Optional[List[Tuple[int, Tuple[int, int, int]]]] = None


def _aci_tables():
    global _ACI_BY_RGB, _ACI_RGB
    if _ACI_BY_RGB is None:
        colors = _ezdxf_colors()
        by_rgb: Dict[int, int] = {}
        rgbs: List[Tuple[int, Tuple[int, int, int]]] = []
        if colors is not None:
            for aci in range(1, 256):
                rgb = tuple(colors.aci2rgb(aci))
                key = (rgb[0] << 16) | (rgb[1] << 8) | rgb[2]
                if aci in (7, 255):  # blanc/noir : traite a part
                    continue
                by_rgb.setdefault(key, aci)
                rgbs.append((aci, rgb))
        _ACI_BY_RGB, _ACI_RGB = by_rgb, rgbs
    return _ACI_BY_RGB, _ACI_RGB


def rgb_to_aci_exact(r: int, g: int, b: int) -> Optional[int]:
    """ACI dont la couleur est exactement (r, g, b), sinon None."""
    if (r, g, b) == (0, 0, 0):
        return 7
    by_rgb, _ = _aci_tables()
    return by_rgb.get((r << 16) | (g << 8) | b)


def nearest_aci(r: int, g: int, b: int) -> int:
    """ACI le plus proche (distance RVB)."""
    exact = rgb_to_aci_exact(r, g, b)
    if exact is not None:
        return exact
    _, rgbs = _aci_tables()
    if not rgbs:
        return 7
    return min(
        rgbs,
        key=lambda t: (t[1][0] - r) ** 2 + (t[1][1] - g) ** 2 + (t[1][2] - b) ** 2,
    )[0]


def aci_to_rgb(aci: int) -> Optional[Tuple[int, int, int]]:
    """RVB d'un ACI (7 -> noir ; 0/256/negatif -> None car ByBlock/ByLayer/off)."""
    try:
        aci = int(aci)
    except (TypeError, ValueError):
        return None
    if aci <= 0 or aci >= 256:
        return None
    if aci == 7:
        return (0, 0, 0)
    colors = _ezdxf_colors()
    if colors is None:
        return None
    rgb = colors.aci2rgb(aci)
    return (int(rgb[0]), int(rgb[1]), int(rgb[2]))


def _color_to_style(qcolor: QColor) -> Dict[str, int]:
    r, g, b = qcolor.red(), qcolor.green(), qcolor.blue()
    aci = rgb_to_aci_exact(r, g, b)
    if aci is not None:
        return {"color": aci}
    return {"true_color": (r << 16) | (g << 8) | b}


def _style_rgb(style: dict) -> Optional[Tuple[int, int, int]]:
    tc = style.get("true_color")
    if tc is not None:
        tc = int(tc)
        return ((tc >> 16) & 255, (tc >> 8) & 255, tc & 255)
    if style.get("color") is not None:
        return aci_to_rgb(style["color"])
    return None


# ---------------------------------------------------------------------------
# Unites et motifs
# ---------------------------------------------------------------------------

def _unit_name(unit) -> str:
    name = getattr(unit, "name", None)
    return str(name if name is not None else unit)


def _to_mm(value: float, unit, scale: float) -> float:
    name = _unit_name(unit)
    if name in ("Millimeters", "0") or unit == 0:
        return float(value)
    if name == "Points":
        return float(value) * 25.4 / 72.0
    if name == "Inches":
        return float(value) * 25.4
    if name == "Pixels":
        return float(value) * 25.4 / 96.0
    if name in ("MapUnits", "MetersInMapUnits"):
        return float(value) * 1000.0 / max(scale, 1e-9)
    return float(value)


def _fmt_len(v: float) -> str:
    return ("%g" % round(abs(v), 4)).replace(".", "p")


def _ltype_name(pattern: Sequence[float]) -> str:
    """Nom deterministe d'un LTYPE a partir du motif en unites de dessin."""
    parts = [_fmt_len(v) for v in pattern]
    name = "QGIS_" + "_".join(parts)
    if len(name) > 40:
        name = "QGIS_" + hashlib.md5(name.encode("ascii")).hexdigest()[:10]
    return name


def _normalise_pattern(pattern_mm: Sequence[float]) -> List[float]:
    pat = [max(0.0, float(v)) for v in pattern_mm]
    if len(pat) % 2:
        pat = pat * 2  # QGIS repete un motif impair en l'inversant
    if sum(pat) <= 1e-9:
        return []
    return pat


def _pattern_to_drawing_units(pattern_mm: Sequence[float], scale: float,
                              drawing_unit_m: float) -> List[float]:
    k = scale / 1000.0 / (drawing_unit_m if drawing_unit_m > 0 else 1.0)
    return [round(v * k, 6) for v in pattern_mm]


def _dxf_pattern(pattern_du: Sequence[float]) -> List[float]:
    """[trait, vide, ...] -> liste ezdxf [longueur totale, +trait, -vide, ...]."""
    elems: List[float] = []
    for i, v in enumerate(pattern_du):
        elems.append(v if i % 2 == 0 else -v)
    return [sum(abs(v) for v in elems)] + elems


def ensure_linetype(doc, name: str, pattern_du: Optional[Sequence[float]] = None) -> bool:
    """Cree le LTYPE ``name`` dans ``doc`` s'il manque (motif connu du registre)."""
    if not name or name.upper() in _CONTINUOUS:
        return True
    try:
        if doc.linetypes.has_entry(name):
            return True
        if pattern_du is None:
            pattern_du = _LTYPE_REGISTRY.get(name)
        if not pattern_du:
            return False
        desc = "QGIS " + " ".join(("%g" % v) for v in pattern_du)
        doc.linetypes.add(name, pattern=_dxf_pattern(pattern_du), description=desc)
        return True
    except Exception as exc:
        _set_error("Creation du type de ligne %s impossible : %s" % (name, exc))
        return False


# ---------------------------------------------------------------------------
# Extraction du style d'un symbole QGIS
# ---------------------------------------------------------------------------

class _Style:
    __slots__ = ("stroke", "fill", "width_mm", "dash_mm", "opacity", "fill_opacity", "visible")

    def __init__(self):
        self.stroke: Optional[QColor] = None
        self.fill: Optional[QColor] = None
        self.width_mm: Optional[float] = None
        self.dash_mm: Optional[List[float]] = None
        self.opacity: float = 1.0
        self.fill_opacity: float = 1.0
        self.visible: bool = True


def _prop(name: str):
    key = getattr(QgsSymbolLayer, "Property" + name, None)
    if key is None:
        key = getattr(QgsSymbolLayer.Property, name, None)
    return key


def _dd_color(sl, name: str, expr_ctx, default: QColor) -> QColor:
    try:
        dd = sl.dataDefinedProperties()
        key = _prop(name)
        if key is None or not dd.isActive(key):
            return default
        res = dd.property(key).valueAsColor(expr_ctx, default)
        if isinstance(res, tuple):
            res, ok = res[0], (res[1] if len(res) > 1 else True)
            if not ok:
                return default
        if isinstance(res, QColor) and res.isValid():
            return res
    except Exception:
        pass
    return default


def _dd_double(sl, name: str, expr_ctx, default: float) -> float:
    try:
        dd = sl.dataDefinedProperties()
        key = _prop(name)
        if key is None or not dd.isActive(key):
            return default
        res = dd.property(key).valueAsDouble(expr_ctx, default)
        if isinstance(res, tuple):
            res, ok = res[0], (res[1] if len(res) > 1 else True)
            if not ok:
                return default
        return float(res)
    except Exception:
        return default


def _alpha_split(qc: QColor) -> Tuple[QColor, float]:
    c = QColor(qc)
    a = c.alphaF()
    c.setAlpha(255)
    return c, a


def _layer_style(sl, expr_ctx, scale: float, kind: str) -> Optional[_Style]:
    """Style d'une couche de symbole ; ``kind`` = point|line|polygon."""
    st = _Style()
    try:
        if not sl.enabled():
            return None
    except Exception:
        pass
    try:
        if isinstance(sl, QgsSimpleLineSymbolLayer):
            col = _dd_color(sl, "StrokeColor", expr_ctx, sl.color())
            width = _dd_double(sl, "StrokeWidth", expr_ctx, sl.width())
            st.width_mm = _to_mm(width, sl.widthUnit(), scale)
            ps = sl.penStyle()
            if ps == Qt.PenStyle.NoPen:
                return None
            st.stroke = col
            if sl.useCustomDashPattern():
                vec = list(sl.customDashVector())
                unit = sl.customDashPatternUnit()
                if _unit_name(unit) in ("Millimeters", "0") or unit == 0:
                    dash = [float(v) for v in vec]
                else:
                    dash = [_to_mm(v, unit, scale) for v in vec]
                st.dash_mm = _normalise_pattern(dash)
            else:
                for qt_name, pat in _QT_PATTERNS.items():
                    if ps == getattr(Qt.PenStyle, qt_name):
                        w = max(st.width_mm or 0.0, DEFAULT_WIDTH_MM) if (st.width_mm or 0) < DEFAULT_WIDTH_MM else st.width_mm
                        st.dash_mm = _normalise_pattern([p * w for p in pat])
                        break
            return st
        if isinstance(sl, QgsSimpleFillSymbolLayer):
            fill = _dd_color(sl, "FillColor", expr_ctx, sl.fillColor())
            stroke = _dd_color(sl, "StrokeColor", expr_ctx, sl.strokeColor())
            width = _dd_double(sl, "StrokeWidth", expr_ctx, sl.strokeWidth())
            st.width_mm = _to_mm(width, sl.strokeWidthUnit(), scale)
            if sl.brushStyle() != Qt.BrushStyle.NoBrush:
                st.fill = fill
            if sl.strokeStyle() != Qt.PenStyle.NoPen:
                st.stroke = stroke
                ps = sl.strokeStyle()
                for qt_name, pat in _QT_PATTERNS.items():
                    if ps == getattr(Qt.PenStyle, qt_name):
                        w = max(st.width_mm or 0.0, DEFAULT_WIDTH_MM)
                        st.dash_mm = _normalise_pattern([p * w for p in pat])
                        break
            return st
        if isinstance(sl, QgsSimpleMarkerSymbolLayer):
            fill = _dd_color(sl, "FillColor", expr_ctx, sl.fillColor())
            stroke = _dd_color(sl, "StrokeColor", expr_ctx, sl.strokeColor())
            st.fill = fill
            st.stroke = fill if fill.alpha() > 0 else stroke
            return st
        # Couche generique (marqueur de ligne, SVG, degrade...) : couleur du symbole
        col = sl.color()
        if kind == "polygon":
            st.fill = col
            st.stroke = sl.strokeColor() if hasattr(sl, "strokeColor") else col
        else:
            st.stroke = col
        sub = sl.subSymbol() if hasattr(sl, "subSymbol") else None
        if sub is not None:
            st.stroke = sub.color()
        return st
    except Exception:
        return None


def _symbol_style(symbol, expr_ctx, scale: float, layer_opacity: float) -> Optional[_Style]:
    """Style dominant d'un QgsSymbol : couche superieure visible."""
    if symbol is None:
        return None
    t = symbol.type()
    name = _unit_name(t)
    kind = "point" if name in ("Marker", "0") or t == 0 else (
        "line" if name in ("Line", "1") or t == 1 else "polygon")
    best: Optional[_Style] = None
    for i in range(symbol.symbolLayerCount()):
        st = _layer_style(symbol.symbolLayer(i), expr_ctx, scale, kind)
        if st is not None and (st.stroke is not None or st.fill is not None):
            best = st  # la derniere couche est dessinee au-dessus
    if best is None:
        return None
    base = best.stroke if best.stroke is not None else best.fill
    best.opacity = symbol.opacity() * layer_opacity * (base.alphaF() if base is not None else 1.0)
    if best.stroke is not None:
        best.stroke, _ = _alpha_split(best.stroke)
    best.fill_opacity = symbol.opacity() * layer_opacity
    if best.fill is not None:
        best.fill, fa = _alpha_split(best.fill)
        best.fill_opacity *= fa
    if best.stroke is None and best.fill is not None:
        best.stroke = best.fill
    return best


# ---------------------------------------------------------------------------
# Session de rendu (renderer demarre une seule fois)
# ---------------------------------------------------------------------------

class StyleSession:
    """Resout le style DXF d'entites d'une couche (renderer demarre/arrete correctement).

    Utilisation::

        with StyleSession(layer) as s:
            for f in layer.getFeatures():
                style = s.style(f)
    """

    def __init__(self, layer: QgsVectorLayer, context=None, scale: float = DEFAULT_SCALE,
                 drawing_unit_m: float = 1.0):
        self.layer = layer
        self.scale = float(scale or DEFAULT_SCALE)
        self.drawing_unit_m = float(drawing_unit_m or 1.0)
        self._base_context = context if isinstance(context, QgsRenderContext) else None
        self._renderer = None
        self._ctx: Optional[QgsRenderContext] = None
        self._started = False
        self._opacity = 1.0

    def start(self) -> bool:
        if self._started:
            return True
        r = self.layer.renderer()
        if r is None:
            return False
        self._renderer = r.clone()
        ctx = QgsRenderContext(self._base_context) if self._base_context is not None else QgsRenderContext()
        ec = QgsExpressionContext()
        ec.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(self.layer))
        ctx.setExpressionContext(ec)
        self._ctx = ctx
        try:
            self._renderer.startRender(ctx, self.layer.fields())
        except Exception as exc:
            _set_error("Demarrage du rendu impossible : %s" % exc)
            self._renderer = None
            return False
        try:
            self._opacity = float(self.layer.opacity())
        except Exception:
            self._opacity = 1.0
        self._started = True
        return True

    def stop(self) -> None:
        if self._started and self._renderer is not None:
            try:
                self._renderer.stopRender(self._ctx)
            except Exception:
                pass
        self._started = False
        self._renderer = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()
        return False

    # -- internals ---------------------------------------------------------
    def _feature_style(self, feature) -> Optional[_Style]:
        if not self._started and not self.start():
            return None
        ec = self._ctx.expressionContext()
        try:
            ec.setFeature(feature)
        except Exception:
            pass
        try:
            symbols = self._renderer.symbolsForFeature(feature, self._ctx)
        except Exception:
            symbols = None
        if not symbols:
            return None
        return _symbol_style(symbols[0], ec, self.scale, self._opacity)

    def all_symbol_styles(self) -> List[_Style]:
        if not self._started and not self.start():
            return []
        out = []
        try:
            symbols = self._renderer.symbols(self._ctx)
        except Exception:
            symbols = []
        for sym in symbols:
            st = _symbol_style(sym, self._ctx.expressionContext(), self.scale, self._opacity)
            if st is not None:
                out.append(st)
        return out

    def has_data_defined(self) -> bool:
        if not self._started and not self.start():
            return False
        try:
            for sym in self._renderer.symbols(self._ctx):
                for i in range(sym.symbolLayerCount()):
                    if sym.symbolLayer(i).dataDefinedProperties().hasActiveProperties():
                        return True
        except Exception:
            return False
        return False

    def to_dxf(self, st: Optional[_Style], fill: bool = False) -> Dict[str, object]:
        """Convertit un style interne en attributs DXF (cles de ``_STYLE_KEYS``)."""
        if st is None:
            return {}
        out: Dict[str, object] = {}
        col = st.fill if (fill and st.fill is not None) else st.stroke
        if col is not None:
            out.update(_color_to_style(col))
        if not fill:
            if st.dash_mm:
                pat = _pattern_to_drawing_units(st.dash_mm, self.scale, self.drawing_unit_m)
                name = _ltype_name(pat)
                _LTYPE_REGISTRY[name] = pat
                out["linetype"] = name
            else:
                out["linetype"] = "Continuous"
            if st.width_mm is not None:
                out["lineweight"] = nearest_lineweight(st.width_mm)
        op = st.fill_opacity if (fill and st.fill is not None) else st.opacity
        if op < 0.999:
            out["transparency"] = _transparency_value(1.0 - max(0.0, op))
        return out

    def style(self, feature) -> Dict[str, object]:
        return self.to_dxf(self._feature_style(feature))

    def fill_style(self, feature) -> Dict[str, object]:
        """Couleur/transparence de remplissage (pour HATCH)."""
        return self.to_dxf(self._feature_style(feature), fill=True)


def _transparency_value(transparency: float) -> int:
    colors = _ezdxf_colors()
    transparency = min(1.0, max(0.0, transparency))
    if colors is None:
        return int(round((1.0 - transparency) * 255)) | 0x02000000
    return int(colors.float2transparency(transparency))


# ---------------------------------------------------------------------------
# API publique
# ---------------------------------------------------------------------------

def feature_dxf_style(layer: QgsVectorLayer, feature, context=None) -> dict:
    """Style DXF d'une entite : ``{'color'|'true_color', 'linetype', 'lineweight', 'transparency'}``.

    ``context`` peut etre une ``StyleSession`` (recommande en boucle : le renderer
    n'est demarre qu'une fois), un ``QgsRenderContext`` ou ``None`` (session
    ponctuelle). ``transparency`` n'est present que si l'entite est translucide.
    Renvoie ``{}`` si l'entite n'est pas rendue.
    """
    if isinstance(context, StyleSession):
        return context.style(feature)
    with StyleSession(layer, context) as s:
        return s.style(feature)


def dxf_layer_name(name: str) -> str:
    """Nom de couche DXF valide (caracteres interdits remplaces par '_')."""
    bad = '<>/\\":;?*|=`'
    out = "".join("_" if (ch in bad or ord(ch) < 32) else ch for ch in str(name or "")).strip()
    return (out or "0")[:255]


def style_overrides(style: dict, layer_attribs: dict) -> dict:
    """Attributs a poser sur l'entite seulement quand elle differe de la couche (ByLayer sinon)."""
    out: Dict[str, object] = {}
    if not style:
        return out
    s_rgb, l_rgb = _style_rgb(style), _style_rgb(layer_attribs or {})
    if s_rgb is not None and s_rgb != l_rgb:
        for k in ("color", "true_color"):
            if k in style:
                out[k] = style[k]
    if style.get("linetype") and style.get("linetype") != (layer_attribs or {}).get("linetype"):
        out["linetype"] = style["linetype"]
    if style.get("lineweight") is not None and style.get("lineweight") != (layer_attribs or {}).get("lineweight"):
        out["lineweight"] = style["lineweight"]
    st_t = style.get("transparency")
    la_t = (layer_attribs or {}).get("transparency")
    if st_t != la_t:
        out["transparency"] = st_t if st_t is not None else _transparency_value(0.0)
    return out


def ensure_dxf_styles(doc, layer: QgsVectorLayer, layer_name: Optional[str] = None,
                      scale: float = DEFAULT_SCALE, drawing_unit_m: float = 1.0) -> dict:
    """Cree la couche DXF + les LTYPE de ``layer`` ; renvoie le style de couche dominant.

    Les LTYPE de tous les symboles du moteur de rendu (et des entites echantillonnees
    en cas de couleurs/styles definis par donnees) sont ajoutes a ``doc`` afin que les
    surcharges par entite (``style_overrides``) referencent des types existants.
    Renvoie ``{}`` (et ``last_error``) si ezdxf manque.
    """
    if _ezdxf_colors() is None or doc is None:
        return {}
    name = dxf_layer_name(layer_name or layer.name())
    attribs: Dict[str, object] = {}
    try:
        with StyleSession(layer, None, scale, drawing_unit_m) as s:
            styles = [s.to_dxf(st) for st in s.all_symbol_styles()]
            sampled: List[Dict[str, object]] = []
            r = layer.renderer()
            single = r is not None and r.type() == "singleSymbol" and not s.has_data_defined()
            if not single and layer.featureCount() != 0:
                from qgis.core import QgsFeatureRequest
                req = QgsFeatureRequest().setLimit(_SAMPLE_LIMIT)
                for f in layer.getFeatures(req):
                    sampled.append(s.style(f))
            pool = [d for d in sampled if d] or styles
            if pool:
                counts: Dict[tuple, int] = {}
                first: Dict[tuple, dict] = {}
                for d in pool:
                    key = tuple(sorted((k, d[k]) for k in d))
                    counts[key] = counts.get(key, 0) + 1
                    first.setdefault(key, d)
                attribs = dict(first[max(counts, key=counts.get)])
            for d in styles + sampled:
                lt = d.get("linetype")
                if lt:
                    ensure_linetype(doc, lt)
        # Table LAYER
        if doc.layers.has_entry(name):
            lay = doc.layers.get(name)
        else:
            lay = doc.layers.add(name)
        rgb = _style_rgb(attribs)
        if rgb is not None:
            lay.color = nearest_aci(*rgb)
            if "true_color" in attribs:
                lay.rgb = rgb
        lt = attribs.get("linetype")
        if lt and ensure_linetype(doc, lt):
            lay.dxf.linetype = lt
        if attribs.get("lineweight") is not None:
            lay.dxf.lineweight = int(attribs["lineweight"])
        if attribs.get("transparency") is not None:
            try:
                lay.transparency = _ezdxf_colors().transparency2float(attribs["transparency"])
            except Exception:
                pass
    except Exception as exc:
        _set_error("Styles DXF de la couche %s impossibles : %s" % (layer.name(), exc))
    return attribs


# ---------------------------------------------------------------------------
# DXF -> symbole QGIS
# ---------------------------------------------------------------------------

def _geom_kind(geom_type) -> str:
    if isinstance(geom_type, str):
        g = geom_type.lower()
        if "poly" in g or "surf" in g or "hatch" in g or "fill" in g:
            return "polygon"
        if "point" in g or "marker" in g or "block" in g or "insert" in g:
            return "point"
        return "line"
    try:
        v = int(getattr(geom_type, "value", geom_type))
    except (TypeError, ValueError):
        return "line"
    return {0: "point", 1: "line", 2: "polygon"}.get(v, "line")


def _pattern_from_dxf(name: Optional[str], pattern, scale: float,
                      drawing_unit_m: float) -> Optional[List[float]]:
    """Motif DXF -> [trait, vide, ...] en mm papier (None si continu)."""
    k_mm = 1000.0 / max(scale, 1e-9) * (drawing_unit_m if drawing_unit_m > 0 else 1.0)
    if pattern:
        try:
            vals = [float(v) for v in pattern]
        except (TypeError, ValueError):
            vals = []
        if len(vals) % 2 == 1:
            vals = vals[1:]  # longueur totale en tete
        if vals:
            pat = [abs(v) * k_mm for v in vals]
            return _normalise_pattern(pat) or None
    up = (name or "").upper()
    if up in _CONTINUOUS:
        return None
    if name in _LTYPE_REGISTRY:
        return _normalise_pattern([v * k_mm for v in _LTYPE_REGISTRY[name]]) or None
    base = up.rstrip("0123456789X.").rstrip("_")
    for std in sorted(_STD_LTYPES_MM, key=len, reverse=True):
        if base == std or up.startswith(std):
            return _normalise_pattern(_STD_LTYPES_MM[std]) or None
    if up.startswith("QGIS_"):
        try:
            toks = [float(t.replace("p", ".")) for t in name[5:].split("_")]
            return _normalise_pattern([v * k_mm for v in toks]) or None
        except ValueError:
            return None
    return None


def dxf_style_to_symbol(geom_type, color=None, true_color=None, linetype_name=None,
                        linetype_pattern=None, lineweight=None, transparency=None,
                        scale: float = DEFAULT_SCALE, drawing_unit_m: float = 1.0,
                        fill: bool = False):
    """Symbole QGIS equivalent a un style DXF (couleurs deja resolues, pas ByLayer).

    * ``color`` : ACI ; ``true_color`` : 0xRRGGBB (prioritaire). ACI 7 -> noir.
    * ``linetype_pattern`` : motif DXF en unites du dessin, ``[trait, -vide, ...]``,
      avec ou sans longueur totale en tete ; ``None`` -> deduit du nom.
    * ``lineweight`` : centiemes de mm (valeurs negatives : ByLayer/ByBlock -> 0.25 mm).
    * ``transparency`` : valeur DXF (0x02000000 | alpha), flottant 0..1 ou None.
    * ``fill`` : polygones, remplit avec la couleur (sinon contour seul).
    """
    rgb: Optional[Tuple[int, int, int]] = None
    if true_color is not None:
        try:
            tc = int(true_color)
            rgb = ((tc >> 16) & 255, (tc >> 8) & 255, tc & 255)
        except (TypeError, ValueError):
            rgb = None
    if rgb is None and color is not None:
        rgb = aci_to_rgb(color)
    qcol = QColor(*rgb) if rgb is not None else QColor(0, 0, 0)

    width = DEFAULT_WIDTH_MM
    if lineweight is not None:
        try:
            if int(lineweight) >= 0:
                width = max(int(lineweight), 0) / 100.0
        except (TypeError, ValueError):
            pass

    opacity = 1.0
    if transparency is not None:
        try:
            tv = transparency
            if isinstance(tv, float) and 0.0 <= tv <= 1.0:
                opacity = 1.0 - tv
            else:
                colors = _ezdxf_colors()
                if colors is not None:
                    opacity = 1.0 - float(colors.transparency2float(int(tv)))
        except Exception:
            opacity = 1.0
    opacity = min(1.0, max(0.0, opacity))

    kind = _geom_kind(geom_type)
    dash = _pattern_from_dxf(linetype_name, linetype_pattern, scale, drawing_unit_m)

    if kind == "point":
        sl = QgsSimpleMarkerSymbolLayer()
        sl.setColor(qcol)
        sl.setStrokeColor(qcol)
        sl.setStrokeWidth(0.0)
        sl.setSize(2.4)
        symbol = QgsMarkerSymbol()
        symbol.changeSymbolLayer(0, sl)
    elif kind == "polygon":
        sl = QgsSimpleFillSymbolLayer()
        fillc = QColor(qcol)
        if not fill:
            fillc.setAlpha(0)
        sl.setFillColor(fillc)
        sl.setBrushStyle(Qt.BrushStyle.SolidPattern if fill else Qt.BrushStyle.NoBrush)
        sl.setStrokeColor(qcol)
        sl.setStrokeWidth(width)
        if dash:
            sl.setStrokeStyle(_closest_pen_style(dash, width))
        symbol = QgsFillSymbol()
        symbol.changeSymbolLayer(0, sl)
    else:
        sl = QgsSimpleLineSymbolLayer(qcol, width)
        if dash:
            sl.setUseCustomDashPattern(True)
            sl.setCustomDashVector(list(dash))
            try:
                sl.setCustomDashPatternUnit(Qgis.RenderUnit.Millimeters)
            except Exception:
                pass
        symbol = QgsLineSymbol()
        symbol.changeSymbolLayer(0, sl)
    symbol.setOpacity(opacity)
    return symbol


def _closest_pen_style(dash_mm: Sequence[float], width_mm: float):
    """Style de trait Qt le plus proche (les contours de remplissage n'ont pas de motif libre)."""
    w = max(width_mm, DEFAULT_WIDTH_MM)
    best, best_err = Qt.PenStyle.DashLine, float("inf")
    for qt_name, pat in _QT_PATTERNS.items():
        cand = [p * w for p in pat]
        if len(cand) != len(dash_mm):
            continue
        err = sum(abs(a - b) for a, b in zip(cand, dash_mm))
        if err < best_err:
            best, best_err = getattr(Qt.PenStyle, qt_name), err
    return best
