# -*- coding: utf-8 -*-
"""
Label settings helpers implementing the project cartographic charter (AGENTS.md §2).

- General typography: Calibri 8.5 pt Bold, anthracite #141414.
- Mandatory halo: white buffer 1.2 mm.
- Leader lines: QgsSimpleLineCallout, 0.35 mm, #282828, anchored on the feature exterior.
- Network-specific expressions (EP pipes / structures) and the fire-tank exception
  (#B91C1C, 9 pt Bold, star, 1.5 mm halo).

Works on QGIS 3.x (Qt5) and QGIS 4.x (Qt6): enum access goes through ``_enum``.
"""

from typing import Optional

from qgis.core import (
    Qgis,
    QgsPalLayerSettings,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtGui import QColor, QFont

CHARTER_FONT_FAMILY = "Calibri"
CHARTER_FONT_FALLBACK = "Arial"
CHARTER_TEXT_SIZE_PT = 8.5
CHARTER_TEXT_COLOR = "#141414"
CHARTER_BUFFER_COLOR = "#FFFFFF"
CHARTER_BUFFER_MM = 1.2
CHARTER_CALLOUT_WIDTH_MM = 0.35
CHARTER_CALLOUT_COLOR = "#282828"

FIRE_TANK_COLOR = "#B91C1C"
FIRE_TANK_SIZE_PT = 9.0
FIRE_TANK_BUFFER_MM = 1.5

# AGENTS.md §2 — pipes (CANALASS_L_EP)
CANALISATION_LABEL_EXPRESSION = (
    "coalesce('Ø ' || \"diametre\" || ' mm — ', '') || coalesce(\"materiau\", '') "
    "|| coalesce(' (' || round(\"longcana\", 1) || ' m)', '')"
)

# AGENTS.md §2 — structures (OUVRASS_P_EP): line 1 type + number, line 2 ZTN / depth (hidden if NULL)
OUVRAGE_LABEL_EXPRESSION = (
    "CASE "
    "WHEN \"fnouvass\" = '07' THEN 'Avaloir ' || \"num\" "
    "WHEN \"fnouvass\" = '06' THEN 'Regard ' || \"num\" "
    "WHEN \"fnouvass\" = '15' THEN 'Buse ' || \"num\" "
    "WHEN \"fnouvass\" = '05' THEN 'Rejet ' || \"num\" "
    "WHEN \"fnouvass\" = '20' THEN 'Mare ' || \"num\" || coalesce(' (' || \"nom\" || ')', '') "
    "WHEN \"fnouvass\" = '98' THEN 'Nœud ' || \"num\" "
    "ELSE 'Ouvrage ' || \"num\" END "
    "|| coalesce('\\n' || "
    "CASE WHEN \"ztn\" IS NOT NULL AND \"profondeur\" IS NOT NULL "
    "THEN 'ZTN: ' || round(\"ztn\", 2) || ' m — Prof: ' || round(\"profondeur\", 2) || ' m' "
    "WHEN \"ztn\" IS NOT NULL THEN 'ZTN: ' || round(\"ztn\", 2) || ' m' "
    "WHEN \"profondeur\" IS NOT NULL THEN 'Prof: ' || round(\"profondeur\", 2) || ' m' END, '')"
)

FIRE_TANK_LABEL_EXPRESSION = "'★ Bâche à incendie (n°' || \"num\" || ')'"


def _enum(*paths):
    """Return the first resolvable enum value among dotted paths rooted at Qgis / QgsPalLayerSettings."""
    roots = {"Qgis": Qgis, "QgsPalLayerSettings": QgsPalLayerSettings}
    for path in paths:
        parts = path.split(".")
        obj = roots.get(parts[0])
        try:
            for p in parts[1:]:
                obj = getattr(obj, p)
            return obj
        except AttributeError:
            continue
    return None


def _mm_unit():
    unit = _enum("Qgis.RenderUnit.Millimeters")  # == 0: never test it for truthiness
    return unit if unit is not None else 0


def _points_unit():
    return _enum("Qgis.RenderUnit.Points")


def charter_font(bold: bool = True) -> QFont:
    """Calibri (Arial fallback when Calibri is not installed)."""
    from qgis.PyQt.QtGui import QFontDatabase
    try:
        families = QFontDatabase.families()  # Qt6: static
    except TypeError:
        families = QFontDatabase().families()  # Qt5: instance method
    family = CHARTER_FONT_FAMILY if CHARTER_FONT_FAMILY in families else CHARTER_FONT_FALLBACK
    font = QFont(family)
    font.setBold(bold)
    return font


def charter_text_format(
    size_pt: float = CHARTER_TEXT_SIZE_PT,
    color: str = CHARTER_TEXT_COLOR,
    buffer_mm: float = CHARTER_BUFFER_MM,
) -> QgsTextFormat:
    """Calibri bold, #141414, white halo 1.2 mm (sizes in points / millimetres)."""
    fmt = QgsTextFormat()
    font = charter_font(bold=True)
    fmt.setFont(font)
    fmt.setNamedStyle("Bold")
    fmt.setSize(size_pt)
    pt = _points_unit()
    if pt is not None:
        fmt.setSizeUnit(pt)
    fmt.setColor(QColor(color))
    buf = QgsTextBufferSettings()
    buf.setEnabled(True)
    buf.setSize(buffer_mm)
    buf.setSizeUnit(_mm_unit())
    buf.setColor(QColor(CHARTER_BUFFER_COLOR))
    fmt.setBuffer(buf)
    return fmt


def charter_callout(width_mm: float = CHARTER_CALLOUT_WIDTH_MM, color: str = CHARTER_CALLOUT_COLOR):
    """SimpleLineCallout 0.35 mm #282828 anchored on the feature exterior (None if unsupported)."""
    try:
        from qgis.core import QgsSimpleLineCallout, QgsLineSymbol, QgsCallout
    except ImportError:
        return None
    callout = QgsSimpleLineCallout()
    callout.setEnabled(True)
    callout.setLineSymbol(QgsLineSymbol.createSimple({
        "line_color": QColor(color).name(),
        "line_width": str(width_mm),
        "line_width_unit": "MM",
        "capstyle": "round",
    }))
    anchor = getattr(getattr(QgsCallout, "AnchorPoint", QgsCallout), "PointOnExterior", None)
    if anchor is not None:
        callout.setAnchorPoint(anchor)
    try:
        callout.setMinimumLength(1.0)
        callout.setMinimumLengthUnit(_mm_unit())
    except Exception:
        pass
    return callout


def charter_label_settings(
    field_or_expression: str,
    is_expression: bool = False,
    geometry: str = "point",
    size_pt: float = CHARTER_TEXT_SIZE_PT,
    color: str = CHARTER_TEXT_COLOR,
    buffer_mm: float = CHARTER_BUFFER_MM,
    distance_mm: float = 3.0,
    callout: bool = True,
) -> QgsPalLayerSettings:
    """Charter label settings (point: around point with offset + callout; line: parallel above)."""
    pal = QgsPalLayerSettings()
    pal.fieldName = field_or_expression
    pal.isExpression = bool(is_expression)
    pal.enabled = True
    pal.setFormat(charter_text_format(size_pt, color, buffer_mm))
    if geometry == "line":
        placement = _enum("Qgis.LabelPlacement.Line", "QgsPalLayerSettings.Line")
    elif geometry == "polygon":
        placement = _enum("Qgis.LabelPlacement.OverPoint", "QgsPalLayerSettings.OverPoint")
    else:
        placement = _enum("Qgis.LabelPlacement.AroundPoint", "QgsPalLayerSettings.AroundPoint")
    if placement is not None:
        pal.placement = placement
    pal.dist = distance_mm
    mm = _mm_unit()
    try:
        pal.distUnits = mm
    except Exception:
        pass
    if callout:
        co = charter_callout()
        if co is not None:
            pal.setCallout(co)
    return pal


def apply_charter_labels(
    layer: QgsVectorLayer,
    field_or_expression: str,
    is_expression: bool = False,
    **kwargs,
) -> bool:
    """Apply single-rule charter labelling to ``layer``. Returns False if the layer is unusable."""
    if layer is None or not layer.isValid():
        return False
    gtype = int(layer.geometryType()) if hasattr(layer, "geometryType") else 0
    geometry = {0: "point", 1: "line", 2: "polygon"}.get(gtype, "point")
    kwargs.setdefault("geometry", geometry)
    pal = charter_label_settings(field_or_expression, is_expression, **kwargs)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(pal))
    layer.setLabelsEnabled(True)
    layer.triggerRepaint()
    return True


