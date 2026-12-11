# -*- coding: utf-8 -*-
"""
Print layouts for QGIS CAD Suite.

A3 layouts follow the project cartographic charter (AGENTS.md §1):
- A3 landscape 420 x 297 mm, 10 mm margins;
- ``Carte 1`` main map, ``Bandeau_Titre`` title band (Calibri/Arial 18 pt bold
  uppercase, #141414, transparent/white background), ``Carte 2`` location map with
  the red extent frame of Carte 1 and a red centroid point (#DC2626, 4.8 mm, white
  0.6 mm outline), ``Legende`` (legendFilterByMap = 0), ``Flèche du Nord``, ``Echelle``.

The reference template ``CHARTE_MISE_EN_PAGE_STANDARD_A3.qpt`` is loaded when it is
found (QGIS profile composer_templates, then the repository root); otherwise the layout
is built programmatically. Either way the charter geometry, ids, fonts and colours are
then enforced, so both paths produce the same sheet.
"""

import os
from datetime import datetime
from typing import Optional

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsFillSymbol,
    QgsLayoutItemLabel,
    QgsLayoutItemLegend,
    QgsLayoutItemMap,
    QgsLayoutItemMapOverview,
    QgsLayoutItemPicture,
    QgsLayoutItemScaleBar,
    QgsLayoutMeasurement,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsLegendStyle,
    QgsPrintLayout,
    QgsProject,
    QgsReadWriteContext,
    QgsRectangle,
    QgsTextFormat,
    QgsUnitTypes,
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtXml import QDomDocument

CHARTE_TEMPLATE_NAME = "CHARTE_MISE_EN_PAGE_STANDARD_A3.qpt"

# AGENTS.md §1 — item ids and geometry (mm): x, y, w, h
CHARTE_A3_PAGE = (420.0, 297.0)
CHARTE_A3_ITEMS = {
    "Carte 1": (9.80, 28.87, 319.08, 259.21),
    "Bandeau_Titre": (9.80, 10.05, 319.08, 14.16),
    "Carte 2": (333.00, 10.00, 79.30, 120.96),
    "Legende": (333.00, 134.65, 79.40, 132.72),
    "Flèche du Nord": (372.27, 269.52, 13.81, 10.79),
    "Echelle": (346.59, 279.88, 63.99, 12.00),
    # Small cartouche (author / client / date / CRS) in the free corner of the side panel.
    "Cartouche": (333.00, 268.60, 38.50, 10.90),
}
CHARTE_TEXT_COLOR = "#141414"
CHARTE_RED = "#DC2626"
CHARTE_CENTROID_SIZE_MM = 4.8
CHARTE_CENTROID_OUTLINE_MM = 0.6


def _mm():
    lu = getattr(Qgis, "LayoutUnit", None)
    return getattr(lu, "Millimeters", None) if lu is not None else QgsUnitTypes.LayoutMillimeters


def _meters():
    du = getattr(Qgis, "DistanceUnit", None)
    return getattr(du, "Meters", None) if du is not None else QgsUnitTypes.DistanceMeters


def _legend_component(name: str):
    lc = getattr(Qgis, "LegendComponent", None)
    if lc is not None and hasattr(lc, name):
        return getattr(lc, name)
    return getattr(QgsLegendStyle, name)


def _font_family() -> str:
    from qgis.PyQt.QtGui import QFontDatabase
    try:
        families = QFontDatabase.families()
    except TypeError:
        families = QFontDatabase().families()
    return "Calibri" if "Calibri" in families else "Arial"


def _text_format(size_pt: float, bold: bool = False, color: str = CHARTE_TEXT_COLOR) -> QgsTextFormat:
    from qgis.PyQt.QtGui import QFont
    fmt = QgsTextFormat()
    font = QFont(_font_family())
    font.setBold(bold)
    fmt.setFont(font)
    if bold:
        fmt.setNamedStyle("Bold")
    fmt.setSize(size_pt)
    pts = getattr(getattr(Qgis, "RenderUnit", None), "Points", None)
    if pts is not None:
        fmt.setSizeUnit(pts)
    fmt.setColor(QColor(color))
    return fmt


