# -*- coding: utf-8 -*-
"""
Properties palette (AutoCAD PROPERTIES / Ctrl+1) & Layer Properties Manager for QGIS CAD Suite.

Properties palette (``CadPropertiesDock``)
- Top selection combo (``Aucune sélection`` / ``Polyligne (1)`` / ``Tout (4)``) + Quick Select / clear.
- Categorized tree: Général (colour / linetype / lineweight swatches), Géométrie,
  Propriétés CAO, Attributs SIG, Vue, Style de tracé.
- Editing goes through the layer edit buffer inside one ``beginEditCommand`` /
  ``endEditCommand`` block (so Ctrl+Z / the QGIS undo stack revert it), is applied
  to every selected feature (AutoCAD behaviour), converts the value to the field
  type and refuses locked (read-only) layers, expression and join fields.

Layer Properties Manager (``CadLayerManagerPanel``)
- Live, bidirectional view of the QGIS layer tree: Nom (geometry icon, current ✓,
  edit state ✎, CRS warning ⚠), On, Gel, Verr, Couleur, Type de ligne, Épaisseur.
- On  = layer-tree visibility; Gel = hidden + not identifiable (stored in the
  layer custom property ``qgis_cad_suite/frozen``, saved with the project);
  Verr = ``QgsVectorLayer.setReadOnly``; colour / linetype / lineweight edit the
  layer symbol (single-symbol renderers).
- Never an empty void: default CAD layer "0" + an empty-state card with
  "Nouveau calque" / "Importer DWG/DXF" when the project has no layer.
- Every colour comes from ``cad_theme`` tokens (Dark + Light).
"""

import math
from typing import List, Optional

from qgis.core import QgsFeature, QgsMapLayer, QgsProject, QgsVectorLayer

from ..compat import (
    QApplication,
    QBrush,
    QColor,
    QComboBox,
    QDockWidget,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QIcon,
    QLabel,
    QLineEdit,
    QMenu,
    QPainter,
    QPen,
    QPixmap,
    QPoint,
    QPushButton,
    QSize,
    QStackedWidget,
    QTimer,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    Qt,
    QtCore,
    QtWidgets,
    is_deleted,
    pyqtSignal,
    qenum,
    safe_disconnect,
    tr,
)
from .cad_floating_cli import _exec_menu, _popup_qss, _theme_tokens
from .cad_icons import CadIconFactory

_CAD_FIELDS = ("Layer", "Color", "Linetype", "Lineweight", "Elevation", "Cad_Type", "Entity_Type", "Text")
_STYLE_FIELDS = ("Color", "Linetype", "Lineweight")
_FIELD_ROLE = qenum(Qt, "ItemDataRole", "UserRole")
_LAYER_ID_ROLE = qenum(Qt, "ItemDataRole", "UserRole") + 1
_FROZEN_KEY = "qgis_cad_suite/frozen"

# Standard AutoCAD Color Index (ACI) quick map — drawing data colours, not UI chrome.
_ACI_COLORS = {
    "1": "#EF4444",    # Red
    "2": "#EAB308",    # Yellow
    "3": "#22C55E",    # Green
    "4": "#06B6D4",    # Cyan
    "5": "#3B82F6",    # Blue
    "6": "#D946EF",    # Magenta
    "7": "#FFFFFF",    # White/Black
    "8": "#6B7280",    # Dark Grey
    "9": "#CBD5E1",    # Light Grey
    "RED": "#EF4444",
    "ROUGE": "#EF4444",
    "YELLOW": "#EAB308",
    "JAUNE": "#EAB308",
    "GREEN": "#22C55E",
    "VERT": "#22C55E",
    "CYAN": "#06B6D4",
    "BLUE": "#3B82F6",
    "BLEU": "#3B82F6",
    "MAGENTA": "#D946EF",
    "WHITE": "#FFFFFF",
    "BLANC": "#FFFFFF",
    "BLACK": "#1A222D",
    "NOIR": "#1A222D",
}
_ACI_MENU = (
    ("1", "Rouge"), ("2", "Jaune"), ("3", "Vert"), ("4", "Cyan"),
    ("5", "Bleu"), ("6", "Magenta"), ("7", "Blanc / Noir"), ("8", "Gris foncé"), ("9", "Gris clair"),
)
# (stored value, French label, Qt pen style)
_LINETYPES = (
    ("Continuous", "Continu", "SolidLine"),
    ("DASHED", "Tirets", "DashLine"),
    ("HIDDEN", "Caché", "DashLine"),
    ("CENTER", "Axe", "DashDotLine"),
    ("DASHDOT", "Tiret-point", "DashDotLine"),
    ("DOT", "Pointillés", "DotLine"),
    ("PHANTOM", "Fantôme", "DashDotDotLine"),
)
_LINEWEIGHTS = ("0.00", "0.05", "0.09", "0.13", "0.15", "0.18", "0.20", "0.25", "0.30",
                "0.35", "0.40", "0.50", "0.53", "0.60", "0.70", "0.80", "1.00", "1.40", "2.00")


def _tok(cad_dark: bool) -> dict:
    return _theme_tokens(bool(cad_dark))


def _pixmap(w: int, h: int) -> QPixmap:
    """Transparent 2x pixmap (crisp on high-DPI screens)."""
    pm = QPixmap(w * 2, h * 2)
    pm.setDevicePixelRatio(2.0)
    pm.fill(qenum(Qt, "GlobalColor", "transparent"))
    return pm


def _antialias(p: QPainter):
    try:
        p.setRenderHint(qenum(QPainter, "RenderHint", "Antialiasing"))
    except Exception:
        pass


def _layer_symbol(layer):
    try:
        rend = layer.renderer()
        if rend is not None and hasattr(rend, "symbol") and rend.symbol() is not None:
            return rend.symbol()
    except Exception:
        pass
    return None


def _resolve_color(val, cad_dark: bool = True, layer: Optional[QgsMapLayer] = None) -> QColor:
    """Resolve an AutoCAD color string, ACI index, hex, or QGIS layer color to QColor."""
    t = _tok(cad_dark)
    s = ("" if val is None else str(val)).strip()
    low = s.lower()
    if low in ("", "ducalque", "bylayer", "byblock", "dubloc", "null"):
        sym = _layer_symbol(layer) if isinstance(layer, QgsVectorLayer) else None
        if sym is not None:
            c = sym.color()
            if c is not None and c.isValid():
                return c
        return QColor(t["text"])
    up = s.upper()
    if up in _ACI_COLORS:
        if up in ("7", "WHITE", "BLANC", "BLACK", "NOIR"):
            return QColor(t["text"])   # ACI 7 is white on dark, black on light
        return QColor(_ACI_COLORS[up])
    c = QColor(s)
    if c.isValid():
        return c
    return QColor(t["text"])


def _make_color_swatch_icon(val, cad_dark: bool = True, layer: Optional[QgsMapLayer] = None) -> QIcon:
    """Crisp 11x11 bordered AutoCAD color swatch icon."""
    return _swatch_icon_for(_resolve_color(val, cad_dark=cad_dark, layer=layer), cad_dark)


def _swatch_icon_for(col: QColor, cad_dark: bool = True) -> QIcon:
    pm = _pixmap(14, 12)
    p = QPainter(pm)
    p.fillRect(QtCore.QRectF(1.5, 0.5, 11, 11), col)
    p.setPen(QPen(QColor(_tok(cad_dark)["border_strong"]), 1))
    p.drawRect(QtCore.QRectF(1.5, 0.5, 11, 11))
    p.end()
    return QIcon(pm)


def _linetype_pen_style(val) -> str:
    s = ("" if val is None else str(val)).strip().upper()
    if any(k in s for k in ("DASHDOT", "TIRET-POINT")):
        return "DashDotLine"
    if any(k in s for k in ("CENTER", "AXE")):
        return "DashDotLine"
    if "PHANTOM" in s or "FANT" in s:
        return "DashDotDotLine"
    if any(k in s for k in ("DASH", "TIRET", "HIDDEN", "CACH")):
        return "DashLine"
    if any(k in s for k in ("DOT", "POINT")):
        return "DotLine"
    return "SolidLine"


def _make_linetype_swatch_icon(val, cad_dark: bool = True) -> QIcon:
    """Crisp 24x12 linetype dash pattern preview icon."""
    pm = _pixmap(24, 12)
    p = QPainter(pm)
    pen = QPen(QColor(_tok(cad_dark)["text"]), 1.4)
    pen.setStyle(qenum(Qt, "PenStyle", _linetype_pen_style(val)))
    p.setPen(pen)
    p.drawLine(QtCore.QPointF(1, 6), QtCore.QPointF(23, 6))
    p.end()
    return QIcon(pm)


def _lineweight_px(val) -> float:
    s = ("" if val is None else str(val)).strip().lower().replace("mm", "").strip()
    try:
        mm = float(s.replace(",", "."))
        return max(0.8, min(5.0, 0.8 + mm * 3.0))
    except Exception:
        return 1.6


def _make_lineweight_swatch_icon(val, cad_dark: bool = True) -> QIcon:
    """Crisp 24x12 lineweight stroke thickness preview icon."""
    pm = _pixmap(24, 12)
    p = QPainter(pm)
    pen = QPen(QColor(_tok(cad_dark)["text"]), _lineweight_px(val))
    pen.setCapStyle(qenum(Qt, "PenCapStyle", "FlatCap"))
    p.setPen(pen)
    p.drawLine(QtCore.QPointF(1, 6), QtCore.QPointF(23, 6))
    p.end()
    return QIcon(pm)