def _first_field(layer: QgsVectorLayer, *names) -> Optional[str]:
    lower = {f.name().lower(): f.name() for f in layer.fields()}
    for n in names:
        if n.lower() in lower:
            return lower[n.lower()]
    return None


def canalisation_label_expression(layer: Optional[QgsVectorLayer] = None) -> str:
    """
    Charter pipe expression; field names are adapted when the layer uses another schema
    (diam_mm / longueur_m ...) so the label never evaluates to an error.
    """
    if layer is None:
        return CANALISATION_LABEL_EXPRESSION
    diam = _first_field(layer, "diametre", "diam_mm", "diameter")
    if diam and not layer.fields().field(diam).isNumeric():
        # Text diameters often already read 'Ø 300 mm': prefer a numeric column if any.
        diam = _first_field(layer, "diam_mm", "diameter_mm") or diam
        if not layer.fields().field(diam).isNumeric():
            return (f"coalesce(\"{diam}\" || ' — ', '') || coalesce(\"{_first_field(layer, 'materiau', 'material') or diam}\", '')"
                    + (f" || coalesce(' (' || round(\"{_first_field(layer, 'longcana', 'longueur_m', 'longueur', 'length_m')}\", 1) || ' m)', '')"
                       if _first_field(layer, 'longcana', 'longueur_m', 'longueur', 'length_m') else ""))
    mat = _first_field(layer, "materiau", "material")
    length = _first_field(layer, "longcana", "longueur_m", "longueur", "length_m")
    d = f"coalesce('Ø ' || \"{diam}\" || ' mm — ', '')" if diam else "''"
    m = f"coalesce(\"{mat}\", '')" if mat else "''"
    ln = f"round(\"{length}\", 1)" if length else "round($length, 1)"
    return f"{d} || {m} || coalesce(' (' || {ln} || ' m)', '')"