class CadLayoutTemplateManager:
    """Generates charter-compliant print layouts (A3) and simple A4 CAD sheets."""

    @staticmethod
    def _project_layers_extent(project) -> Optional["QgsRectangle"]:
        """
        Combined extent of all valid layers, transformed into the project CRS
        (layer extents are in each layer's own CRS: combining them raw mixes
        degrees and metres when a WGS 84 layer sits next to a Lambert-93 one).
        """
        from qgis.core import QgsCoordinateTransform
        dest = project.crs()
        extent = None
        for lyr in project.mapLayers().values():
            if not lyr.isValid():
                continue
            ext = lyr.extent()
            if ext.isNull() or ext.isEmpty():
                continue
            try:
                if dest.isValid() and lyr.crs().isValid() and lyr.crs() != dest:
                    ext = QgsCoordinateTransform(lyr.crs(), dest, project.transformContext()).transformBoundingBox(ext)
            except Exception:
                continue
            if extent is None:
                extent = QgsRectangle(ext)
            else:
                extent.combineExtentWith(ext)
        if extent is None or extent.isEmpty():
            return None
        return extent

    # ------------------------------------------------------------------
    # Template discovery / loading
    # ------------------------------------------------------------------
    @staticmethod
    def find_charter_template() -> Optional[str]:
        """Charter .qpt: QGIS profile composer_templates, then the repository root."""
        candidates = []
        try:
            candidates.append(os.path.join(QgsApplication.qgisSettingsDirPath(), "composer_templates", CHARTE_TEMPLATE_NAME))
        except Exception:
            pass
        plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        candidates.append(os.path.join(os.path.dirname(plugin_dir), CHARTE_TEMPLATE_NAME))
        candidates.append(os.path.join(plugin_dir, CHARTE_TEMPLATE_NAME))
        for c in candidates:
            if c and os.path.isfile(c):
                return c
        return None

    @staticmethod
    def _load_template(layout: QgsPrintLayout, path: str) -> bool:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                content = fh.read()
            doc = QDomDocument()
            res = doc.setContent(content)
            ok_parse = res[0] if isinstance(res, tuple) else bool(res)
            if not ok_parse:
                return False
            res = layout.loadFromTemplate(doc, QgsReadWriteContext())
            ok = res[1] if isinstance(res, tuple) else bool(res)
            return bool(ok) and layout.pageCollection().pageCount() > 0
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Charter enforcement helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _place(item, key):
        x, y, w, h = CHARTE_A3_ITEMS[key]
        item.attemptMove(QgsLayoutPoint(x, y, _mm()))
        item.attemptResize(QgsLayoutSize(w, h, _mm()))

    @staticmethod
    def _item(layout, item_id, cls):
        it = layout.itemById(item_id)
        if it is not None and not isinstance(it, cls):
            layout.removeLayoutItem(it)
            it = None
        if it is None:
            it = cls(layout)
            it.setId(item_id)
            layout.addLayoutItem(it)
        return it

    @classmethod
    def _overview_symbol(cls) -> QgsFillSymbol:
        """Red extent frame + red centroid point (#DC2626, 4.8 mm, white 0.6 mm outline)."""
        from qgis.core import QgsCentroidFillSymbolLayer, QgsMarkerSymbol
        red = QColor(CHARTE_RED)
        sym = QgsFillSymbol.createSimple({
            "color": f"{red.red()},{red.green()},{red.blue()},50",
            "outline_color": f"{red.red()},{red.green()},{red.blue()},255",
            "outline_width": "0.6",
            "outline_width_unit": "MM",
            "style": "solid",
        })
        centroid = QgsCentroidFillSymbolLayer()
        marker = QgsMarkerSymbol.createSimple({
            "name": "circle",
            "color": f"{red.red()},{red.green()},{red.blue()},255",
            "size": str(CHARTE_CENTROID_SIZE_MM),
            "size_unit": "MM",
            "outline_color": "255,255,255,255",
            "outline_width": str(CHARTE_CENTROID_OUTLINE_MM),
            "outline_width_unit": "MM",
        })
        centroid.setSubSymbol(marker)
        try:
            centroid.setPointOnAllParts(False)
        except Exception:
            pass
        sym.appendSymbolLayer(centroid)
        return sym

    @classmethod
    def _apply_charter(cls, layout: QgsPrintLayout, project: QgsProject, title: str,
                       author: str, client: str):
        mm = _mm()
        page = layout.pageCollection().page(0)
        page.setPageSize(QgsLayoutSize(CHARTE_A3_PAGE[0], CHARTE_A3_PAGE[1], mm))
        extent = cls._project_layers_extent(project)

        # -- Carte 1 (main map): follows the project layers, no stale theme / extent
        m1 = cls._item(layout, "Carte 1", QgsLayoutItemMap)
        m1.setFollowVisibilityPreset(False)
        m1.setKeepLayerSet(False)
        m1.setLayers([])
        if project.crs().isValid():
            m1.setCrs(project.crs())
        cls._place(m1, "Carte 1")
        m1.setFrameEnabled(True)
        m1.setFrameStrokeColor(QColor("#000000"))
        m1.setFrameStrokeWidth(QgsLayoutMeasurement(0.4, mm))
        m1.setBackgroundEnabled(True)
        m1.setBackgroundColor(QColor("#ffffff"))
        if extent is not None:
            m1.zoomToExtent(extent)
        m1.setZValue(2)

        # -- Bandeau_Titre: transparent/white band, 18 pt bold uppercase #141414
        lbl = cls._item(layout, "Bandeau_Titre", QgsLayoutItemLabel)
        lbl.setMode(QgsLayoutItemLabel.ModeFont if hasattr(QgsLayoutItemLabel, "ModeFont")
                    else QgsLayoutItemLabel.Mode.ModeFont)
        lbl.setText((title or "").upper())
        lbl.setTextFormat(_text_format(18.0, bold=True))
        lbl.setHAlign(Qt.AlignmentFlag.AlignHCenter)
        lbl.setVAlign(Qt.AlignmentFlag.AlignVCenter)
        lbl.setMarginX(3)
        lbl.setMarginY(2)
        lbl.setBackgroundEnabled(True)
        lbl.setBackgroundColor(QColor("#ffffff"))
        lbl.setFrameEnabled(True)
        lbl.setFrameStrokeColor(QColor("#000000"))
        lbl.setFrameStrokeWidth(QgsLayoutMeasurement(0.4, mm))
        cls._place(lbl, "Bandeau_Titre")
        lbl.setZValue(4)

        # -- Carte 2 (location map) with red frame + red centroid of Carte 1
        m2 = cls._item(layout, "Carte 2", QgsLayoutItemMap)
        m2.setFollowVisibilityPreset(False)
        # Location context only: unlabelled layers (labels of the main map would clutter it).
        context_layers = [
            lyr for lyr in project.layerTreeRoot().checkedLayers()
            if lyr is not None and lyr.isValid() and not (hasattr(lyr, "labelsEnabled") and lyr.labelsEnabled())
        ]
        if context_layers:
            m2.setKeepLayerSet(True)
            m2.setLayers(context_layers)
        else:
            m2.setKeepLayerSet(False)
            m2.setLayers([])
        if project.crs().isValid():
            m2.setCrs(project.crs())
        cls._place(m2, "Carte 2")
        m2.setFrameEnabled(True)
        m2.setFrameStrokeWidth(QgsLayoutMeasurement(0.3, mm))
        m2.setBackgroundEnabled(True)
        m2.setBackgroundColor(QColor(250, 250, 250))
        if extent is not None:
            loc = QgsRectangle(extent)
            span = max(loc.width(), loc.height(), 1.0)
            # Location context: ~8x the main view, at least 3 km around it (projected CRS).
            target = max(span * 8.0, 3000.0 if not project.crs().isGeographic() else 0.05)
            loc.scale(target / span)
            m2.zoomToExtent(loc)
        ov_stack = m2.overviews()
        while ov_stack.size() > 1:
            ov_stack.removeOverview(ov_stack.overview(ov_stack.size() - 1))
        if ov_stack.size() == 0:
            ov_stack.addOverview(QgsLayoutItemMapOverview("Emprise Carte 1", m2))
        ov = ov_stack.overview(0)
        ov.setName("Emprise Carte 1 (cadre et point rouge)")
        ov.setLinkedMap(m1)
        ov.setEnabled(True)
        ov.setInverted(False)
        ov.setCentered(False)
        ov.setFrameSymbol(cls._overview_symbol())
        m2.setZValue(3)

        # -- Legende: linked to Carte 1, legendFilterByMap = 0, visible layers only
        leg = cls._item(layout, "Legende", QgsLayoutItemLegend)
        leg.setLinkedMap(m1)
        leg.setTitle("Légende")
        leg.setLegendFilterByMapEnabled(False)
        leg.setResizeToContents(False)
        leg.setSymbolWidth(7.0)
        leg.setSymbolHeight(4.0)
        leg.setColumnCount(1)
        try:
            # Reset to the project tree first (a template legend carries the layer tree of
            # the project it was saved from), then freeze it and keep visible layers only.
            lsm = getattr(Qgis, "LegendSyncMode", None)
            if lsm is not None and hasattr(leg, "setSyncMode"):
                leg.setSyncMode(lsm.AllProjectLayers)
                leg.setSyncMode(lsm.Manual)
            else:
                leg.setAutoUpdateModel(True)
                leg.setAutoUpdateModel(False)
            if hasattr(leg, "setLegendFilterOutAtlas"):
                leg.setLegendFilterOutAtlas(False)
            root = leg.model().rootGroup()
            root.removeAllChildren()
            for lyr in project.layerTreeRoot().checkedLayers():
                if lyr is not None and lyr.isValid():
                    root.addLayer(lyr)
            leg.updateLegend()
        except Exception as e:
            from qgis.core import QgsMessageLog
            QgsMessageLog.logMessage(f"Légende de la charte : {e}", "QGIS CAD Suite", Qgis.Warning)
        for style_key, size, bold in (
            (_legend_component("Title"), 11.0, True),
            (_legend_component("Group"), 9.0, True),
            (_legend_component("Subgroup"), 8.5, True),
            (_legend_component("SymbolLabel"), 8.0, False),
        ):
            try:
                st = leg.style(style_key)
                st.setTextFormat(_text_format(size, bold))
                leg.setStyle(style_key, st)
            except Exception:
                pass
        leg.setFrameEnabled(True)
        leg.setFrameStrokeWidth(QgsLayoutMeasurement(0.3, mm))
        leg.setBackgroundEnabled(True)
        leg.setBackgroundColor(QColor("#ffffff"))
        cls._place(leg, "Legende")
        leg.setZValue(1)
        try:
            leg.adjustBoxSize()
        except Exception:
            pass
        cls._place(leg, "Legende")

        # -- Flèche du Nord
        arrow = cls._item(layout, "Flèche du Nord", QgsLayoutItemPicture)
        arrow.setPicturePath(":/images/north_arrows/layout_default_north_arrow.svg")
        arrow.setLinkedMap(m1)
        arrow.setFrameEnabled(False)
        arrow.setBackgroundEnabled(False)
        cls._place(arrow, "Flèche du Nord")
        arrow.setZValue(5)

        # -- Echelle (graphic scale bar)
        sb = cls._item(layout, "Echelle", QgsLayoutItemScaleBar)
        sb.setLinkedMap(m1)
        sb.setStyle("Single Box")
        sb.setUnits(_meters())
        sb.setUnitLabel("m")
        sb.setNumberOfSegmentsLeft(0)
        sb.setNumberOfSegments(2)
        try:
            sb.setTextFormat(_text_format(8.0, False))
        except Exception:
            pass
        try:
            fit = getattr(getattr(QgsLayoutItemScaleBar, "SegmentSizeMode", QgsLayoutItemScaleBar), "SegmentSizeFitWidth", None)
            if fit is None:
                fit = Qgis.ScaleBarSegmentSizeMode.FitWidth
            sb.setSegmentSizeMode(fit)
            sb.setMinimumBarWidth(40.0)
            sb.setMaximumBarWidth(CHARTE_A3_ITEMS["Echelle"][2] - 8.0)
        except Exception:
            if hasattr(sb, "applyDefaultSize"):
                sb.applyDefaultSize(_meters())
        sb.setFrameEnabled(False)
        sb.setBackgroundEnabled(False)
        cls._place(sb, "Echelle")
        # A scale bar sizes itself from its bar + labels: shrink the bar until the item
        # fits the charter width (63.99 mm).
        target_w = CHARTE_A3_ITEMS["Echelle"][2]
        for _ in range(4):
            try:
                sb.refreshSegmentMillimeters()
            except Exception:
                pass
            sb.update()
            if hasattr(sb, "resizeToMinimumWidth"):
                sb.resizeToMinimumWidth()
            excess = sb.sizeWithUnits().width() - target_w
            if excess <= 0.05:
                break
            try:
                sb.setMaximumBarWidth(max(15.0, sb.maximumBarWidth() - excess - 0.5))
                sb.setMinimumBarWidth(min(sb.minimumBarWidth(), sb.maximumBarWidth()))
            except Exception:
                break
        cls._place(sb, "Echelle")
        sb.setZValue(6)

        # -- Small cartouche (date / CRS / author) in the free corner of the side panel
        crs_auth = project.crs().authid() if project.crs().isValid() else ""
        cart = cls._item(layout, "Cartouche", QgsLayoutItemLabel)
        cart.setMode(QgsLayoutItemLabel.ModeFont if hasattr(QgsLayoutItemLabel, "ModeFont")
                     else QgsLayoutItemLabel.Mode.ModeFont)
        cart.setText("\n".join(t for t in (
            client or "",
            author or "",
            f"{datetime.now().strftime('%d/%m/%Y')}" + (f" — {crs_auth}" if crs_auth else ""),
        ) if t))
        cart.setTextFormat(_text_format(6.5, False))
        cart.setVAlign(Qt.AlignmentFlag.AlignVCenter)
        cart.setMarginX(1)
        cart.setMarginY(0.5)
        cart.setFrameEnabled(False)
        cart.setBackgroundEnabled(False)
        cls._place(cart, "Cartouche")
        cart.setZValue(5)
        layout.refresh()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    @classmethod
    def create_cad_a3_layout(
        cls,
        layout_name: str = "CAD_Sheet_A3",
        project_title: str = "Plan de Conception & Recollement CAO",
        author: str = "Mohamed Wael JOUINI",
        client: str = "Maître d'ouvrage",
        template_path: Optional[str] = None,
        use_template: bool = True,
    ) -> Optional[QgsPrintLayout]:
        """
        Create the charter A3 landscape layout (AGENTS.md §1). The charter .qpt is used as
        the starting point when found (``template_path`` or auto-discovery), otherwise the
        layout is built programmatically; the charter geometry/styling is then enforced.
        """
        project = QgsProject.instance()
        manager = project.layoutManager()

        existing = manager.layoutByName(layout_name)
        if existing:
            manager.removeLayout(existing)

        layout = QgsPrintLayout(project)
        loaded = False
        tpl = template_path or (cls.find_charter_template() if use_template else None)
        if tpl and os.path.isfile(tpl):
            loaded = cls._load_template(layout, tpl)
            if not loaded:
                layout = QgsPrintLayout(project)
        if not loaded:
            layout.initializeDefaults()
        layout.setName(layout_name)
        layout.setCustomProperty("cad_suite/charter_source", tpl if loaded else "programmatic")

        cls._apply_charter(layout, project, project_title, author, client)

        manager.addLayout(layout)
        return layout

    @classmethod
    def create_cad_a4_layout(
        cls,
        layout_name: str = "CAD_Sheet_A4",
        project_title: str = "Plan CAO A4",
        author: str = "Mohamed Wael JOUINI",
        client: str = "Maître d'ouvrage",
    ) -> Optional[QgsPrintLayout]:
        """
        Create a standardized A4 Landscape (297 x 210 mm) CAD layout.
        """
        project = QgsProject.instance()
        manager = project.layoutManager()

        existing = manager.layoutByName(layout_name)
        if existing:
            manager.removeLayout(existing)

        layout = QgsPrintLayout(project)
        layout.initializeDefaults()
        layout.setName(layout_name)

        # Page A4 Landscape: 297 x 210 mm
        page = layout.pageCollection().pages()[0]
        page.setPageSize(QgsLayoutSize(297, 210, _mm()))

        # Viewport
        map_item = QgsLayoutItemMap(layout)
        map_item.attemptMove(QgsLayoutPoint(10, 10, _mm()))
        map_item.attemptResize(QgsLayoutSize(277, 155, _mm()))
        map_item.setFrameEnabled(True)
        map_item.setLayers(project.layerTreeRoot().layerOrder())
        map_item.setCrs(project.crs())
        extent = cls._project_layers_extent(project)
        if extent is not None:
            map_item.zoomToExtent(extent)
        layout.addLayoutItem(map_item)

        # Cartouche
        today_str = datetime.now().strftime("%d/%m/%Y")
        tb_label = QgsLayoutItemLabel(layout)
        tb_label.setText(
            f"<b>{client}</b> - {project_title}<br>"
            f"Auteur : {author} | Date : {today_str} | SCR : {project.crs().authid()}"
        )
        tb_label.setMode(QgsLayoutItemLabel.ModeHtml)
        tb_label.attemptMove(QgsLayoutPoint(130, 172, _mm()))
        tb_label.attemptResize(QgsLayoutSize(155, 26, _mm()))
        tb_label.setFrameEnabled(True)
        layout.addLayoutItem(tb_label)

        manager.addLayout(layout)
        return layout


# For backward compatibility
create_cad_a3_layout = CadLayoutTemplateManager.create_cad_a3_layout
create_cad_a4_layout = CadLayoutTemplateManager.create_cad_a4_layout