def _state_icon(kind: str, on: bool, cad_dark: bool = True) -> QIcon:
    """
    14x14 vector glyphs for the layer table: bulb (On), sun / snowflake (Gel),
    open / closed padlock (Verr). Colours from theme tokens.
    """
    t = _tok(cad_dark)
    pm = _pixmap(14, 14)
    p = QPainter(pm)
    _antialias(p)
    if kind == "on":
        col = QColor(t["warn"]) if on else QColor(t["disabled"])
        p.setPen(QPen(col, 1.2))
        p.setBrush(col if on else QBrush())
        p.drawEllipse(QtCore.QRectF(3.5, 1.5, 7, 7))
        p.setBrush(QBrush())
        p.drawLine(QtCore.QPointF(5.5, 10.5), QtCore.QPointF(8.5, 10.5))
        p.drawLine(QtCore.QPointF(5.5, 12.5), QtCore.QPointF(8.5, 12.5))
    elif kind == "freeze":
        if on:   # frozen: snowflake
            col = QColor(t["cli_keyword"])
            p.setPen(QPen(col, 1.3))
            c = QtCore.QPointF(7, 7)
            for ang in (90, 30, 150):
                r = math.radians(ang)
                dx, dy = 5.5 * math.cos(r), 5.5 * math.sin(r)
                p.drawLine(QtCore.QPointF(c.x() - dx, c.y() - dy), QtCore.QPointF(c.x() + dx, c.y() + dy))
        else:    # thawed: sun
            col = QColor(t["warn"])
            p.setPen(QPen(col, 1.2))
            p.setBrush(col)
            p.drawEllipse(QtCore.QRectF(4.5, 4.5, 5, 5))
            for k in range(8):
                r = math.radians(k * 45)
                p.drawLine(QtCore.QPointF(7 + 4.2 * math.cos(r), 7 + 4.2 * math.sin(r)),
                           QtCore.QPointF(7 + 6.0 * math.cos(r), 7 + 6.0 * math.sin(r)))
    elif kind == "lock":
        col = QColor(t["text"] if on else t["dim"])
        p.setPen(QPen(col, 1.3))
        p.setBrush(QBrush())
        if on:
            p.drawArc(QtCore.QRectF(4, 1.5, 6, 7), 0, 180 * 16)
            p.drawLine(QtCore.QPointF(4, 5), QtCore.QPointF(4, 7))
            p.drawLine(QtCore.QPointF(10, 5), QtCore.QPointF(10, 7))
        else:
            p.drawArc(QtCore.QRectF(6.5, 0.5, 6, 7), 0, 180 * 16)
            p.drawLine(QtCore.QPointF(12.5, 4), QtCore.QPointF(12.5, 6))
        p.setBrush(col)
        p.drawRoundedRect(QtCore.QRectF(2.5, 6.5, 9, 6.5), 1.2, 1.2)
    p.end()
    return QIcon(pm)


def _geometry_label(layer) -> str:
    try:
        from qgis.core import QgsWkbTypes
        return QgsWkbTypes.geometryDisplayString(layer.geometryType())
    except Exception:
        return ""


def _geom_kind(geom) -> str:
    """'point' | 'line' | 'polygon' | '' using whichever enum this QGIS exposes."""
    try:
        from qgis.core import QgsWkbTypes
        t = geom.type()
        if t == getattr(QgsWkbTypes, "PointGeometry", object()):
            return "point"
        if t == getattr(QgsWkbTypes, "LineGeometry", object()):
            return "line"
        if t == getattr(QgsWkbTypes, "PolygonGeometry", object()):
            return "polygon"
    except Exception:
        pass
    try:
        from qgis.core import Qgis
        t = geom.type()
        return {
            Qgis.GeometryType.Point: "point",
            Qgis.GeometryType.Line: "line",
            Qgis.GeometryType.Polygon: "polygon",
        }.get(t, "")
    except Exception:
        return ""


def _layer_kind(layer) -> str:
    if not isinstance(layer, QgsVectorLayer):
        return ""
    try:
        from qgis.core import QgsWkbTypes
        gt = layer.geometryType()
        for name, kind in (("PointGeometry", "point"), ("LineGeometry", "line"), ("PolygonGeometry", "polygon")):
            if gt == getattr(QgsWkbTypes, name, object()):
                return kind
    except Exception:
        pass
    try:
        from qgis.core import Qgis
        return {
            Qgis.GeometryType.Point: "point",
            Qgis.GeometryType.Line: "line",
            Qgis.GeometryType.Polygon: "polygon",
        }.get(layer.geometryType(), "")
    except Exception:
        return ""


def _layer_icon(layer) -> QIcon:
    """Native QGIS geometry-type icon for a layer (empty icon if unavailable)."""
    try:
        from qgis.core import QgsIconUtils
        return QgsIconUtils.iconForLayer(layer)
    except Exception:
        return QIcon()


def _field_editable(layer: QgsVectorLayer, idx: int) -> bool:
    """True if attribute ``idx`` can be changed through the edit buffer."""
    if layer is None or idx < 0 or layer.readOnly():
        return False
    try:
        from qgis.core import QgsFields, QgsVectorDataProvider
        origin = layer.fields().fieldOrigin(idx)
        if origin in (getattr(QgsFields, "OriginExpression", -1), getattr(QgsFields, "OriginJoin", -1)):
            return False
        caps = layer.dataProvider().capabilities()
        flag = getattr(QgsVectorDataProvider, "ChangeAttributeValues", None)
        if flag is not None and not (caps & flag):
            return False
    except Exception:
        pass
    return True


def _convert_for_field(layer: QgsVectorLayer, idx: int, text):
    """Convert ``text`` to the field type; '' -> NULL. Raises ValueError on mismatch."""
    fld = layer.fields().at(idx)
    if text is None or (isinstance(text, str) and text.strip() == ""):
        return None
    try:
        res = fld.convertCompatible(text)
    except ValueError:
        raise
    except Exception:
        return text
    if isinstance(res, bool) and not isinstance(text, bool):
        # Older bindings return a success flag only.
        if not res:
            raise ValueError(text)
        return text
    return res