def ouvrage_label_expression(layer: Optional[QgsVectorLayer] = None) -> str:
    """Charter structure expression, adapted to the layer schema when it is not OUVRASS_P_EP."""
    if layer is None or _first_field(layer, "fnouvass") and _first_field(layer, "num"):
        return OUVRAGE_LABEL_EXPRESSION
    typ = _first_field(layer, "type_ouvrage", "type", "designation")
    num = _first_field(layer, "num", "code_ouv", "id_sig", "id")
    ztn = _first_field(layer, "ztn", "z_tampon", "z_tn")
    prof = _first_field(layer, "profondeur", "prof")
    line1 = (f"coalesce(\"{typ}\", 'Ouvrage')" if typ else "'Ouvrage'") + (
        f" || coalesce(' ' || \"{num}\", '')" if num else "")
    parts = []
    if ztn:
        parts.append(f"'ZTN: ' || round(\"{ztn}\", 2) || ' m'")
    if prof:
        parts.append(f"'Prof: ' || round(\"{prof}\", 2) || ' m'")
    if not parts:
        return line1
    if len(parts) == 2:
        line2 = (f"CASE WHEN \"{ztn}\" IS NOT NULL AND \"{prof}\" IS NOT NULL THEN {parts[0]} || ' — ' || {parts[1]} "
                 f"WHEN \"{ztn}\" IS NOT NULL THEN {parts[0]} WHEN \"{prof}\" IS NOT NULL THEN {parts[1]} END")
    else:
        line2 = parts[0]
    return f"{line1} || coalesce('\\n' || {line2}, '')"