class CadPropertiesDock(QDockWidget):
    """Properties dock modeled after AutoCAD 2025 'PROPERTIES' (Ctrl+1)."""

    quick_select_requested = pyqtSignal()
    property_edited = pyqtSignal(object, int, str, object)
    edit_failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(tr("Propriétés"), parent)
        self.setObjectName("CadPropertiesDock")
        self._cad_dark = True
        self._current_layer: Optional[QgsVectorLayer] = None
        self._current_feature: Optional[QgsFeature] = None
        self._selection_count: int = 0
        self._annotation_scale: str = "1:100"
        self._populating = False
        self._setup_ui()

    def _setup_ui(self):
        self.main_widget = QWidget()
        self.main_widget.setObjectName("CadPropMainWidget")
        self.main_layout = QVBoxLayout(self.main_widget)
        self.main_layout.setContentsMargins(4, 4, 4, 4)
        self.main_layout.setSpacing(4)

        # AutoCAD top selection filter bar (Combo + Quick Select + Clear Selection)
        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(3)

        self.combo_selection = QComboBox(self.main_widget)
        self.combo_selection.setObjectName("CadPropFilter")
        self.combo_selection.setFixedHeight(24)
        self.combo_selection.setMinimumWidth(60)
        self.combo_selection.setSizeAdjustPolicy(
            qenum(QComboBox, "SizeAdjustPolicy", "AdjustToMinimumContentsLengthWithIcon"))
        self.combo_selection.addItem(tr("Aucune sélection"))
        filter_row.addWidget(self.combo_selection, 1)

        self.btn_qselect = QToolButton(self.main_widget)
        self.btn_qselect.setObjectName("CadPropAction")
        self.btn_qselect.setFixedSize(24, 24)
        self.btn_qselect.setIconSize(QSize(15, 15))
        self.btn_qselect.setToolTip(tr("Sélection rapide (QSELECT)"))
        self.btn_qselect.clicked.connect(self.quick_select_requested.emit)
        filter_row.addWidget(self.btn_qselect)

        self.btn_clear_sel = QToolButton(self.main_widget)
        self.btn_clear_sel.setObjectName("CadPropAction")
        self.btn_clear_sel.setText("✕")
        self.btn_clear_sel.setFixedSize(24, 24)
        self.btn_clear_sel.setToolTip(tr("Désélectionner tout (Echap)"))
        self.btn_clear_sel.clicked.connect(self._clear_layer_selection)
        filter_row.addWidget(self.btn_clear_sel)
        self.main_layout.addLayout(filter_row)

        # Backward-compatible status/header label
        self.lbl_info = QLabel(tr("Aucune sélection"))
        self.lbl_info.setObjectName("CadPropHeader")
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setMinimumWidth(40)
        self.main_layout.addWidget(self.lbl_info)

        self.tree = QTreeWidget()
        self.tree.setObjectName("CadPropTree")
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels([tr("Propriété"), tr("Valeur")])
        self.tree.setRootIsDecorated(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(12)
        self.tree.setIconSize(QSize(24, 12))
        self.tree.setMinimumWidth(60)
        self.tree.setEditTriggers(qenum(QtWidgets.QAbstractItemView, "EditTrigger", "NoEditTriggers"))
        self.tree.setContextMenuPolicy(qenum(Qt, "ContextMenuPolicy", "CustomContextMenu"))
        self.tree.customContextMenuRequested.connect(self._show_tree_context_menu)
        self.tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.tree.itemChanged.connect(self._on_item_changed)

        header = self.tree.header()
        header.setSectionResizeMode(0, qenum(QHeaderView, "ResizeMode", "Interactive"))
        header.resizeSection(0, 110)
        header.setStretchLastSection(True)
        header.setMinimumSectionSize(40)
        self.main_layout.addWidget(self.tree, 1)
        self.table = self.tree  # backward-compatible alias

        self.setWidget(self.main_widget)
        self.apply_theme(cad_dark=True)
        self.update_from_feature(None, None)

    def set_annotation_scale(self, scale_text: str):
        """Sync the displayed annotation scale when idle."""
        self._annotation_scale = scale_text or "1:100"
        if self._current_feature is None:
            self.update_from_feature(self._current_layer, None, selection_count=0)

    def apply_theme(self, cad_dark: bool = True):
        """Sync dock styling with the AutoCAD 2025 Dark or Light theme (cad_theme tokens only)."""
        self._cad_dark = bool(cad_dark)
        t = _tok(self._cad_dark)
        self.main_widget.setStyleSheet(
            f"QWidget#CadPropMainWidget {{ background: {t['window']}; color: {t['text']}; font-size: 8.5pt; }}"
            f"QComboBox#CadPropFilter {{"
            f" background: {t['panel']}; color: {t['text']}; border: 1px solid {t['border']};"
            f" border-radius: 2px; padding: 1px 6px; font-size: 8.5pt; font-weight: 600;"
            f"}}"
            f"QComboBox#CadPropFilter:hover {{ border-color: {t['accent']}; }}"
            f"QComboBox#CadPropFilter::drop-down {{ border: none; width: 16px; background: transparent; }}"
            f"QComboBox#CadPropFilter QAbstractItemView {{"
            f" background: {t['panel']}; color: {t['text']};"
            f" border: 1px solid {t['border_strong']}; selection-background-color: {t['accent']};"
            f" selection-color: {t['accent_text']};"
            f"}}"
            f"QToolButton#CadPropAction {{"
            f" background: {t['panel']}; color: {t['dim']}; border: 1px solid {t['border']}; border-radius: 2px; padding: 2px;"
            f"}}"
            f"QToolButton#CadPropAction:hover {{ background: {t['hover']}; border-color: {t['accent']}; color: {t['text']}; }}"
            f"QLabel#CadPropHeader {{"
            f" color: {t['dim']}; background: {t['panel_title_bg']}; border: 1px solid {t['border']};"
            f" border-radius: 2px; padding: 3px 6px; font-weight: 600; font-size: 8pt;"
            f"}}"
            f"QTreeWidget#CadPropTree {{"
            f" background: {t['panel']}; alternate-background-color: {t['panel_alt']}; color: {t['text']};"
            f" border: 1px solid {t['border']}; outline: none; font-size: 8.5pt; show-decoration-selected: 1;"
            f"}}"
            f"QTreeWidget#CadPropTree::item {{"
            f" padding: 1px 4px; min-height: 20px; border-bottom: 1px solid {t['row_grid']};"
            f"}}"
            f"QTreeWidget#CadPropTree::item:hover {{ background: {t['hover']}; }}"
            f"QTreeWidget#CadPropTree::item:selected {{ background: {t['accent_soft']}; color: {t['text']}; }}"
            f"QTreeWidget#CadPropTree QLineEdit {{ background: {t['input_bg']}; color: {t['text']};"
            f" border: 1px solid {t['accent']}; padding: 0px 3px; }}"
            f"QTreeWidget#CadPropTree QHeaderView::section {{"
            f" background: {t['panel_title_bg']}; color: {t['dim']}; border: none;"
            f" border-right: 1px solid {t['border']}; border-bottom: 1px solid {t['border']};"
            f" padding: 3px 6px; font-size: 8pt; font-weight: 600;"
            f"}}"
            f"QTreeWidget#CadPropTree QScrollBar:vertical {{ background: {t['base']}; width: 9px; margin: 0px; }}"
            f"QTreeWidget#CadPropTree QScrollBar::handle:vertical {{ background: {t['border_strong']}; min-height: 24px; border-radius: 3px; margin: 2px; }}"
            f"QTreeWidget#CadPropTree QScrollBar::handle:vertical:hover {{ background: {t['accent']}; }}"
            f"QTreeWidget#CadPropTree QScrollBar::add-line:vertical, QTreeWidget#CadPropTree QScrollBar::sub-line:vertical {{ height: 0px; }}"
        )
        try:
            self.btn_qselect.setIcon(CadIconFactory.get_icon("qselect", 16, dark=self._cad_dark))
        except Exception:
            pass
        # Re-render rows (swatches + section colours) for the new theme
        self.update_from_feature(self._current_layer, self._current_feature, selection_count=self._selection_count)

    def _restyle_sections(self):
        t = _tok(self._cad_dark)
        bg = QBrush(QColor(t["panel_title_bg"]))
        fg = QBrush(QColor(t["text"]))
        dim_fg = QBrush(QColor(t["dim"]))
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it is not None:
                it.setBackground(0, bg)
                it.setBackground(1, bg)
                it.setForeground(0, fg)
                it.setForeground(1, fg)
                for j in range(it.childCount()):
                    ch = it.child(j)
                    if ch is not None:
                        ch.setForeground(0, dim_fg)
                        ch.setForeground(1, fg)

    # ------------------------------------------------------------------
    def _section(self, title: str, expanded: bool = True) -> QTreeWidgetItem:
        t = _tok(self._cad_dark)
        item = QTreeWidgetItem([title, ""])
        f = item.font(0)
        f.setBold(True)
        item.setFont(0, f)
        bg = QBrush(QColor(t["panel_title_bg"]))
        fg = QBrush(QColor(t["text"]))
        item.setBackground(0, bg)
        item.setBackground(1, bg)
        item.setForeground(0, fg)
        item.setForeground(1, fg)
        item.setSizeHint(0, QSize(0, 22))
        self.tree.addTopLevelItem(item)
        item.setFirstColumnSpanned(True)
        item.setExpanded(expanded)
        return item

    def _row(
        self,
        parent: QTreeWidgetItem,
        key: str,
        value,
        icon: Optional[QIcon] = None,
        field_name: Optional[str] = None,
    ) -> QTreeWidgetItem:
        t = _tok(self._cad_dark)
        text = "" if value is None else str(value)
        if text in ("NULL", "None"):
            text = ""
        item = QTreeWidgetItem([key, text])
        item.setForeground(0, QBrush(QColor(t["dim"])))
        item.setForeground(1, QBrush(QColor(t["text"])))
        item.setToolTip(0, key)
        item.setToolTip(1, text)
        item.setSizeHint(0, QSize(0, 22))
        if icon is not None and not icon.isNull():
            item.setIcon(1, icon)
        if field_name:
            item.setData(1, _FIELD_ROLE, field_name)
            layer = self._current_layer
            idx = layer.fields().indexOf(str(field_name)) if isinstance(layer, QgsVectorLayer) else -1
            if _field_editable(layer, idx):
                item.setFlags(item.flags() | qenum(Qt, "ItemFlag", "ItemIsEditable"))
                item.setToolTip(1, f"{text}\n" + tr("Double-clic pour modifier (tampon d'édition, Ctrl+Z pour annuler)"))
            else:
                item.setForeground(1, QBrush(QColor(t["dim"])))
                item.setToolTip(1, f"{text}\n" + tr("Lecture seule (calque verrouillé ou champ calculé)"))
        parent.addChild(item)
        return item

    def _clear_layer_selection(self):
        if isinstance(self._current_layer, QgsVectorLayer):
            try:
                self._current_layer.removeSelection()
            except Exception:
                pass
            self.update_from_layer(self._current_layer)

    def _show_tree_context_menu(self, pos: QPoint):
        item = self.tree.itemAt(pos)
        menu = QMenu(self)
        menu.setStyleSheet(_popup_qss(_tok(self._cad_dark)))
        if item is not None and item.parent() is not None:
            key = item.text(0)
            val = item.text(1)
            if item.data(1, _FIELD_ROLE) and item.flags() & qenum(Qt, "ItemFlag", "ItemIsEditable"):
                menu.addAction(tr("Modifier…")).triggered.connect(lambda: self._on_item_double_clicked(item, 1))
            menu.addAction(tr("Copier la valeur")).triggered.connect(lambda: self._copy_text(val))
            menu.addAction(tr("Copier « {0} : {1} »").format(key, val)).triggered.connect(
                lambda: self._copy_text(f"{key}: {val}")
            )
            menu.addSeparator()
        menu.addAction(tr("Tout développer")).triggered.connect(self.tree.expandAll)
        menu.addAction(tr("Tout réduire")).triggered.connect(self.tree.collapseAll)
        _exec_menu(menu, self.tree.viewport().mapToGlobal(pos))

    @staticmethod
    def _copy_text(text: str):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text or "")

    # ------------------------------------------------------------------
    # Editing (edit buffer + undo stack)
    # ------------------------------------------------------------------
    def _on_item_double_clicked(self, item: QTreeWidgetItem, column: int):
        if item is None or item.parent() is None:
            return
        field_name = item.data(1, _FIELD_ROLE)
        if not field_name or not isinstance(self._current_layer, QgsVectorLayer) or self._current_feature is None:
            return
        if not item.flags() & qenum(Qt, "ItemFlag", "ItemIsEditable"):
            self.edit_failed.emit(tr("« {0} » est en lecture seule (calque verrouillé ?).").format(field_name))
            return
        if field_name in _STYLE_FIELDS:
            self._show_style_menu(item, str(field_name))
            return
        self.tree.editItem(item, 1)

    def _show_style_menu(self, item: QTreeWidgetItem, field_name: str):
        """AutoCAD-like pickers for Color / Linetype / Lineweight (with swatches)."""
        menu = QMenu(self)
        menu.setStyleSheet(_popup_qss(_tok(self._cad_dark)))
        layer = self._current_layer
        dark = self._cad_dark
        if field_name == "Color":
            menu.addAction(_make_color_swatch_icon("BYLAYER", dark, layer), tr("DuCalque")).triggered.connect(
                lambda: self._commit_value(field_name, "BYLAYER"))
            menu.addSeparator()
            for aci, label in _ACI_MENU:
                hex_val = _ACI_COLORS[aci]
                menu.addAction(_make_color_swatch_icon(aci, dark), f"{aci} — {tr(label)}").triggered.connect(
                    lambda chk=False, v=hex_val: self._commit_value(field_name, v))
            menu.addSeparator()
            menu.addAction(tr("Autre couleur…")).triggered.connect(lambda: self._pick_custom_color(item))
        elif field_name == "Linetype":
            for value, label, _style in _LINETYPES:
                menu.addAction(_make_linetype_swatch_icon(value, dark), f"{tr(label)} ({value})").triggered.connect(
                    lambda chk=False, v=value: self._commit_value(field_name, v))
        else:
            for value in _LINEWEIGHTS:
                menu.addAction(_make_lineweight_swatch_icon(value, dark), f"{value} mm").triggered.connect(
                    lambda chk=False, v=value: self._commit_value(field_name, v))
        rect = self.tree.visualItemRect(item)
        _exec_menu(menu, self.tree.viewport().mapToGlobal(rect.bottomLeft()))

    def _pick_custom_color(self, item):
        cur = _resolve_color(item.text(1), self._cad_dark, self._current_layer)
        try:
            from qgis.gui import QgsColorDialog
            col = QgsColorDialog.getColor(cur, self, tr("Couleur de l'entité"))
        except Exception:
            col = QtWidgets.QColorDialog.getColor(cur, self, tr("Couleur de l'entité"))
        if col is not None and col.isValid():
            self._commit_value("Color", col.name().upper())

    def _on_item_changed(self, item: QTreeWidgetItem, column: int):
        if self._populating or column != 1 or item is None:
            return
        field_name = item.data(1, _FIELD_ROLE)
        if field_name:
            self._commit_value(str(field_name), item.text(1))

    def _commit_value(self, field_name: str, value_text) -> bool:
        """Write ``value_text`` into every selected feature through the edit buffer (undoable)."""
        layer = self._current_layer
        feat = self._current_feature
        if not isinstance(layer, QgsVectorLayer) or feat is None:
            return False
        idx = layer.fields().indexOf(field_name)
        if not _field_editable(layer, idx):
            self.edit_failed.emit(tr("Impossible de modifier « {0} » : calque verrouillé ou champ en lecture seule.").format(field_name))
            self._refresh_later()
            return False
        try:
            value = _convert_for_field(layer, idx, value_text)
        except ValueError:
            self.edit_failed.emit(tr("Valeur « {0} » incompatible avec le champ « {1} ».").format(value_text, field_name))
            self._refresh_later()
            return False
        fids = []
        try:
            if self._selection_count > 1:
                fids = list(layer.selectedFeatureIds())
        except Exception:
            fids = []
        if not fids:
            fids = [feat.id()]
        if not layer.isEditable() and not layer.startEditing():
            self.edit_failed.emit(tr("Le calque « {0} » ne peut pas passer en édition.").format(layer.name()))
            self._refresh_later()
            return False
        layer.beginEditCommand(tr("Propriétés : {0}").format(field_name))
        ok = True
        try:
            for fid in fids:
                ok = layer.changeAttributeValue(fid, idx, value) and ok
        except Exception:
            ok = False
        if ok:
            layer.endEditCommand()
            layer.triggerRepaint()
            for fid in fids:
                self.property_edited.emit(layer, fid, field_name, value)
        else:
            layer.destroyEditCommand()
            self.edit_failed.emit(tr("La modification de « {0} » a été refusée par le fournisseur.").format(field_name))
        self._refresh_later()
        return ok

    def _refresh_later(self):
        """Re-read the (possibly changed) feature once the editor has closed."""
        QTimer.singleShot(0, self._refresh_current)

    def _refresh_current(self):
        if is_deleted(self):
            return
        layer = self._current_layer
        if isinstance(layer, QgsVectorLayer) and not is_deleted(layer):
            self.update_from_layer(layer)

    # ------------------------------------------------------------------
    def _set_filter_combo(self, label: str, extra_items=None):
        self.combo_selection.blockSignals(True)
        self.combo_selection.clear()
        self.combo_selection.addItem(label)
        for it in extra_items or []:
            if it and it != label:
                self.combo_selection.addItem(it)
        self.combo_selection.setCurrentIndex(0)
        self.combo_selection.blockSignals(False)

    def update_from_layer(self, layer: Optional[QgsVectorLayer]):
        """Convenience: inspect the first selected feature of ``layer``."""
        if not isinstance(layer, QgsVectorLayer) or is_deleted(layer):
            self.update_from_feature(None, None, selection_count=0)
            return
        try:
            count = layer.selectedFeatureCount()
            feats = layer.getSelectedFeatures()
            feat = next(iter(feats), None)
        except Exception:
            count, feat = 0, None
        if feat is None:
            self.update_from_feature(layer, None, selection_count=0)
        else:
            self.update_from_feature(layer, feat, selection_count=count)

    def update_from_feature(
        self,
        layer: Optional[QgsVectorLayer],
        feature: Optional[QgsFeature],
        selection_count: int = 1,
    ):
        """Populate the palette with AutoCAD-categorized General, Geometry, View & GIS details."""
        if layer is not None and is_deleted(layer):
            layer, feature = None, None
        self._populating = True
        try:
            self._populate(layer, feature, selection_count)
        finally:
            self._populating = False

    def _populate(self, layer, feature, selection_count):
        self._current_layer = layer
        self._current_feature = feature
        self._selection_count = selection_count if feature is not None else 0
        self.tree.clear()

        if not layer:
            self._set_filter_combo(tr("Aucune sélection"))
            self.lbl_info.setText(tr("Aucune sélection"))
            general = self._section(tr("Général"))
            self._row(general, tr("Couleur"), tr("DuCalque"), icon=_make_color_swatch_icon("DuCalque", self._cad_dark))
            self._row(general, tr("Calque"), "0")
            self._row(
                general,
                tr("Type de ligne"),
                tr("DuCalque"),
                icon=_make_linetype_swatch_icon("Continuous", self._cad_dark),
            )
            self._row(general, tr("Échelle type ligne"), "1.0000")
            self._row(
                general,
                tr("Épaisseur"),
                tr("DuCalque"),
                icon=_make_lineweight_swatch_icon("0.25", self._cad_dark),
            )
            self._row(general, tr("Transparence"), tr("DuCalque"))

            view_sec = self._section(tr("Vue"))
            self._row(view_sec, tr("Style visuel"), tr("Filaire 2D"))
            self._row(view_sec, tr("Espace"), tr("Objet (Model)"))
            self._row(view_sec, tr("Échelle d'annotation"), self._annotation_scale)

            plot_sec = self._section(tr("Style de tracé"), expanded=False)
            self._row(plot_sec, tr("Table de tracé"), tr("Aucun"))
            self._row(plot_sec, tr("Style de tracé"), tr("DuCalque"))
            return

        sym = _layer_symbol(layer)
        lay_lw = ""
        lay_lt = "Continuous"
        try:
            if sym is not None and _layer_kind(layer) == "line":
                lay_lw = f"{sym.width():.2f}"
            sl = sym.symbolLayer(0) if sym is not None and sym.symbolLayerCount() else None
            if sl is not None and hasattr(sl, "penStyle"):
                lay_lt = _pen_style_to_linetype(sl.penStyle())
        except Exception:
            pass

        if not feature:
            self._set_filter_combo(tr("Aucune sélection"), [tr("Calque : {0}").format(layer.name())])
            self.lbl_info.setText(tr("{0} — aucune sélection").format(layer.name()))
            general = self._section(tr("Général"))
            self._row(
                general,
                tr("Couleur"),
                tr("DuCalque"),
                icon=_make_color_swatch_icon("DuCalque", self._cad_dark, layer=layer),
            )
            self._row(general, tr("Calque"), layer.name())
            self._row(
                general,
                tr("Type de ligne"),
                tr("DuCalque"),
                icon=_make_linetype_swatch_icon(lay_lt, self._cad_dark),
            )
            self._row(
                general,
                tr("Épaisseur"),
                tr("DuCalque") + (f" ({lay_lw} mm)" if lay_lw else ""),
                icon=_make_lineweight_swatch_icon(lay_lw or "0.25", self._cad_dark),
            )
            self._row(general, tr("Transparence"), tr("DuCalque"))

            layer_sec = self._section(tr("Calque actif"))
            self._row(layer_sec, tr("Géométrie"), _geometry_label(layer))
            self._row(layer_sec, tr("SCR"), layer.crs().authid())
            self._row(layer_sec, tr("Entités"), layer.featureCount())
            self._row(layer_sec, tr("Édition"), tr("Oui") if layer.isEditable() else tr("Non"))
            self._row(layer_sec, tr("Verrouillé"), tr("Oui") if layer.readOnly() else tr("Non"))

            view_sec = self._section(tr("Vue"), expanded=False)
            self._row(view_sec, tr("Style visuel"), tr("Filaire 2D"))
            self._row(view_sec, tr("Espace"), tr("Objet (Model)"))
            self._row(view_sec, tr("Échelle d'annotation"), self._annotation_scale)
            return

        geom = feature.geometry()
        kind = _geom_kind(geom) if geom is not None and not geom.isNull() else ""
        gtype = {"point": tr("Point"), "line": tr("Polyligne"), "polygon": tr("Polygone")}.get(kind, tr("Entité"))
        combo_label = (
            tr("Tout ({0})").format(selection_count)
            if selection_count and selection_count > 1
            else f"{gtype} (1)"
        )
        self._set_filter_combo(combo_label, [f"{gtype} ({max(1, selection_count)})"])

        header = f"{gtype} ({layer.name()} · ID {feature.id()})"
        if selection_count and selection_count > 1:
            header += "  " + tr("[{0} sélectionnées — les modifications s'appliquent à toutes]").format(selection_count)
        if layer.readOnly():
            header += "  🔒"
        self.lbl_info.setText(header)

        names = [f.name() for f in layer.fields()]

        def _val(name, default):
            if name in names and feature[name] not in (None, "", "NULL"):
                return feature[name]
            return default

        col_val = _val("Color", tr("DuCalque"))
        lay_val = _val("Layer", layer.name())
        lt_val = _val("Linetype", tr("DuCalque"))
        lw_val = _val("Lineweight", tr("DuCalque"))

        general = self._section(tr("Général"))
        self._row(
            general,
            tr("Couleur"),
            col_val,
            icon=_make_color_swatch_icon(col_val, self._cad_dark, layer=layer),
            field_name="Color" if "Color" in names else None,
        )
        self._row(general, tr("Calque"), lay_val, field_name="Layer" if "Layer" in names else None)
        self._row(
            general,
            tr("Type de ligne"),
            lt_val,
            icon=_make_linetype_swatch_icon(lt_val if "Linetype" in names else lay_lt, self._cad_dark),
            field_name="Linetype" if "Linetype" in names else None,
        )
        self._row(general, tr("Échelle type ligne"), "1.0000")
        self._row(
            general,
            tr("Épaisseur"),
            lw_val,
            icon=_make_lineweight_swatch_icon(lw_val if "Lineweight" in names else (lay_lw or "0.25"), self._cad_dark),
            field_name="Lineweight" if "Lineweight" in names else None,
        )
        self._row(general, tr("Transparence"), tr("DuCalque"))
        self._row(general, tr("ID entité"), feature.id())
        self._row(general, tr("SCR"), layer.crs().authid())

        units = ""
        try:
            from qgis.core import QgsUnitTypes
            units = QgsUnitTypes.toAbbreviatedString(layer.crs().mapUnits())
        except Exception:
            pass

        if kind:
            gsec = self._section(tr("Géométrie"))
            if kind == "line":
                try:
                    verts = list(geom.vertices())
                    if verts:
                        p0, p1 = verts[0], verts[-1]
                        dx, dy = p1.x() - p0.x(), p1.y() - p0.y()
                        self._row(gsec, tr("Départ X"), f"{p0.x():.3f}")
                        self._row(gsec, tr("Départ Y"), f"{p0.y():.3f}")
                        self._row(gsec, tr("Fin X"), f"{p1.x():.3f}")
                        self._row(gsec, tr("Fin Y"), f"{p1.y():.3f}")
                        self._row(gsec, tr("Delta X"), f"{dx:.3f}")
                        self._row(gsec, tr("Delta Y"), f"{dy:.3f}")
                        if len(verts) == 2:
                            ang = math.degrees(math.atan2(dy, dx)) % 360.0
                            self._row(gsec, tr("Angle"), f"{ang:.2f}°")
                        closed = len(verts) >= 3 and math.hypot(dx, dy) < 1e-6
                        self._row(gsec, tr("Fermée"), tr("Oui") if closed else tr("Non"))
                except Exception:
                    pass
                self._row(gsec, tr("Longueur"), f"{geom.length():.3f} {units}".strip())
            elif kind == "polygon":
                try:
                    c = geom.centroid().asPoint()
                    self._row(gsec, tr("Centre X"), f"{c.x():.3f}")
                    self._row(gsec, tr("Centre Y"), f"{c.y():.3f}")
                except Exception:
                    pass
                self._row(gsec, tr("Aire"), f"{geom.area():.3f} {units}²".strip() if units else f"{geom.area():.3f}")
                self._row(gsec, tr("Périmètre"), f"{geom.length():.3f} {units}".strip())
                try:
                    bb = geom.boundingBox()
                    self._row(gsec, tr("Largeur"), f"{bb.width():.3f} {units}".strip())
                    self._row(gsec, tr("Hauteur"), f"{bb.height():.3f} {units}".strip())
                except Exception:
                    pass
            elif kind == "point":
                pt = geom.asPoint() if not geom.isMultipart() else None
                if pt is not None:
                    self._row(gsec, tr("Position X"), f"{pt.x():.3f}")
                    self._row(gsec, tr("Position Y"), f"{pt.y():.3f}")
                    try:
                        v = next(iter(geom.vertices()), None)
                        if v is not None and hasattr(v, "z") and not math.isnan(v.z()):
                            self._row(gsec, tr("Position Z"), f"{v.z():.3f}")
                    except Exception:
                        pass
            try:
                vcount = sum(1 for _ in geom.vertices())
                self._row(gsec, tr("Sommets"), vcount)
            except Exception:
                pass
            try:
                parts = len(geom.asGeometryCollection()) if geom.isMultipart() else 1
                self._row(gsec, tr("Parties"), parts)
            except Exception:
                pass

        cad_extra = [n for n in _CAD_FIELDS if n in names and n not in ("Layer", "Color", "Linetype", "Lineweight")]
        if cad_extra:
            csec = self._section(tr("Propriétés CAO"))
            for n in cad_extra:
                self._row(csec, n, feature[n], field_name=n)

        gis_attrs = [n for n in names if n not in _CAD_FIELDS]
        if gis_attrs:
            asec = self._section(tr("Attributs SIG"))
            for n in gis_attrs:
                try:
                    idx = layer.fields().indexOf(n)
                    alias = layer.attributeDisplayName(idx) if idx >= 0 else n
                    self._row(asec, alias or n, feature[n], field_name=n)
                except Exception:
                    pass


def _pen_style_to_linetype(style) -> str:
    for value, _label, qt_name in _LINETYPES:
        try:
            if style == qenum(Qt, "PenStyle", qt_name):
                return value
        except Exception:
            pass
    return "Continuous"


# ----------------------------------------------------------------------
# Layer Properties Manager
# ----------------------------------------------------------------------
_COL_NAME, _COL_ON, _COL_FREEZE, _COL_LOCK, _COL_COLOR, _COL_LTYPE, _COL_LWEIGHT = range(7)


def is_layer_frozen(layer) -> bool:
    try:
        return str(layer.customProperty(_FROZEN_KEY, "0")).lower() in ("1", "true")
    except Exception:
        return False


def set_layer_frozen(project: QgsProject, layer, frozen: bool):
    """AutoCAD FREEZE in GIS terms: hidden + not identifiable; THAW restores both."""
    node = project.layerTreeRoot().findLayer(layer.id()) if project is not None else None
    try:
        from qgis.core import QgsMapLayer as _ML
        ident = getattr(_ML, "Identifiable", None)
        if ident is not None:
            flags = layer.flags()
            if frozen:
                layer.setCustomProperty("qgis_cad_suite/frozen_was_identifiable", bool(flags & ident))
                layer.setFlags(flags & ~ident)
            elif str(layer.customProperty("qgis_cad_suite/frozen_was_identifiable", "true")).lower() in ("1", "true"):
                layer.setFlags(flags | ident)
    except Exception:
        pass
    layer.setCustomProperty(_FROZEN_KEY, "1" if frozen else "0")
    if node is not None:
        if frozen:
            node.setCustomProperty("qgis_cad_suite/visible_before_freeze", bool(node.itemVisibilityChecked()))
            node.setItemVisibilityChecked(False)
        else:
            was = node.customProperty("qgis_cad_suite/visible_before_freeze", True)
            node.setItemVisibilityChecked(str(was).lower() not in ("0", "false"))