def apply_canalisation_labels(layer: QgsVectorLayer) -> bool:
    """AGENTS.md §2 pipe label: Ø diameter / material / length, with callout."""
    if layer is None or not layer.isValid():
        return False
    return apply_charter_labels(layer, canalisation_label_expression(layer), True, geometry="line")


def apply_ouvrage_labels(layer: QgsVectorLayer, fire_tank_filter: Optional[str] = None) -> bool:
    """
    AGENTS.md §2 structure labels (2 lines, NULL parts hidden). When ``fire_tank_filter``
    is given (e.g. '"num" = 5045'), a rule-based labelling renders the fire tank in red
    9 pt bold with a star and a 1.5 mm halo.
    """
    if layer is None or not layer.isValid():
        return False
    expr = ouvrage_label_expression(layer)
    if not fire_tank_filter:
        return apply_charter_labels(layer, expr, True, geometry="point")
    from qgis.core import QgsRuleBasedLabeling
    root = QgsRuleBasedLabeling.Rule(None)
    tank = QgsRuleBasedLabeling.Rule(charter_label_settings(
        FIRE_TANK_LABEL_EXPRESSION, True, "point",
        size_pt=FIRE_TANK_SIZE_PT, color=FIRE_TANK_COLOR, buffer_mm=FIRE_TANK_BUFFER_MM,
    ))
    tank.setFilterExpression(fire_tank_filter)
    tank.setDescription("Bâche à incendie")
    root.appendChild(tank)
    other = QgsRuleBasedLabeling.Rule(charter_label_settings(expr, True, "point"))
    other.setIsElse(True)
    other.setDescription("Ouvrages EP")
    root.appendChild(other)
    layer.setLabeling(QgsRuleBasedLabeling(root))
    layer.setLabelsEnabled(True)
    layer.triggerRepaint()
    return True


def apply_cad_text_charter_format(pal: QgsPalLayerSettings, map_unit_size: float = 0.70) -> QgsPalLayerSettings:
    """
    Charter typography (Calibri bold, #141414, white halo) for CAD text replicas whose
    size stays in map units (the drawing's own text heights). The halo is kept
    proportional (map units) so small CAD texts are not drowned in a 1.2 mm halo.
    """
    fmt = QgsTextFormat()
    fmt.setFont(charter_font(bold=True))
    fmt.setNamedStyle("Bold")
    map_units = _enum("Qgis.RenderUnit.MapUnits")
    if map_units is not None:
        fmt.setSizeUnit(map_units)
    fmt.setSize(map_unit_size)
    fmt.setColor(QColor(CHARTER_TEXT_COLOR))
    buf = QgsTextBufferSettings()
    buf.setEnabled(True)
    if map_units is not None:
        buf.setSizeUnit(map_units)
    buf.setSize(map_unit_size * 0.18)
    buf.setColor(QColor(CHARTER_BUFFER_COLOR))
    fmt.setBuffer(buf)
    pal.setFormat(fmt)
    return pal


__all__ = [
    "CHARTER_FONT_FAMILY", "CHARTER_TEXT_SIZE_PT", "CHARTER_TEXT_COLOR", "CHARTER_BUFFER_MM",
    "CHARTER_CALLOUT_WIDTH_MM", "CHARTER_CALLOUT_COLOR",
    "CANALISATION_LABEL_EXPRESSION", "OUVRAGE_LABEL_EXPRESSION", "FIRE_TANK_LABEL_EXPRESSION",
    "canalisation_label_expression", "ouvrage_label_expression",
    "charter_font", "charter_text_format", "charter_callout", "charter_label_settings",
    "apply_charter_labels", "apply_canalisation_labels", "apply_ouvrage_labels",
    "apply_cad_text_charter_format",
]