class CadLayerManagerPanel(QWidget):
    """
    AutoCAD 2025 Layer Properties Manager bound live to the QGIS layer tree.

    Never renders an empty void: with 0 QGIS layers it shows the default CAD
    layer "0" plus an empty-state card (new layer / import DWG-DXF).
    """

    layer_activated = pyqtSignal(object)
    new_layer_requested = pyqtSignal()
    delete_layer_requested = pyqtSignal(object)
    import_requested = pyqtSignal()
    gis_view_toggled = pyqtSignal(bool)
    message = pyqtSignal(str)

    def __init__(self, project: Optional[QgsProject] = None, parent=None):
        super().__init__(parent)
        self.setObjectName("CadLayerManagerPanel")
        self._project = project or QgsProject.instance()
        self._cad_dark = True
        self._active_layer_id: Optional[str] = None
        self._conns: List[tuple] = []
        self._layer_conns: List[tuple] = []
        self._torn_down = False
        self._gis_view: Optional[QWidget] = None
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(30)
        self._refresh_timer.timeout.connect(self.refresh_layers)
        self._setup_ui()
        self._connect_project()
        self.apply_theme(cad_dark=True)

    # -- construction --------------------------------------------------
    def _mini_button(self, tip: str, slot, obj="CadLayerBtn", checkable=False) -> QToolButton:
        b = QToolButton(self.toolbar)
        b.setObjectName(obj)
        b.setFixedSize(24, 22)
        b.setIconSize(QSize(15, 15))
        b.setToolTip(tip)
        b.setCheckable(checkable)
        b.clicked.connect(slot)
        self._tb_layout.addWidget(b)
        return b

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Compact 24px mini-toolbar: + Nouveau · × Supprimer · ✓ Courant · filter · SIG
        self.toolbar = QFrame(self)
        self.toolbar.setObjectName("CadLayerMiniToolbar")
        self.toolbar.setFixedHeight(28)
        self._tb_layout = QHBoxLayout(self.toolbar)
        self._tb_layout.setContentsMargins(3, 3, 3, 3)
        self._tb_layout.setSpacing(2)
        self.btn_new = self._mini_button(tr("Nouveau calque CAO"), self.new_layer_requested.emit)
        self.btn_delete = self._mini_button(tr("Supprimer le calque sélectionné"), self._delete_selected)
        self.btn_current = self._mini_button(tr("Définir comme calque courant (cible de dessin)"), self._activate_selected)
        # kept for API compatibility (freeze / lock act on the selected row)
        self.btn_freeze = self._mini_button(tr("Geler / Libérer le calque sélectionné"), self._toggle_selected_freeze)
        self.btn_lock = self._mini_button(tr("Verrouiller / Déverrouiller le calque sélectionné"), self._toggle_selected_lock)

        self.filter_edit = QLineEdit(self.toolbar)
        self.filter_edit.setObjectName("CadLayerFilter")
        self.filter_edit.setFixedHeight(22)
        self.filter_edit.setMinimumWidth(30)
        self.filter_edit.setPlaceholderText(tr("Filtre"))
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self.schedule_refresh)
        self._tb_layout.addWidget(self.filter_edit, 1)

        self.btn_gis = self._mini_button(
            tr("Afficher l'arbre des couches QGIS natif (ordre, groupes, légende)"),
            self._on_gis_toggled, obj="CadLayerToggle", checkable=True)
        self.btn_gis.setText(tr("SIG"))
        self.btn_gis.setFixedSize(30, 22)
        layout.addWidget(self.toolbar)

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("CadLayerViewStack")

        page = QWidget(self.stack)
        page.setObjectName("CadLayerPage")
        page_lay = QVBoxLayout(page)
        page_lay.setContentsMargins(0, 0, 0, 0)
        page_lay.setSpacing(0)
        self._page_layout = page_lay

        self.tree = QTreeWidget(page)
        self.tree.setObjectName("CadLayerTree")
        self.tree.setColumnCount(7)
        self.tree.setHeaderLabels([tr("Nom"), "", "", "", "", "", ""])
        header_tips = (tr("Nom du calque"), tr("Activé (visibilité)"), tr("Gelé (masqué et non interrogeable)"),
                       tr("Verrouillé (lecture seule)"), tr("Couleur"), tr("Type de ligne"), tr("Épaisseur de ligne"))
        hitem = self.tree.headerItem()
        for col, tip in enumerate(header_tips):
            hitem.setToolTip(col, tip)
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setIconSize(QSize(14, 14))
        self.tree.setMouseTracking(True)
        self.tree.setMinimumWidth(60)
        self.tree.setHorizontalScrollBarPolicy(qenum(Qt, "ScrollBarPolicy", "ScrollBarAsNeeded"))
        self.tree.itemClicked.connect(self._on_item_clicked)
        self.tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.tree.setContextMenuPolicy(qenum(Qt, "ContextMenuPolicy", "CustomContextMenu"))
        self.tree.customContextMenuRequested.connect(self._show_context_menu)
        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        hdr.setMinimumSectionSize(18)
        hdr.setSectionResizeMode(_COL_NAME, qenum(QHeaderView, "ResizeMode", "Stretch"))
        for col, width in ((_COL_ON, 22), (_COL_FREEZE, 22), (_COL_LOCK, 22), (_COL_COLOR, 22),
                           (_COL_LTYPE, 32), (_COL_LWEIGHT, 32)):
            hdr.setSectionResizeMode(col, qenum(QHeaderView, "ResizeMode", "Fixed"))
            hdr.resizeSection(col, width)
        page_lay.addWidget(self.tree, 1)

        # Empty state (D4): replaces the black void when the project has no layers
        self.empty_state = QFrame(page)
        self.empty_state.setObjectName("CadLayerEmptyState")
        es = QVBoxLayout(self.empty_state)
        es.setContentsMargins(12, 12, 12, 12)
        es.setSpacing(8)
        self.lbl_empty_title = QLabel(tr("Aucune couche SIG dans le projet"), self.empty_state)
        self.lbl_empty_title.setObjectName("CadLayerEmptyTitle")
        self.lbl_empty_title.setWordWrap(True)
        es.addWidget(self.lbl_empty_title)
        self.lbl_empty_text = QLabel(
            tr("Le calque CAO « 0 » est courant. Créez un calque de dessin (géoréférencé dans le SCR du "
               "projet) ou importez un DWG / DXF."), self.empty_state)
        self.lbl_empty_text.setObjectName("CadLayerEmptyText")
        self.lbl_empty_text.setWordWrap(True)
        es.addWidget(self.lbl_empty_text)
        self.btn_empty_new = QPushButton(tr("Nouveau calque"), self.empty_state)
        self.btn_empty_new.setObjectName("CadLayerEmptyPrimary")
        self.btn_empty_new.clicked.connect(self.new_layer_requested.emit)
        es.addWidget(self.btn_empty_new)
        self.btn_empty_import = QPushButton(tr("Importer DWG / DXF…"), self.empty_state)
        self.btn_empty_import.setObjectName("CadLayerEmptyAction")
        self.btn_empty_import.clicked.connect(self.import_requested.emit)
        es.addWidget(self.btn_empty_import)
        es.addStretch(1)
        page_lay.addWidget(self.empty_state, 1)
        self.stack.addWidget(page)
        layout.addWidget(self.stack, 1)

        self.lbl_footer = QLabel(tr("1 calque (0 par défaut)"), self)
        self.lbl_footer.setObjectName("CadLayerFooter")
        self.lbl_footer.setMinimumWidth(20)
        layout.addWidget(self.lbl_footer)

    def set_gis_view(self, widget: QWidget):
        """Add the native QgsLayerTreeView as the alternate ("SIG") page."""
        self._gis_view = widget
        widget.setParent(self.stack)
        self.stack.addWidget(widget)

    def _on_gis_toggled(self, checked: bool = False):
        on = bool(self.btn_gis.isChecked()) and self._gis_view is not None
        self.stack.setCurrentIndex(1 if on else 0)
        self.gis_view_toggled.emit(on)

    # -- live QGIS sync --------------------------------------------------
    def _connect(self, signal, slot, owner=None, bucket=None):
        """Connect and track (signal, slot, owner); owner = emitting QObject."""
        try:
            signal.connect(slot)
            (self._conns if bucket is None else bucket).append((signal, slot, owner))
        except Exception:
            pass

    def _connect_project(self):
        proj = self._project
        if proj is None:
            return
        self._connect(proj.layersAdded, self._on_layers_changed, proj)
        self._connect(proj.layersRemoved, self._on_layers_changed, proj)
        # Disconnect per-layer signals while the layers are still alive.
        if hasattr(proj, "layersWillBeRemoved"):
            self._connect(proj.layersWillBeRemoved, self._on_layers_will_be_removed, proj)
        self._connect(proj.crsChanged, self.schedule_refresh, proj)
        root = proj.layerTreeRoot()
        for sig in ("visibilityChanged", "nameChanged", "addedChildren", "removedChildren",
                    "layerOrderChanged", "customPropertyChanged"):
            if hasattr(root, sig):
                self._connect(getattr(root, sig), self.schedule_refresh, root)
        app = QApplication.instance()
        if app is not None and hasattr(app, "aboutToQuit"):
            self._connect(app.aboutToQuit, self.disconnect_project, app)
        self._wire_layers()

    def _unwire_layers(self, layer_ids=None):
        """Drop per-layer connections (only touching layers that still exist)."""
        keep = []
        for layer, sig_name, slot in self._layer_conns:
            if layer_ids is not None and not is_deleted(layer) and layer.id() not in layer_ids:
                keep.append((layer, sig_name, slot))
                continue
            if not is_deleted(layer):
                safe_disconnect(getattr(layer, sig_name), slot, owner=layer)
        self._layer_conns = keep

    def _wire_layers(self):
        self._unwire_layers()
        proj = self._project
        if proj is None or is_deleted(proj) or self._torn_down:
            return
        for layer in proj.mapLayers().values():
            for sig in ("editingStarted", "editingStopped", "layerModified", "rendererChanged",
                        "styleChanged", "readOnlyChanged", "crsChanged", "nameChanged", "flagsChanged"):
                if hasattr(layer, sig):
                    try:
                        getattr(layer, sig).connect(self.schedule_refresh)
                        self._layer_conns.append((layer, sig, self.schedule_refresh))
                    except Exception:
                        pass

    def _on_layers_will_be_removed(self, layer_ids):
        try:
            ids = set(layer_ids or [])
        except Exception:
            ids = None
        self._unwire_layers(ids)

    def _on_layers_changed(self, *_args):
        if self._torn_down:
            return
        self._wire_layers()
        self.schedule_refresh()

    def schedule_refresh(self, *_args):
        if self._torn_down or is_deleted(self) or is_deleted(self._refresh_timer):
            return
        self._refresh_timer.start()

    def disconnect_project(self, *_args):
        """Release every project / layer connection (plugin unload, app quit). Idempotent."""
        if self._torn_down:
            return
        self._torn_down = True
        try:
            if not is_deleted(self._refresh_timer):
                self._refresh_timer.stop()
        except Exception:
            pass
        self._unwire_layers()
        for entry in self._conns:
            signal, slot = entry[0], entry[1]
            owner = entry[2] if len(entry) > 2 else self._project
            if owner is not None and is_deleted(owner):
                continue
            safe_disconnect(signal, slot, owner=owner)
        self._conns = []

    def closeEvent(self, event):
        self.disconnect_project()
        super().closeEvent(event)

    # -- theme -------------------------------------------------------------
    def apply_theme(self, cad_dark: bool = True):
        self._cad_dark = bool(cad_dark)
        t = _tok(self._cad_dark)
        self.setStyleSheet(
            f"QWidget#CadLayerManagerPanel, QWidget#CadLayerPage {{ background: {t['panel']}; color: {t['text']}; font-size: 8.5pt; }}"
            f"QFrame#CadLayerMiniToolbar {{ background: {t['base']}; border-bottom: 1px solid {t['border']}; }}"
            f"QFrame#CadLayerMiniToolbar QToolButton {{ background: transparent; color: {t['text']};"
            f" border: 1px solid transparent; border-radius: 2px; padding: 1px; font-size: 8pt; font-weight: 600; }}"
            f"QFrame#CadLayerMiniToolbar QToolButton:hover {{ background: {t['hover']}; border-color: {t['border']}; }}"
            f"QFrame#CadLayerMiniToolbar QToolButton:checked {{ background: {t['accent_soft']}; border-color: {t['accent']};"
            f" color: {t['accent_soft_text']}; }}"
            f"QLineEdit#CadLayerFilter {{ background: {t['input_bg']}; color: {t['text']}; border: 1px solid {t['border']};"
            f" border-radius: 2px; padding: 0px 4px; font-size: 8pt; }}"
            f"QLineEdit#CadLayerFilter:focus {{ border-color: {t['accent']}; }}"
            f"QStackedWidget#CadLayerViewStack {{ background: {t['panel']}; }}"
            f"QTreeWidget#CadLayerTree {{ background: {t['panel']}; alternate-background-color: {t['panel_alt']};"
            f" color: {t['text']}; border: none; outline: none; font-size: 8.5pt; }}"
            f"QTreeWidget#CadLayerTree::item {{ padding: 1px 2px; min-height: 20px; border-bottom: 1px solid {t['row_grid']}; }}"
            f"QTreeWidget#CadLayerTree::item:hover {{ background: {t['hover']}; }}"
            f"QTreeWidget#CadLayerTree::item:selected {{ background: {t['accent_soft']}; color: {t['text']}; }}"
            f"QTreeWidget#CadLayerTree QHeaderView::section {{ background: {t['panel_title_bg']}; color: {t['dim']};"
            f" border: none; border-right: 1px solid {t['border']}; border-bottom: 1px solid {t['border']};"
            f" padding: 2px 3px; font-size: 8pt; font-weight: 600; }}"
            f"QFrame#CadLayerEmptyState {{ background: {t['panel']}; border-top: 1px solid {t['border']}; }}"
            f"QLabel#CadLayerEmptyTitle {{ color: {t['text']}; font-weight: 600; font-size: 9pt; background: transparent; }}"
            f"QLabel#CadLayerEmptyText {{ color: {t['dim']}; background: transparent; }}"
            f"QPushButton#CadLayerEmptyPrimary {{ background: {t['accent']}; color: {t['accent_text']};"
            f" border: 1px solid {t['accent']}; border-radius: 2px; padding: 4px 10px; font-weight: 600; }}"
            f"QPushButton#CadLayerEmptyPrimary:hover {{ background: {t['accent_hover']}; }}"
            f"QPushButton#CadLayerEmptyAction {{ background: {t['panel']}; color: {t['text']};"
            f" border: 1px solid {t['border']}; border-radius: 2px; padding: 4px 10px; }}"
            f"QPushButton#CadLayerEmptyAction:hover {{ background: {t['hover']}; border-color: {t['accent']}; }}"
            f"QLabel#CadLayerFooter {{ background: {t['base']}; color: {t['dim']}; font-size: 7.5pt;"
            f" padding: 2px 6px; border-top: 1px solid {t['border']}; }}"
        )
        for btn, ic_name in (
            (self.btn_new, "layer_new"),
            (self.btn_current, "layer_current"),
            (self.btn_freeze, "layer_freeze"),
            (self.btn_lock, "layer_lock"),
            (self.btn_delete, "erase"),
        ):
            try:
                btn.setIcon(CadIconFactory.get_icon(ic_name, 16, dark=self._cad_dark))
            except Exception:
                pass
        hitem = self.tree.headerItem()
        hitem.setIcon(_COL_ON, _state_icon("on", True, self._cad_dark))
        hitem.setIcon(_COL_FREEZE, _state_icon("freeze", False, self._cad_dark))
        hitem.setIcon(_COL_LOCK, _state_icon("lock", True, self._cad_dark))
        hitem.setIcon(_COL_COLOR, _swatch_icon_for(QColor(_tok(self._cad_dark)["text"]), self._cad_dark))
        hitem.setIcon(_COL_LTYPE, _make_linetype_swatch_icon("DASHED", self._cad_dark))
        hitem.setIcon(_COL_LWEIGHT, _make_lineweight_swatch_icon("0.70", self._cad_dark))
        self.refresh_layers()

    # -- population --------------------------------------------------------
    def set_active_layer(self, layer: Optional[QgsMapLayer]):
        self._active_layer_id = layer.id() if layer is not None and not is_deleted(layer) else None
        self.refresh_layers()

    def _set_empty(self, empty: bool):
        self.empty_state.setVisible(empty)
        self._page_layout.setStretchFactor(self.tree, 0 if empty else 1)
        if empty:
            row_h = 24
            self.tree.setFixedHeight(self.tree.header().sizeHint().height() + row_h + 6)
        else:
            self.tree.setMinimumHeight(0)
            self.tree.setMaximumHeight(16777215)

    def refresh_layers(self, *_args):
        """Rebuild the table from the QGIS layer tree, or show default Layer '0' when empty."""
        if self._torn_down or is_deleted(self) or is_deleted(self.tree):
            return
        if self._project is not None and is_deleted(self._project):
            return
        t = _tok(self._cad_dark)
        dark = self._cad_dark
        query = self.filter_edit.text().strip().lower() if hasattr(self, "filter_edit") else ""
        root = self._project.layerTreeRoot() if self._project is not None else None
        tree_layers = [n for n in (root.findLayers() if root is not None else []) if n.layer() is not None]
        center = qenum(Qt, "AlignmentFlag", "AlignCenter")
        proj_crs = self._project.crs() if self._project is not None else None

        self.tree.blockSignals(True)
        self.tree.clear()
        self._set_empty(not tree_layers)
        if not tree_layers:
            if not query or "0" in query:
                it = QTreeWidgetItem(["✓ 0", "", "", "", "", "", ""])
                f = it.font(0)
                f.setBold(True)
                it.setFont(0, f)
                it.setIcon(_COL_ON, _state_icon("on", True, dark))
                it.setIcon(_COL_FREEZE, _state_icon("freeze", False, dark))
                it.setIcon(_COL_LOCK, _state_icon("lock", False, dark))
                it.setIcon(_COL_COLOR, _make_color_swatch_icon("7", dark))
                it.setIcon(_COL_LTYPE, _make_linetype_swatch_icon("Continuous", dark))
                it.setIcon(_COL_LWEIGHT, _make_lineweight_swatch_icon("0.25", dark))
                it.setToolTip(_COL_NAME, tr("Calque CAO par défaut « 0 » — double-cliquez pour créer un calque de dessin"))
                it.setToolTip(_COL_COLOR, tr("Blanc (ACI 7)"))
                it.setToolTip(_COL_LTYPE, tr("Continu"))
                it.setToolTip(_COL_LWEIGHT, tr("Par défaut (0.25 mm)"))
                self.tree.addTopLevelItem(it)
                self.tree.setCurrentItem(it)
            self.lbl_footer.setText(tr("1 calque (0 par défaut)"))
            self.tree.blockSignals(False)
            return

        shown = 0
        current_item = None
        for node in tree_layers:
            layer = node.layer()
            name = layer.name()
            if query and query not in name.lower():
                continue
            is_active = layer.id() == self._active_layer_id
            frozen = is_layer_frozen(layer)
            vis = bool(node.itemVisibilityChecked()) and not frozen
            is_vec = isinstance(layer, QgsVectorLayer)
            locked = bool(layer.readOnly()) if is_vec else False
            editing = bool(is_vec and layer.isEditable())
            modified = bool(editing and layer.isModified())
            crs_bad = bool(proj_crs is not None and proj_crs.isValid() and layer.crs().isValid() and layer.crs() != proj_crs)
            label = ("✓ " if is_active else "") + name + (" ✎" if editing else "") + (" *" if modified else "")
            it = QTreeWidgetItem([label, "", "", "", "", "", ""])
            it.setData(_COL_NAME, _LAYER_ID_ROLE, layer.id())
            icon = _layer_icon(layer)
            if not icon.isNull():
                it.setIcon(_COL_NAME, icon)
            if is_active:
                f = it.font(0)
                f.setBold(True)
                it.setFont(0, f)
            if not node.isVisible():
                it.setForeground(_COL_NAME, QBrush(QColor(t["dim"])))
            if crs_bad:
                it.setForeground(_COL_NAME, QBrush(QColor(t["warn"])))
            gl = _geometry_label(layer) if is_vec else tr("Raster")
            tip = [f"<b>{name}</b>", f"{gl} · {layer.crs().authid() or tr('SCR non défini')}"]
            if crs_bad:
                tip.append(tr("⚠ SCR différent du projet ({0}) : reprojection à la volée").format(proj_crs.authid()))
            tip.append(tr("En édition") + (tr(" (modifications non enregistrées)") if modified else "") if editing else tr("Hors édition"))
            if is_active:
                tip.append(tr("Calque courant : cible des commandes de dessin"))
            it.setToolTip(_COL_NAME, "<br>".join(tip))
            it.setIcon(_COL_ON, _state_icon("on", vis, dark))
            it.setToolTip(_COL_ON, tr("Activé — cliquer pour désactiver") if vis else tr("Désactivé — cliquer pour activer"))
            it.setIcon(_COL_FREEZE, _state_icon("freeze", frozen, dark))
            it.setToolTip(_COL_FREEZE, tr("Gelé — cliquer pour libérer") if frozen else tr("Libéré — cliquer pour geler"))
            if is_vec:
                it.setIcon(_COL_LOCK, _state_icon("lock", locked, dark))
                it.setToolTip(_COL_LOCK, tr("Verrouillé (lecture seule)") if locked else tr("Déverrouillé"))
                sym = _layer_symbol(layer)
                if sym is not None:
                    col = sym.color()
                    it.setIcon(_COL_COLOR, _swatch_icon_for(col, dark))
                    it.setToolTip(_COL_COLOR, col.name().upper())
                    lt, lw = self._symbol_line_props(layer, sym)
                    if lt is not None:
                        it.setIcon(_COL_LTYPE, _make_linetype_swatch_icon(lt, dark))
                        it.setToolTip(_COL_LTYPE, lt)
                    if lw is not None:
                        it.setIcon(_COL_LWEIGHT, _make_lineweight_swatch_icon(lw, dark))
                        it.setToolTip(_COL_LWEIGHT, f"{lw} mm")
                else:
                    it.setToolTip(_COL_COLOR, tr("Rendu catégorisé / multiple — voir les propriétés de la couche"))
            for c in range(1, 7):
                it.setTextAlignment(c, center)
            self.tree.addTopLevelItem(it)
            if is_active:
                current_item = it
            shown += 1
        if current_item is not None:
            self.tree.setCurrentItem(current_item)
        self.tree.blockSignals(False)
        total = len(tree_layers)
        self.lbl_footer.setText(
            tr("{0} calque(s)").format(total) if shown == total else tr("{0} / {1} calque(s) affiché(s)").format(shown, total))

    @staticmethod
    def _symbol_line_props(layer, sym):
        """(linetype, lineweight-mm string) of a single-symbol line/polygon layer, None if n/a."""
        kind = _layer_kind(layer)
        try:
            sl = sym.symbolLayer(0) if sym.symbolLayerCount() else None
        except Exception:
            sl = None
        lt = lw = None
        if kind == "line":
            try:
                lw = f"{sym.width():.2f}"
            except Exception:
                pass
            if sl is not None and hasattr(sl, "penStyle"):
                lt = _pen_style_to_linetype(sl.penStyle())
        elif kind == "polygon" and sl is not None:
            if hasattr(sl, "strokeStyle"):
                lt = _pen_style_to_linetype(sl.strokeStyle())
            if hasattr(sl, "strokeWidth"):
                lw = f"{sl.strokeWidth():.2f}"
        return lt, lw

    # -- interaction -------------------------------------------------------
    def _selected_layer(self) -> Optional[QgsMapLayer]:
        it = self.tree.currentItem()
        if it is None or self._project is None:
            return None
        lid = it.data(_COL_NAME, _LAYER_ID_ROLE)
        return self._project.mapLayer(lid) if lid else None

    def _on_item_clicked(self, item: QTreeWidgetItem, column: int):
        lid = item.data(_COL_NAME, _LAYER_ID_ROLE)
        if not lid or self._project is None:
            return
        layer = self._project.mapLayer(lid)
        if layer is None:
            return
        if column == _COL_ON:
            self.toggle_visibility(layer)
        elif column == _COL_FREEZE:
            self.toggle_freeze(layer)
        elif column == _COL_LOCK:
            self.toggle_lock(layer)
        elif column == _COL_COLOR:
            self.pick_color(layer)
        elif column == _COL_LTYPE:
            self._style_menu(layer, "lt", item, column)
        elif column == _COL_LWEIGHT:
            self._style_menu(layer, "lw", item, column)
        else:
            self._active_layer_id = lid
            self.layer_activated.emit(layer)
            self.schedule_refresh()

    def _on_item_double_clicked(self, item: QTreeWidgetItem, column: int):
        lid = item.data(_COL_NAME, _LAYER_ID_ROLE)
        if not lid:
            self.new_layer_requested.emit()
            return
        if column == _COL_NAME:
            self._activate_selected()

    def _activate_selected(self):
        layer = self._selected_layer()
        if layer is not None:
            self._active_layer_id = layer.id()
            self.layer_activated.emit(layer)
            self.refresh_layers()

    def toggle_visibility(self, layer):
        node = self._project.layerTreeRoot().findLayer(layer.id())
        if node is None:
            return
        if is_layer_frozen(layer):
            self.message.emit(tr("Calque « {0} » gelé : libérez-le d'abord.").format(layer.name()))
            return
        node.setItemVisibilityChecked(not node.itemVisibilityChecked())
        self.schedule_refresh()

    def toggle_freeze(self, layer):
        set_layer_frozen(self._project, layer, not is_layer_frozen(layer))
        self.schedule_refresh()

    def toggle_lock(self, layer):
        if not isinstance(layer, QgsVectorLayer):
            return
        want = not layer.readOnly()
        if want and layer.isEditable():
            if layer.isModified():
                self.message.emit(tr("« {0} » a des modifications en cours : enregistrez-les ou annulez-les avant de verrouiller.").format(layer.name()))
                return
            layer.rollBack()
        if not layer.setReadOnly(want):
            self.message.emit(tr("Impossible de changer le verrou de « {0} ».").format(layer.name()))
        self.schedule_refresh()

    def _toggle_selected_visibility(self):
        layer = self._selected_layer()
        if layer is not None:
            self.toggle_visibility(layer)

    def _toggle_selected_freeze(self):
        layer = self._selected_layer()
        if layer is not None:
            self.toggle_freeze(layer)

    def _toggle_selected_lock(self):
        layer = self._selected_layer()
        if layer is not None:
            self.toggle_lock(layer)

    def _delete_selected(self):
        layer = self._selected_layer()
        if layer is not None:
            self.delete_layer_requested.emit(layer)

    def _edit_symbol(self, layer, apply_fn) -> bool:
        sym = _layer_symbol(layer)
        if sym is None:
            self.message.emit(tr("« {0} » utilise un rendu multiple : modifiez le style dans les propriétés de la couche.").format(layer.name()))
            return False
        sym = sym.clone()
        apply_fn(sym)
        try:
            layer.renderer().setSymbol(sym)
        except Exception:
            return False
        layer.triggerRepaint()
        try:
            layer.emitStyleChanged()
        except Exception:
            pass
        self.schedule_refresh()
        return True

    def pick_color(self, layer):
        if not isinstance(layer, QgsVectorLayer):
            return
        sym = _layer_symbol(layer)
        cur = sym.color() if sym is not None else QColor(_tok(self._cad_dark)["text"])
        try:
            from qgis.gui import QgsColorDialog
            col = QgsColorDialog.getColor(cur, self, tr("Couleur du calque « {0} »").format(layer.name()))
        except Exception:
            col = QtWidgets.QColorDialog.getColor(cur, self, tr("Couleur du calque"))
        if col is not None and col.isValid():
            self._edit_symbol(layer, lambda s: s.setColor(col))

    def set_linetype(self, layer, linetype: str) -> bool:
        style = qenum(Qt, "PenStyle", _linetype_pen_style(linetype))

        def _apply(sym):
            for i in range(sym.symbolLayerCount()):
                sl = sym.symbolLayer(i)
                if hasattr(sl, "setPenStyle"):
                    sl.setPenStyle(style)
                elif hasattr(sl, "setStrokeStyle"):
                    sl.setStrokeStyle(style)
        return self._edit_symbol(layer, _apply)

    def set_lineweight(self, layer, mm) -> bool:
        w = float(str(mm).replace(",", "."))
        kind = _layer_kind(layer)

        def _apply(sym):
            if kind == "line":
                sym.setWidth(w)
            else:
                for i in range(sym.symbolLayerCount()):
                    sl = sym.symbolLayer(i)
                    if hasattr(sl, "setStrokeWidth"):
                        sl.setStrokeWidth(w)
        return self._edit_symbol(layer, _apply)

    def _style_menu(self, layer, what: str, item, column):
        if not isinstance(layer, QgsVectorLayer) or _layer_kind(layer) not in ("line", "polygon"):
            return
        menu = QMenu(self)
        menu.setStyleSheet(_popup_qss(_tok(self._cad_dark)))
        if what == "lt":
            for value, label, _style in _LINETYPES:
                menu.addAction(_make_linetype_swatch_icon(value, self._cad_dark), tr(label)).triggered.connect(
                    lambda chk=False, v=value: self.set_linetype(layer, v))
        else:
            for value in _LINEWEIGHTS:
                menu.addAction(_make_lineweight_swatch_icon(value, self._cad_dark), f"{value} mm").triggered.connect(
                    lambda chk=False, v=value: self.set_lineweight(layer, v))
        rect = self.tree.visualItemRect(item)
        x = self.tree.header().sectionViewportPosition(column)
        _exec_menu(menu, self.tree.viewport().mapToGlobal(QPoint(x, rect.bottom())))

    def _show_context_menu(self, pos: QPoint):
        item = self.tree.itemAt(pos)
        layer = None
        if item is not None and self._project is not None:
            lid = item.data(_COL_NAME, _LAYER_ID_ROLE)
            layer = self._project.mapLayer(lid) if lid else None
        menu = QMenu(self)
        menu.setStyleSheet(_popup_qss(_tok(self._cad_dark)))
        menu.addAction(tr("Nouveau calque"), self.new_layer_requested.emit)
        menu.addAction(tr("Importer DWG / DXF…"), self.import_requested.emit)
        if layer is not None:
            menu.addSeparator()
            menu.addAction(tr("Définir comme courant"), lambda: self.layer_activated.emit(layer))
            menu.addAction(tr("Activer / désactiver"), lambda: self.toggle_visibility(layer))
            menu.addAction(tr("Geler / libérer"), lambda: self.toggle_freeze(layer))
            if isinstance(layer, QgsVectorLayer):
                menu.addAction(tr("Verrouiller / déverrouiller"), lambda: self.toggle_lock(layer))
                menu.addAction(tr("Couleur…"), lambda: self.pick_color(layer))
            menu.addSeparator()
            menu.addAction(tr("Supprimer du projet"), lambda: self.delete_layer_requested.emit(layer))
        _exec_menu(menu, self.tree.viewport().mapToGlobal(pos))
