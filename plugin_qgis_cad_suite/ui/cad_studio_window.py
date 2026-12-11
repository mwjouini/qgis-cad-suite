# -*- coding: utf-8 -*-
"""
QGIS CAD Suite - CAD Studio workspace window (CadStudioMainWindow).

A drafting workspace that feels like a CAD application but behaves like QGIS:
- Ribbon (CadRibbonWidget) with grouped panels, rich tooltips and compact mode.
- Map canvas kept in sync with the QGIS layer tree through
  QgsLayerTreeMapCanvasBridge; the active layer of the studio's layer tree is
  the drawing target (shown in the status bar and the ribbon).
- Object snapping uses the project's QGIS snapping configuration.
- Floating command line with autocomplete, history and clickable options,
  plus dynamic input near the cursor.
- Theme: follows the QGIS palette by default; an optional "CAD dark" mode is
  applied to this window only (never to the whole QGIS application).
- Every signal / shortcut / map tool is released in :meth:`teardown`.
"""

import os
import webbrowser
from typing import Optional

from qgis.core import (
    QgsProject,
    QgsPointXY,
    QgsRectangle,
    QgsLayerTreeModel,
    QgsVectorLayer,
    QgsRasterLayer,
)
from qgis.gui import (
    QgsMapCanvas,
    QgsLayerTreeView,
    QgsMapToolPan,
    QgsMapToolZoom,
)

from ..compat import (
    QtWidgets,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QAction,
    QIcon,
    QLabel,
    QPushButton,
    QComboBox,
    QFrame,
    QMenu,
    QStackedWidget,
    QStatusBar,
    QColor,
    QPalette,
    QPixmap,
    QPainter,
    QPen,
    Qt,
    QFileDialog,
    QMessageBox,
    QDialog,
    QApplication,
    QEvent,
    QSizePolicy,
    exec_dialog,
    exec_menu,
    get_dock_area_left,
    get_dock_area_right,
    qenum,
    tr,
    safe_disconnect,
    is_deleted,
)

from .cad_ribbon import CadRibbonWidget
from .cad_canvas_widgets import (
    CadDrawingTabBar,
    CadLayoutTabBar,
    CadCanvasHud,
    CadCompassWidget,
    CadNavigationBar,
    CadUcsIconWidget,
    CadModernStatusBar,
    CadDynamicInput,
)
from .cad_floating_cli import CadFloatingCommandLine
from .properties_dock import CadLayerManagerPanel, CadPropertiesDock
from .cad_map_tool import CadMapTool
from .cad_icons import CadIconFactory
from . import cad_theme
from ..interop.cad_crs_dialog import CadCrsImportDialog

_SETTINGS_CAD_DARK = "qgis_cad_suite/studio_cad_dark"
_CAD_CANVAS_DARK = cad_theme.qcolor("canvas", True)    # kept for compatibility
_CAD_CANVAS_LIGHT = cad_theme.qcolor("canvas", False)


class CadStudioMainWindow(QMainWindow):
    """Dedicated CAD drafting window integrated with the QGIS project."""

    def __init__(self, plugin, parent=None):
        super().__init__(parent)
        self.setObjectName("CadStudioMainWindow")
        self.plugin = plugin
        self.project = QgsProject.instance()
        self.iface = getattr(plugin, "iface", None)
        self._connections = []
        self._torn_down = False
        self._watched_layer = None
        self._theme_busy = False

        self.setWindowTitle(tr("QGIS CAD Suite — Studio de dessin CAO/SIG"))
        self.resize(1280, 800)
        self.setMinimumSize(320, 240)

        icon_path = os.path.join(self.plugin.plugin_dir, "icon.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        # Theme: Auto (follows the QGIS palette, default) / Sombre / Clair,
        # shared through cad_theme.theme_manager() and applied to this window only.
        self._migrate_legacy_theme_setting()
        self._theme_applied = False
        try:
            self.cad_dark = bool(cad_theme.is_dark_theme())
        except Exception:
            self.cad_dark = True

        # CAD state flags (full AutoCAD 2025 status bar parity)
        self.is_dark_theme = self.cad_dark      # canvas background is dark
        self.is_clean_screen = False
        self._clean_screen_restore = {}
        self.mode_grid = True
        self.mode_ortho = False
        self.mode_polar = False
        self.mode_osnap = True
        self.mode_snap = False
        self.mode_infer = False
        self.mode_otrack = False
        self.mode_dyn = True
        self.mode_lwt = True
        self.mode_trp = False
        self.mode_qp = False
        self.mode_isodraft = False
        self.annotation_scale = "1:100"
        self._active_drawing_name = "Dessin1.dwg"
        self._f2_history_open = False
        self._layer_filter_text = ""

        self._setup_ui()
        self._setup_docks()
        self._setup_shortcuts()
        self._connect_signals()
        self._apply_theme()
        self._theme_applied = True
        self._sync_snapping_from_project()
        self._refresh_crs_display()

        # Geometry recovery (multi-monitor safe)
        try:
            from qgis.core import QgsSettings
            s = QgsSettings()
            saved_geom = s.value("qgis_cad_suite/studio_geometry")
            if saved_geom:
                self.restoreGeometry(saved_geom)
            saved_state = s.value("qgis_cad_suite/studio_windowstate")
            if saved_state:
                self.restoreState(saved_state)
            screen = QApplication.primaryScreen()
            if screen:
                avail = screen.availableGeometry()
                if not avail.intersects(self.geometry()) or self.width() < 400 or self.height() < 300:
                    w = min(1280, avail.width() - 40)
                    h = min(800, avail.height() - 40)
                    self.resize(w, h)
                    self.move(avail.center().x() - w // 2, avail.center().y() - h // 2)
                else:
                    if self.height() > avail.height():
                        self.resize(min(self.width(), avail.width()), avail.height() - 20)
                    if self.y() + self.height() > avail.bottom():
                        new_y = max(avail.top(), avail.bottom() - self.height())
                        self.move(self.x(), new_y)
        except Exception:
            pass

        # Start on the QGIS active layer so both windows agree on the target
        try:
            start_layer = self.iface.activeLayer() if self.iface else None
            if isinstance(start_layer, QgsVectorLayer):
                self.set_active_layer(start_layer)
            else:
                self._on_active_layer_changed(self.layer_tree_view.currentLayer())
        except Exception:
            self._on_active_layer_changed(None)

        self._zoom_to_layer_extent_if_needed()
        if self.canvas.extent().isEmpty() or self.canvas.extent().isNull():
            self.canvas.zoomToFullExtent()

    # -------------------------------------------------------------
    # UI construction
    # -------------------------------------------------------------
    def _setup_ui(self):
        central_container = QWidget(self)
        central_container.setObjectName("CadStudioCentral")
        central_container.setMinimumWidth(80)
        central_container.setSizePolicy(
            qenum(QSizePolicy, "Policy", "Expanding"),
            qenum(QSizePolicy, "Policy", "Expanding"),
        )
        self.central_layout = QVBoxLayout(central_container)
        self.central_layout.setContentsMargins(0, 0, 0, 0)
        self.central_layout.setSpacing(0)

        # The ribbon spans the full window width, above the docks (like any
        # ribbon application) instead of being squeezed between them.
        self.ribbon = CadRibbonWidget(self, self)
        self.setMenuWidget(self.ribbon)

        # File tabs: [Home] [Dessin.dwg ×] [+]  (Start page / canvas / new drawing)
        self.drawing_tabs = CadDrawingTabBar(
            on_new_click=self._action_new,
            on_start_click=self._show_start_page,
            on_drawing_click=self._show_drawing_canvas,
            parent=central_container,
        )
        close_btn = getattr(self.drawing_tabs, "btn_dwg1_close", None)
        if hasattr(self.drawing_tabs, "on_close_click"):
            self.drawing_tabs.on_close_click = self._action_close_drawing
        elif close_btn is not None:
            safe_disconnect(close_btn.clicked, owner=close_btn)
            close_btn.clicked.connect(self._action_close_drawing)
        self.central_layout.addWidget(self.drawing_tabs)

        # Workspace stack: index 0 = live CAD canvas (default), index 1 = Start Page
        self.workspace_stack = QStackedWidget(central_container)
        self.workspace_stack.setObjectName("CadWorkspaceStack")
        self.workspace_stack.setMinimumWidth(80)
        self.workspace_stack.setSizePolicy(
            qenum(QSizePolicy, "Policy", "Expanding"),
            qenum(QSizePolicy, "Policy", "Expanding"),
        )

        self.canvas_container = QWidget(self.workspace_stack)
        self.canvas_container.setSizePolicy(
            qenum(QSizePolicy, "Policy", "Expanding"),
            qenum(QSizePolicy, "Policy", "Expanding"),
        )
        self.canvas_container_layout = QVBoxLayout(self.canvas_container)
        self.canvas_container_layout.setContentsMargins(0, 0, 0, 0)
        self.canvas_container_layout.setSpacing(0)

        self.canvas = QgsMapCanvas(self.canvas_container)
        self.canvas.setObjectName("CadStudioCanvas")
        self.canvas.enableAntiAliasing(True)
        self.canvas.setDestinationCrs(self.project.crs())
        self.canvas_container_layout.addWidget(self.canvas)
        # Keep canvas layers in sync with the layer tree (order + visibility)
        self.layer_bridge = None
        try:
            from qgis.gui import QgsLayerTreeMapCanvasBridge
            self.layer_bridge = QgsLayerTreeMapCanvasBridge(self.project.layerTreeRoot(), self.canvas, self)
        except Exception:
            self.canvas.setLayers(self.project.layerTreeRoot().layerOrder())
        self._apply_canvas_theme(dark=self.is_dark_theme)

        # In-canvas overlays
        self.canvas_hud = CadCanvasHud(self.canvas)
        self.canvas_hud.move(10, 10)
        self.compass_widget = CadCompassWidget(self.canvas)
        self.nav_bar = CadNavigationBar(self, self.canvas)
        self.ucs_icon = CadUcsIconWidget(self.canvas)
        self.dyn_input = CadDynamicInput(self.canvas)

        self.floating_cli = CadFloatingCommandLine(self.canvas)
        self.floating_cli.setMinimumWidth(100)
        self.floating_cli.setMaximumWidth(760)
        self.floating_cli.command_submitted.connect(self._handle_cli_input)
        self.floating_cli.command_canceled.connect(self._cancel_active_command)
        # Hidden by default (Ctrl+9 toggles it). It still opens by itself while a command waits for input.
        self.floating_cli.hide()
        self._cli_auto_shown = False
        self.canvas.installEventFilter(self)

        self.workspace_stack.addWidget(self.canvas_container)
        self.start_page = self._create_start_page(self.workspace_stack)
        self.workspace_stack.addWidget(self.start_page)
        self.workspace_stack.setCurrentIndex(0)
        self.central_layout.addWidget(self.workspace_stack, 1)

        self.layout_tabs = CadLayoutTabBar(
            on_model_click=self._on_model_space_selected,
            on_layout_click=self._on_layout_space_selected,
            on_add_layout=self._action_add_layout,
            parent=central_container,
        )
        self.central_layout.addWidget(self.layout_tabs)

        # Status bar spans the whole window (below the docks), like QGIS'.
        self.cad_status_bar = CadModernStatusBar(self, self)
        self._ensure_single_scale_combo()
        self._sync_rust_status_ui()
        qsb = QStatusBar(self)
        qsb.setObjectName("CadStudioStatusBar")
        qsb.setSizeGripEnabled(False)
        qsb.setContentsMargins(0, 0, 0, 0)
        if qsb.layout() is not None:
            qsb.layout().setContentsMargins(0, 0, 0, 0)
        qsb.setSizePolicy(qenum(QSizePolicy, "Policy", "Expanding"), qenum(QSizePolicy, "Policy", "Fixed"))
        qsb.setFixedHeight(32)
        qsb.addPermanentWidget(self.cad_status_bar, 1)
        self.setStatusBar(qsb)
        self.floating_cli.prompt_changed.connect(self.cad_status_bar.set_command_prompt)
        self.floating_cli.prompt_changed.connect(self._on_cli_prompt_changed)
        # Drawing target (active layer) is shown next to the drawing tabs,
        # where there is room for "layer · geometry · edit state".
        self.drawing_tabs.set_right_widget(self.cad_status_bar.lbl_target)

        self.setCentralWidget(central_container)

        # Map tools
        self.cad_map_tool = CadMapTool(self.canvas, self.plugin, parent_window=self)
        self.map_tool = self.cad_map_tool
        self.pan_tool = QgsMapToolPan(self.canvas)
        self.zoom_in_tool = QgsMapToolZoom(self.canvas, False)
        self.zoom_out_tool = QgsMapToolZoom(self.canvas, True)
        self.canvas.setMapTool(self.cad_map_tool)

    def _create_start_page(self, parent) -> QWidget:
        """AutoCAD 2025 Start Tab panel (Quick Start actions + Kernel info)."""
        page = QWidget(parent)
        page.setObjectName("CadStartPage")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(40, 36, 40, 36)
        lay.setSpacing(14)

        lbl_head = QLabel(tr("QGIS CAD Suite 2025 — Démarrage"), page)
        lbl_head.setObjectName("CadStartTitle")
        f_head = lbl_head.font()
        f_head.setPointSize(16)
        f_head.setBold(True)
        lbl_head.setFont(f_head)
        lay.addWidget(lbl_head)

        lbl_sub = QLabel(
            tr("Environnement CAO AutoCAD 2025 natif intégré à QGIS — Dessin 2D, DWG/DXF, OSNAP et interopérabilité SIG."),
            page,
        )
        lbl_sub.setObjectName("CadStartSubtitle")
        lbl_sub.setWordWrap(True)
        lay.addWidget(lbl_sub)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_start_new = btn_new = QPushButton(CadIconFactory.get_icon("new", 18, dark=self.cad_dark), tr("Nouveau dessin (Ctrl+N)"), page)
        btn_new.setObjectName("CadStartPrimaryBtn")
        btn_new.setFixedHeight(36)
        btn_new.clicked.connect(self._action_new)
        btn_row.addWidget(btn_new)

        self.btn_start_open = btn_open = QPushButton(CadIconFactory.get_icon("dwg", 18, dark=self.cad_dark), tr("Importer DWG / DXF (Ctrl+O)"), page)
        btn_open.setObjectName("CadStartActionBtn")
        btn_open.setFixedHeight(36)
        btn_open.clicked.connect(self._action_import_cad)
        btn_row.addWidget(btn_open)

        btn_back = QPushButton(tr("Retourner au dessin actif"), page)
        btn_back.setObjectName("CadStartActionBtn")
        btn_back.setFixedHeight(36)
        btn_back.clicked.connect(self._show_drawing_canvas)
        btn_row.addWidget(btn_back)

        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        self.lbl_start_kernel = QLabel("", page)
        self.lbl_start_kernel.setObjectName("CadStartKernelInfo")
        lay.addWidget(self.lbl_start_kernel)
        lay.addStretch(1)
        return page

    def _show_start_page(self):
        """Switch central workspace view to the Start tab."""
        if hasattr(self, "workspace_stack"):
            self._sync_rust_status_ui()
            self.workspace_stack.setCurrentIndex(1)
        if hasattr(self, "drawing_tabs"):
            if hasattr(self.drawing_tabs, "btn_start"):
                self.drawing_tabs.btn_start.setChecked(True)
            if hasattr(self.drawing_tabs, "btn_dwg1"):
                self.drawing_tabs.btn_dwg1.setChecked(False)

    def _show_drawing_canvas(self):
        """Switch central workspace view back to the live CAD map canvas."""
        if hasattr(self, "workspace_stack"):
            self.workspace_stack.setCurrentIndex(0)
        if hasattr(self, "drawing_tabs"):
            if hasattr(self.drawing_tabs, "btn_start"):
                self.drawing_tabs.btn_start.setChecked(False)
            if hasattr(self.drawing_tabs, "btn_dwg1"):
                self.drawing_tabs.btn_dwg1.setChecked(True)
        self._reposition_overlays()

    def _ensure_single_scale_combo(self):
        """
        Enforce AutoCAD 2025 single-scale-combo rule on CadModernStatusBar
        (idempotent if CadModernStatusBar already unified them).
        Removes any duplicate scale QComboBox + redundant separator while
        preserving both `combo_annotation_scale` and `combo_scale` aliases.
        """
        csb = getattr(self, "cad_status_bar", None)
        if csb is None:
            return
        anno = getattr(csb, "combo_annotation_scale", None)
        scale = getattr(csb, "combo_scale", None)
        if anno is not None and scale is not None and anno is not scale:
            # Ensure unified scale list on the surviving combo
            standard_scales = [
                "1:1", "1:2", "1:5", "1:10", "1:20", "1:50",
                "1:100", "1:200", "1:500", "1:1000", "1:2000", "1:5000",
            ]
            current = anno.currentText() or "1:100"
            anno.blockSignals(True)
            existing = [anno.itemText(i) for i in range(anno.count())]
            if len(existing) < len(standard_scales):
                anno.clear()
                anno.addItems(standard_scales)
            idx = anno.findText(current)
            anno.setCurrentIndex(idx if idx >= 0 else max(0, anno.findText("1:100")))
            anno.blockSignals(False)
            anno.setToolTip(tr("<b>Échelle d'affichage & d'annotation</b> (AutoCAD 2025)"))
            anno.setFixedHeight(22)
            anno.setMinimumWidth(72)
            anno.setMaximumWidth(92)

            # Remove the duplicate scale widget (and its preceding separator if adjacent)
            toggles_lay = getattr(csb, "toggles_layout", None)
            if toggles_lay is not None:
                dup_idx = toggles_lay.indexOf(scale)
                if dup_idx >= 0:
                    toggles_lay.removeWidget(scale)
                    # Remove redundant separator immediately before the duplicate scale combo
                    if dup_idx - 1 >= 0:
                        prev_item = toggles_lay.itemAt(dup_idx - 1)
                        prev_w = prev_item.widget() if prev_item is not None else None
                        if isinstance(prev_w, QFrame) and prev_w.objectName() == "RibbonSeparator":
                            toggles_lay.removeWidget(prev_w)
                            prev_w.setParent(None)
                            prev_w.deleteLater()
            scale.hide()
            scale.setParent(None)
            scale.deleteLater()

            # Alias both attribute names to the single surviving combo
            csb.combo_scale = anno
            csb.combo_anno_scale = anno
            try:
                safe_disconnect(anno.currentTextChanged, self._on_annotation_scale_changed, owner=anno)
            except Exception:
                pass
            anno.currentTextChanged.connect(self._on_unified_scale_changed)

    def _on_unified_scale_changed(self, scale_text: str):
        """Handle scale selection on the single unified status-bar scale combo."""
        if getattr(self.cad_status_bar, "_syncing_scale", False):
            return
        self.annotation_scale = scale_text
        self._on_scale_changed(scale_text)

    def get_rust_engine_status(self) -> dict:
        """Query optional Rust native engine status safely (never raises)."""
        if self.plugin is not None and hasattr(self.plugin, "get_rust_status"):
            try:
                res = self.plugin.get_rust_status()
                if isinstance(res, dict):
                    return res
            except Exception:
                pass
        try:
            from ..core import rust_bridge
            avail = bool(getattr(rust_bridge, "RUST_AVAILABLE", False))
            ver = ""
            if avail:
                for fn_name in ("version", "rust_version", "get_version"):
                    fn = getattr(rust_bridge, fn_name, None)
                    if callable(fn):
                        try:
                            ver = str(fn() or "")
                            break
                        except Exception:
                            pass
            return {"available": avail, "backend": "Rust" if avail else "Python", "version": ver}
        except Exception:
            return {"available": False, "backend": "Python", "version": ""}

    def _sync_rust_status_ui(self):
        """Propagate Rust/Python kernel status to Start page and optional status bar hook."""
        info = self.get_rust_engine_status()
        backend = info.get("backend", "Python")
        ver = info.get("version", "")
        label_txt = f"Moteur géométrique CAO : {backend}" + (f" v{ver}" if ver else " (mode natif compatible)")
        if hasattr(self, "lbl_start_kernel") and self.lbl_start_kernel is not None:
            self.lbl_start_kernel.setText(label_txt)
        csb = getattr(self, "cad_status_bar", None)
        if csb is not None and hasattr(csb, "set_engine_status"):
            try:
                csb.set_engine_status(bool(info.get("available", False)), ver)
            except Exception:
                pass

    def _setup_docks(self):
        left = get_dock_area_left()
        # ("&" would be eaten as a mnemonic in Qt6 dock titles)
        self.layers_dock = QtWidgets.QDockWidget(tr("Calques CAO · SIG"), self)
        self.layers_dock.setObjectName("CadStudioLayersDock")

        # AutoCAD Layer Properties Manager bound live to the QGIS layer tree
        # (never an empty void: default layer "0" + empty-state card).
        self.layer_manager = CadLayerManagerPanel(self.project, self.layers_dock)
        self.layer_manager.layer_activated.connect(self.set_active_layer)
        self.layer_manager.new_layer_requested.connect(self._action_new)
        self.layer_manager.import_requested.connect(self._action_import_cad)
        self.layer_manager.delete_layer_requested.connect(self._confirm_delete_layer)
        self.layer_manager.message.connect(self._log)

        # Native QGIS layer tree ("SIG" page): order, groups, legend. Its current
        # layer is the studio drawing target.
        self.layer_tree_view = QgsLayerTreeView(self.layer_manager)
        self.layer_tree_view.setObjectName("CadStudioLayerTreeView")
        self.layer_tree_model = QgsLayerTreeModel(self.project.layerTreeRoot(), self)
        for flag in ("AllowNodeReorder", "AllowNodeRename", "AllowNodeChangeVisibility", "ShowLegendAsTree", "UseTextFormatting"):
            try:
                self.layer_tree_model.setFlag(qenum(QgsLayerTreeModel, "Flag", flag))
            except Exception:
                pass
        self.layer_tree_view.setModel(self.layer_tree_model)
        self.layer_manager.set_gis_view(self.layer_tree_view)

        # Backward-compatible aliases (older code / tests)
        self.cad_layer_tree = self.layer_manager.tree
        self.layer_view_stack = self.layer_manager.stack
        self.txt_layer_filter = self.layer_manager.filter_edit
        self.btn_layer_new = self.layer_manager.btn_new
        self.btn_layer_current = self.layer_manager.btn_current
        self.btn_layer_freeze = self.layer_manager.btn_freeze
        self.btn_layer_lock = self.layer_manager.btn_lock
        self.btn_layer_delete = self.layer_manager.btn_delete
        self.btn_layer_sig_mode = self.layer_manager.btn_gis

        self.layers_dock.setWidget(self.layer_manager)
        self.layers_dock.setMinimumWidth(80)
        self.addDockWidget(left, self.layers_dock)

        self.prop_dock = CadPropertiesDock(self)
        self.prop_dock.setObjectName("CadStudioPropertiesDock")
        self.prop_dock.setMinimumWidth(80)
        self.prop_dock.quick_select_requested.connect(self._action_quick_select)
        self.prop_dock.edit_failed.connect(self._log)
        self.prop_dock.property_edited.connect(self._on_property_edited)
        self.addDockWidget(get_dock_area_right(), self.prop_dock)
        self.prop_dock.setVisible(True)

        self.resizeDocks([self.layers_dock, self.prop_dock], [240, 260], qenum(Qt, "Orientation", "Horizontal"))
        self._refresh_cad_layer_tree()

    def _log(self, text: str):
        cli = getattr(self, "floating_cli", None)
        if cli is not None and not is_deleted(cli):
            cli.append_log(text)

    def _on_property_edited(self, layer, fid, field, value):
        self._log(tr("Propriété « {0} » = {1} (entité {2}, {3}) — Ctrl+Z pour annuler.").format(
            field, "" if value is None else value, fid, layer.name()))

    def _swatch_icon(self, color: QColor) -> QIcon:
        """Crisp 11x11 bordered colour swatch (theme-aware border)."""
        pm = QPixmap(12, 12)
        pm.fill(qenum(Qt, "GlobalColor", "transparent"))
        p = QPainter(pm)
        p.setPen(QPen(cad_theme.qcolor("border_strong", self.cad_dark), 1))
        p.setBrush(color)
        p.drawRect(1, 1, 9, 9)
        p.end()
        return QIcon(pm)

    def _layer_display_color(self, layer) -> QColor:
        """Representative colour of a QGIS vector layer renderer."""
        try:
            rend = layer.renderer()
            if rend is not None and hasattr(rend, "symbol") and rend.symbol() is not None:
                c = rend.symbol().color()
                if c.isValid():
                    return c
        except Exception:
            pass
        return cad_theme.qcolor("text", self.cad_dark)

    def _refresh_cad_layer_tree(self):
        """Refresh the Layer Properties Manager (current layer marked ✓)."""
        mgr = getattr(self, "layer_manager", None)
        if mgr is None or is_deleted(mgr):
            return
        active = None
        try:
            active = self.canvas.currentLayer() or self.layer_tree_view.currentLayer()
        except Exception:
            pass
        mgr.set_active_layer(active)
        self._sync_ribbon_layer_combo_fallback()

    def _sync_ribbon_layer_combo_fallback(self):
        """Ensure ribbon Layers combo displays default Layer '0' instead of an empty blank box."""
        ribbon = getattr(self, "ribbon", None)
        combo = getattr(ribbon, "combo_layers", None) if ribbon is not None else None
        if combo is None:
            return
        try:
            if isinstance(combo, QComboBox) and combo.count() == 0:
                combo.blockSignals(True)
                combo.addItem(self._swatch_icon(cad_theme.qcolor("text", self.cad_dark)), "0")
                combo.setCurrentIndex(0)
                combo.blockSignals(False)
        except Exception:
            pass

    def _selected_cad_layer(self):
        mgr = getattr(self, "layer_manager", None)
        return mgr._selected_layer() if mgr is not None else None

    def _on_cad_layer_item_clicked(self, item, column: int):
        self.layer_manager._on_item_clicked(item, column)

    def _on_cad_layer_item_double_clicked(self, item, column: int):
        self.layer_manager._on_item_double_clicked(item, column)

    def _on_layer_filter_changed(self, text: str):
        self.layer_manager.filter_edit.setText(text or "")

    def _toggle_layer_view_mode(self):
        self.layer_manager._on_gis_toggled()

    def _action_layer_set_current(self):
        lyr = self._selected_cad_layer()
        if lyr is not None:
            self.set_active_layer(lyr)

    def _action_layer_toggle_freeze(self):
        lyr = self._selected_cad_layer() or self.canvas.currentLayer()
        if lyr is not None:
            self.layer_manager.toggle_freeze(lyr)
            self.canvas.refresh()

    def _action_layer_toggle_lock(self):
        lyr = self._selected_cad_layer() or self.canvas.currentLayer()
        if isinstance(lyr, QgsVectorLayer):
            self.layer_manager.toggle_lock(lyr)

    def _action_layer_delete(self):
        lyr = self._selected_cad_layer()
        if lyr is not None:
            self._confirm_delete_layer(lyr)

    def _confirm_delete_layer(self, lyr):
        """Remove a layer from the project (asks first when it holds data or edits)."""
        if lyr is None or is_deleted(lyr):
            return
        has_data = False
        try:
            has_data = isinstance(lyr, QgsVectorLayer) and (lyr.featureCount() > 0 or lyr.isModified())
        except Exception:
            pass
        if has_data:
            yes = qenum(QMessageBox, "StandardButton", "Yes")
            no = qenum(QMessageBox, "StandardButton", "No")
            ans = QMessageBox.question(
                self, tr("Supprimer le calque"),
                tr("Retirer « {0} » du projet ? Les modifications non enregistrées seront perdues.").format(lyr.name()),
                yes | no, no)
            if ans != yes:
                return
        name = lyr.name()
        self.project.removeMapLayer(lyr.id())
        self._log(tr("Calque « {0} » retiré du projet.").format(name))

    def _setup_shortcuts(self):
        """
        Studio shortcuts. They use the default Qt.WindowShortcut context, i.e.
        they are only live while the CAD Studio window is active, so F2/F3/F7/F8/
        F10/F11/F12/Ctrl+0... never shadow the QGIS main-window shortcuts.
        """
        from ..compat import QShortcut, QKeySequence
        self._shortcuts = []
        if not QShortcut:
            return
        shortcuts = [
            ("F1", self._action_show_help),
            ("F2", self._toggle_f2_history),
            ("F3", self._toggle_osnap),
            ("F7", self._toggle_grid),
            ("F8", self._toggle_ortho),
            ("F9", self._toggle_snap),
            ("F10", self._toggle_polar),
            ("F11", self._toggle_otrack),
            ("F12", self._toggle_dyn),
            ("Ctrl+0", self._toggle_clean_screen),
            ("Ctrl+1", self._toggle_properties_dock),
            ("Ctrl+9", self._toggle_cli_dock),
            ("Ctrl+L", self._toggle_layers_dock),
            ("Ctrl+Z", self._action_undo),
            ("Ctrl+Y", self._action_redo),
            ("Ctrl+Shift+Z", self._action_redo),
            ("Ctrl+P", self._action_export_pdf),
            ("Ctrl+N", self._action_new),
            ("Ctrl+O", self._action_import_cad),
            ("Ctrl+S", self._action_save),
            ("Alt+Left", self._action_zoom_previous),
            ("Alt+Right", self._action_zoom_next),
            ("Escape", self._on_escape),
        ]
        context = qenum(Qt, "ShortcutContext", "WindowShortcut")
        for key_str, cb in shortcuts:
            sc = QShortcut(QKeySequence(key_str), self)
            sc.setContext(context)
            sc.activated.connect(cb)
            self._shortcuts.append(sc)

    # -------------------------------------------------------------
    # Signals (all tracked so teardown() can release them)
    # -------------------------------------------------------------
    def _connect(self, signal, slot, owner=None):
        """Connect and track; ``owner`` = the emitting QObject (checked before disconnect)."""
        signal.connect(slot)
        self._connections.append((signal, slot, owner))

    def _connect_signals(self):
        self._connect(self.canvas.xyCoordinates, self._on_mouse_coords, self.canvas)
        if hasattr(self.canvas, "rotationChanged"):
            self._connect(self.canvas.rotationChanged, self.compass_widget.set_rotation, self.canvas)
        self._connect(self.canvas.scaleChanged, self._on_canvas_scale_changed, self.canvas)
        self._connect(self.canvas.destinationCrsChanged, self._refresh_crs_display, self.canvas)
        self._connect(self.project.layersAdded, self._on_layers_changed, self.project)
        self._connect(self.project.layersRemoved, self._on_layers_changed, self.project)
        self._connect(self.project.crsChanged, self._on_project_crs_changed, self.project)
        self._connect(self.project.snappingConfigChanged, self._sync_snapping_from_project, self.project)
        if hasattr(self.project, "backgroundColorChanged"):
            self._connect(self.project.backgroundColorChanged, lambda: self._apply_canvas_theme(self.is_dark_theme), self.project)
        self._connect(self.layer_tree_view.currentLayerChanged, self._on_active_layer_changed, self.layer_tree_view)
        try:
            tm = cad_theme.theme_manager()
            self._connect(tm.themeChanged, self._on_theme_changed, tm)
        except Exception:
            app = QApplication.instance()
            if app is not None and hasattr(app, "paletteChanged"):
                self._connect(app.paletteChanged, self._on_app_palette_changed, app)
        btn_theme = getattr(self.cad_status_bar, "btn_theme", None)
        if btn_theme is not None:
            btn_theme.setContextMenuPolicy(qenum(Qt, "ContextMenuPolicy", "CustomContextMenu"))
            self._connect(btn_theme.customContextMenuRequested, self._show_theme_menu, btn_theme)
            btn_theme.setToolTip(btn_theme.toolTip() + "<br>" + tr("Clic droit : Auto / Sombre / Clair"))
        self.ribbon.update_layers_list()
        self._refresh_cad_layer_tree()

    def _disconnect_all(self):
        for entry in self._connections:
            signal, slot = entry[0], entry[1]
            owner = entry[2] if len(entry) > 2 else None
            safe_disconnect(signal, slot, owner=owner)
        self._connections = []
        self._watch_layer(None)

    # -------------------------------------------------------------
    # Theme (scoped to this window: Auto / Sombre / Clair via cad_theme.theme_manager)
    # -------------------------------------------------------------
    @staticmethod
    def _migrate_legacy_theme_setting():
        """One-time migration of the old ``studio_cad_dark`` bool to ``theme_mode``."""
        try:
            from qgis.core import QgsSettings
            s = QgsSettings()
            if s.contains(_SETTINGS_CAD_DARK):
                if not s.contains(getattr(cad_theme, "THEME_SETTINGS_KEY", "qgis_cad_suite/theme_mode")):
                    legacy_dark = s.value(_SETTINGS_CAD_DARK, True, type=bool)
                    cad_theme.set_theme_mode("dark" if legacy_dark else "light")
                s.remove(_SETTINGS_CAD_DARK)
        except Exception:
            pass

    def _build_light_palette(self) -> QPalette:
        """AutoCAD 2025 Light palette (kept for API compatibility)."""
        return cad_theme.cad_light_palette()

    def _studio_extra_qss(self, tok: dict) -> str:
        """Start page rules (tokens only)."""
        return f"""
QWidget#CadStartPage {{
    background: {tok['window']};
    color: {tok['text']};
}}
QLabel#CadStartTitle {{
    color: {tok['text']};
}}
QLabel#CadStartSubtitle, QLabel#CadStartKernelInfo {{
    color: {tok['dim']};
}}
QPushButton#CadStartPrimaryBtn {{
    background: {tok['accent']};
    color: {tok['accent_text']};
    border: 1px solid {tok['accent']};
    border-radius: 3px;
    padding: 4px 14px;
    font-weight: 600;
}}
QPushButton#CadStartPrimaryBtn:hover {{
    background: {tok['accent_hover']};
}}
QPushButton#CadStartActionBtn {{
    background: {tok['panel']};
    color: {tok['text']};
    border: 1px solid {tok['border']};
    border-radius: 3px;
    padding: 4px 14px;
}}
QPushButton#CadStartActionBtn:hover {{
    background: {tok['hover']};
    border-color: {tok['accent']};
}}
"""

    def _apply_theme(self):
        if self._theme_busy:
            return
        self._theme_busy = True
        try:
            self.setPalette(cad_theme.cad_palette(self.cad_dark))
            tok = cad_theme.tokens(self.cad_dark)
            self.setStyleSheet(cad_theme.studio_stylesheet(tok) + self._studio_extra_qss(tok))
            if hasattr(self, "ribbon"):
                try:
                    self.ribbon.refresh_icons()
                except Exception:
                    pass
            for child_attr in ("prop_dock", "floating_cli", "cad_status_bar", "drawing_tabs", "layout_tabs",
                               "layer_manager", "canvas_hud", "dyn_input", "nav_bar"):
                w = getattr(self, child_attr, None)
                if w is not None and not is_deleted(w) and hasattr(w, "apply_theme"):
                    try:
                        w.apply_theme(self.cad_dark)
                    except Exception:
                        pass
            if hasattr(self, "nav_bar") and hasattr(self.nav_bar, "refresh_icons"):
                try:
                    self.nav_bar.refresh_icons(self.cad_dark)
                except Exception:
                    pass
            if hasattr(self, "cad_status_bar"):
                btn = getattr(self.cad_status_bar, "btn_theme", None)
                if btn is not None:
                    btn.blockSignals(True)
                    btn.setChecked(self.cad_dark)
                    btn.blockSignals(False)
            for attr, ic in (("btn_start_new", "new"), ("btn_start_open", "dwg")):
                b = getattr(self, attr, None)
                if b is not None:
                    b.setIcon(CadIconFactory.get_icon(ic, 18, dark=self.cad_dark))
            self._refresh_cad_layer_tree()
            for w in (getattr(self, "compass_widget", None), getattr(self, "ucs_icon", None)):
                if w is not None:
                    w.update()
            if hasattr(self, "canvas_hud"):
                self.canvas_hud.ensurePolished()
                for b in self.canvas_hud.findChildren(QtWidgets.QToolButton):
                    b.ensurePolished()
                self.canvas_hud.adjustSize()
                self._reposition_overlays()
        finally:
            self._theme_busy = False

    def theme_mode(self) -> str:
        """Chosen theme mode: 'auto' | 'dark' | 'light'."""
        try:
            return cad_theme.theme_mode()
        except Exception:
            return "dark" if self.cad_dark else "light"

    def set_theme_mode(self, mode: str):
        """Auto (follow the QGIS palette) / Sombre / Clair — applied live, persisted."""
        try:
            cad_theme.set_theme_mode(mode)
        except Exception:
            pass
        self._on_theme_changed()

    def set_theme(self, dark: bool):
        """Public API to switch between AutoCAD 2025 Dark and Light themes."""
        self._set_cad_dark(bool(dark))

    def _on_theme_changed(self, *args):
        """Live restyle (theme_manager.themeChanged, palette change or explicit switch)."""
        if self._torn_down:
            return
        try:
            dark = bool(cad_theme.is_dark_theme())
        except Exception:
            dark = self.cad_dark
        if dark == self.cad_dark and self._theme_applied:
            return
        self.cad_dark = dark
        self.is_dark_theme = dark
        self._theme_applied = True
        CadIconFactory.clear_cache()
        self._apply_theme()
        self._apply_canvas_theme(dark=self.is_dark_theme)

    def _on_app_palette_changed(self, *args):
        self._on_theme_changed()

    def _set_cad_dark(self, enabled: bool):
        try:
            cad_theme.set_theme_mode("dark" if enabled else "light")
        except Exception:
            pass
        self._on_theme_changed()
        if bool(enabled) != self.cad_dark:   # theme module unavailable: force locally
            self.cad_dark = self.is_dark_theme = bool(enabled)
            CadIconFactory.clear_cache()
            self._apply_theme()
            self._apply_canvas_theme(dark=self.cad_dark)

    def _toggle_theme(self):
        self._set_cad_dark(not self.cad_dark)
        self._log(tr("Thème : {0}").format(tr("AutoCAD 2025 Sombre") if self.cad_dark else tr("AutoCAD 2025 Clair")))

    def _show_theme_menu(self, pos=None):
        """Auto / Sombre / Clair chooser (right-click on the status-bar theme button)."""
        btn = getattr(getattr(self, "cad_status_bar", None), "btn_theme", None)
        menu = QMenu(self)
        cur = self.theme_mode()
        for mode, label in (("auto", tr("Auto (suit QGIS)")), ("dark", tr("Sombre")), ("light", tr("Clair"))):
            act = menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(cur == mode)
            act.triggered.connect(lambda chk=False, m=mode: self.set_theme_mode(m))
        gpos = btn.mapToGlobal(pos) if (btn is not None and pos is not None) else self.cursor().pos()
        exec_menu(menu, gpos)

    def _apply_canvas_theme(self, dark: bool):
        """Dark (#212830) or crisp Light (#F8FAFC) drafting canvas background (theme tokens)."""
        self.canvas.setCanvasColor(cad_theme.qcolor("canvas", bool(dark)))
        self.canvas.refresh()
        for w in (getattr(self, "compass_widget", None), getattr(self, "ucs_icon", None)):
            if w is not None:
                w.update()

    # -------------------------------------------------------------
    # Layout of in-canvas overlays
    # -------------------------------------------------------------
    def eventFilter(self, obj, event):
        if obj is getattr(self, "canvas", None) and event.type() == qenum(QEvent, "Type", "Resize"):
            self._reposition_overlays()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reposition_overlays()

    def _reposition_overlays(self):
        """Keep HUD, compass, WCS icon and floating CLI placed inside the canvas."""
        if not hasattr(self, "canvas"):
            return
        w = self.canvas.width()
        h = self.canvas.height()
        win_w = self.width()
        if w <= 0 or h <= 0:
            if win_w > 0 and hasattr(self, "floating_cli") and not self.floating_cli.isHidden():
                cli_w = max(100, min(760, win_w - 24))
                self.floating_cli.setFixedWidth(cli_w)
            return
        self.canvas_hud.move(10, 8)
        hud_w = self.canvas_hud.width()
        cw = self.compass_widget.width()
        if w < hud_w + cw + 30:
            self.compass_widget.move(10, 10 + self.canvas_hud.height() + 6)
        else:
            self.compass_widget.move(max(6, w - cw - 12), 10)
        if hasattr(self, "nav_bar") and self.nav_bar is not None:
            nb_y = self.compass_widget.y() + self.compass_widget.height() + 8
            if hasattr(self.nav_bar, "dock_right"):
                self.nav_bar.dock_right(nb_y)
            else:
                self.nav_bar.move(max(6, w - self.nav_bar.width() - 14), nb_y)
            self.nav_bar.setVisible(h > nb_y + self.nav_bar.height() + 12)
            self.nav_bar.raise_()
        self.ucs_icon.move(8, max(6, h - self.ucs_icon.height() - 8))

        if hasattr(self, "floating_cli") and not self.floating_cli.isHidden():
            # clamp(520, 62% canvas, 760), never wider than the canvas / window
            eff_w = min(w, max(120, win_w - 24)) if win_w > 0 else w
            cli_w = CadFloatingCommandLine.recommended_width(eff_w)
            self.floating_cli.setFixedWidth(cli_w)
            self.floating_cli.reclamp_drawer()
            cli_x = max(6, int((w - cli_w) / 2))
            cli_y = max(8, h - self.floating_cli.height() - 16)
            self.floating_cli.move(cli_x, cli_y)
            self.floating_cli.raise_()

    # -------------------------------------------------------------
    # GIS integration: active layer, CRS, snapping
    # -------------------------------------------------------------
    def _zoom_to_layer_extent_if_needed(self, layer=None):
        """
        Ensure canvas is zoomed to the active layer extent if the current
        canvas extent is empty, null, or a default placeholder (e.g. 0,0 or -1,1),
        preventing a pitch-black empty canvas.
        """
        if layer is None:
            if hasattr(self, "layer_tree_view") and self.layer_tree_view.currentLayer() is not None:
                layer = self.layer_tree_view.currentLayer()
        if layer is None or is_deleted(layer):
            return

        try:
            lay_ext = layer.extent()
            if lay_ext is None or lay_ext.isEmpty() or lay_ext.isNull():
                return

            cur_ext = self.canvas.extent()
            is_empty_or_default = False
            if cur_ext is None or cur_ext.isEmpty() or cur_ext.isNull():
                is_empty_or_default = True
            elif (
                abs(cur_ext.xMinimum()) < 1.01
                and abs(cur_ext.yMinimum()) < 1.01
                and abs(cur_ext.xMaximum()) < 1.01
                and abs(cur_ext.yMaximum()) < 1.01
            ):
                is_empty_or_default = True
            elif cur_ext.width() <= 1e-4 or cur_ext.height() <= 1e-4:
                is_empty_or_default = True
            elif not cur_ext.intersects(lay_ext):
                is_empty_or_default = True

            if is_empty_or_default:
                w = lay_ext.width()
                h = lay_ext.height()
                mx = max(10.0, w * 0.08)
                my = max(10.0, h * 0.08)
                target_rect = QgsRectangle(
                    lay_ext.xMinimum() - mx,
                    lay_ext.yMinimum() - my,
                    lay_ext.xMaximum() + mx,
                    lay_ext.yMaximum() + my,
                )
                cur_crs = self.canvas.mapSettings().destinationCrs() if hasattr(self.canvas, "mapSettings") else self.project.crs()
                if hasattr(layer, "crs") and layer.crs().isValid():
                    if not cur_crs.isValid() or cur_crs.authid() in ("", "EPSG:4326") or cur_crs != layer.crs():
                        self.canvas.setDestinationCrs(layer.crs())
                        self.project.setCrs(layer.crs())
                self.canvas.setExtent(target_rect)
                self.canvas.refresh()
        except Exception:
            pass

    def set_active_layer(self, layer):
        """Make ``layer`` the drawing target (studio layer tree + canvas)."""
        if layer is None:
            return
        try:
            self.layer_tree_view.setCurrentLayer(layer)
        except Exception:
            pass
        if self.layer_tree_view.currentLayer() is not layer:
            self._on_active_layer_changed(layer)
        self._zoom_to_layer_extent_if_needed(layer)

    _WATCH_SIGNALS = ("selectionChanged", "editingStarted", "editingStopped", "attributeValueChanged",
                       "geometryChanged", "featureDeleted", "afterRollBack", "afterCommitChanges")

    def _watch_layer(self, layer):
        old = self._watched_layer
        if old is not None and not is_deleted(old):
            for sig in self._WATCH_SIGNALS:
                if hasattr(old, sig):
                    safe_disconnect(getattr(old, sig), self._on_watched_layer_changed, owner=old)
        self._watched_layer = None
        if isinstance(layer, QgsVectorLayer):
            for sig in self._WATCH_SIGNALS:
                if hasattr(layer, sig):
                    getattr(layer, sig).connect(self._on_watched_layer_changed)
            self._watched_layer = layer

    def _on_watched_layer_changed(self, *args):
        # Coalesce bursts (undo of 100 features = 100 signals) into one refresh.
        timer = getattr(self, "_watch_timer", None)
        if timer is None:
            from ..compat import QTimer
            timer = self._watch_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(40)
            timer.timeout.connect(self._refresh_watched_layer)
        timer.start()

    def _refresh_watched_layer(self):
        layer = self._watched_layer
        if self._torn_down or layer is None or is_deleted(layer):
            return
        self.cad_status_bar.set_target_layer(layer)
        self.prop_dock.update_from_layer(layer)

    def _on_active_layer_changed(self, layer):
        if layer is not None and is_deleted(layer):
            layer = None
        try:
            self.canvas.setCurrentLayer(layer)
        except Exception:
            pass
        vlayer = layer if isinstance(layer, QgsVectorLayer) else None
        self._watch_layer(vlayer)
        self.cad_status_bar.set_target_layer(vlayer)
        if hasattr(self.ribbon, "set_current_layer"):
            self.ribbon.set_current_layer(vlayer)
        if vlayer is not None:
            self.prop_dock.update_from_layer(vlayer)
            self._zoom_to_layer_extent_if_needed(vlayer)
        else:
            self.prop_dock.update_from_feature(None, None)
        self._refresh_cad_layer_tree()

    def _on_project_crs_changed(self):
        self.canvas.setDestinationCrs(self.project.crs())
        self._refresh_crs_display()

    def _refresh_crs_display(self, *args):
        try:
            crs = self.canvas.mapSettings().destinationCrs()
        except Exception:
            crs = self.project.crs()
        units, decimals = "", 3
        try:
            from qgis.core import QgsUnitTypes
            mu = crs.mapUnits()
            units = QgsUnitTypes.toAbbreviatedString(mu)
            if crs.isGeographic():
                decimals = 6
        except Exception:
            pass
        self.cad_status_bar.set_units(units, decimals)
        self.cad_status_bar.update_crs(crs.authid() if crs.isValid() else "", crs.description() if crs.isValid() else "")

    def _sync_snapping_from_project(self, *args):
        """OSNAP == the project's QGIS snapping configuration."""
        try:
            cfg = self.project.snappingConfig()
            su = self.canvas.snappingUtils()
            if su is not None:
                su.setConfig(cfg)
            self.mode_osnap = bool(cfg.enabled())
            self.cad_status_bar.btn_osnap.setChecked(self.mode_osnap)
            self.cad_status_bar.sync_osnap_from_project()
        except Exception:
            pass

    def _on_canvas_scale_changed(self, scale):
        self.cad_status_bar.sync_scale(scale)

    def _on_mouse_coords(self, pt: QgsPointXY):
        self.cad_status_bar.update_coords(pt.x(), pt.y())

    def _on_layers_changed(self, *args):
        if self.layer_bridge is None:
            self.canvas.setLayers(self.project.layerTreeRoot().layerOrder())
        self.canvas.refresh()
        self.ribbon.update_layers_list()
        if self._watched_layer is not None and is_deleted(self._watched_layer):
            self._watched_layer = None
        if self.layer_tree_view.currentLayer() is None:
            self.cad_status_bar.set_target_layer(None)
        else:
            self._zoom_to_layer_extent_if_needed()
        self._refresh_cad_layer_tree()

    # -------------------------------------------------------------
    # Commands
    # -------------------------------------------------------------
    def _execute_cad_command(self, cmd_name: str):
        """Execute a CAD command through the plugin command engine."""
        if self.canvas.mapTool() is not self.cad_map_tool:
            self.canvas.setMapTool(self.cad_map_tool)
        if hasattr(self.plugin, "execute_command"):
            self.plugin.execute_command(cmd_name)
        elif hasattr(self.plugin, "execute_command_name"):
            self.plugin.execute_command_name(cmd_name)

    def _handle_cli_input(self, text: str):
        if self.plugin is not None:
            self.plugin.handle_command_line_input(text)

    def _cancel_active_command(self):
        if self.plugin is not None:
            self.plugin.cancel_active_command()
        self.floating_cli.reset_prompt()
        self.dyn_input.hide()

    def _on_escape(self):
        """Esc: cancel command, else clear selection, else back to the CAD cursor."""
        cmd = getattr(self.plugin, "active_command", None)
        if cmd is not None and getattr(cmd, "is_active", False):
            self._cancel_active_command()
            self.floating_cli.append_log("*" + tr("Annuler") + "*")
            return
        layer = self.canvas.currentLayer()
        if layer is not None and hasattr(layer, "selectedFeatureCount") and layer.selectedFeatureCount() > 0:
            layer.removeSelection()
            self.floating_cli.append_log(tr("Sélection effacée."))
            return
        if self.canvas.mapTool() is not self.cad_map_tool:
            self.canvas.setMapTool(self.cad_map_tool)
        self.floating_cli.reset_prompt()

    # -------------------------------------------------------------
    # Model / layout space
    # -------------------------------------------------------------
    def _on_model_space_selected(self):
        self._show_drawing_canvas()
        self._apply_canvas_theme(dark=self.is_dark_theme)
        self.canvas.setMapTool(self.cad_map_tool)
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "set_model_space"):
            self.cad_status_bar.set_model_space(True)
        self.floating_cli.append_log(tr("Espace objet (Model)."))

    def _on_layout_space_selected(self, template_name: str):
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "set_model_space"):
            self.cad_status_bar.set_model_space(False)
        self.floating_cli.append_log(tr("Génération de la présentation papier ({0})…").format(template_name))
        if "a4" in str(template_name).lower():
            self._action_create_layout_a4()
        else:
            self._action_create_layout_a3()

    # -------------------------------------------------------------
    # Menu & ribbon action callbacks
    # -------------------------------------------------------------
    def _action_new(self):
        """Create a new CAD drafting vector layer with full CAD/GIS attribute schema."""
        from qgis.core import QgsVectorLayer
        from ..compat import QInputDialog

        drawing_name, ok = QInputDialog.getText(
            self, tr("Nouveau Dessin CAO"), tr("Nom du calque de dessin :"), text="Dessin_CAO_1"
        )
        if not ok:
            return  # user cancelled: do not create a layer anyway
        drawing_name = (drawing_name or "").strip() or "Dessin_CAO_1"

        crs_auth = self.project.crs().authid() or "EPSG:2154"
        uri = (
            f"LineString?crs={crs_auth}"
            f"&field=cad_id:string&field=Layer:string&field=Color:string"
            f"&field=Linetype:string&field=Lineweight:double&field=Elevation:double"
            f"&field=Cad_Type:string&field=Entity_Type:string&field=Text:string"
            f"&field=Note:string&field=Arrowhead:string&field=GIS_Ref:string"
            f"&field=Length_m:double&field=Area_m2:double"
        )
        layer = QgsVectorLayer(uri, drawing_name, "memory")
        if layer.isValid():
            from ..interop.cad_import_export import CadInteropManager
            CadInteropManager.apply_cad_symbology(layer, "LineString")
            self.project.addMapLayer(layer)
            layer.startEditing()
            self.set_active_layer(layer)
            self.canvas.setMapTool(self.map_tool)
            if hasattr(self, "drawing_tabs"):
                self.drawing_tabs.set_drawing_title(f"{drawing_name}.dwg")
            self._active_drawing_name = f"{drawing_name}.dwg"
            self.setWindowTitle(f"QGIS CAD Suite 2025 - [{self._active_drawing_name}]")
            if hasattr(self, "ribbon") and hasattr(self.ribbon, "lbl_title"):
                self.ribbon.lbl_title.setText(f"QGIS CAD Suite 2025 — [{self._active_drawing_name}]")
            self._show_drawing_canvas()
            self._refresh_cad_layer_tree()
            self.floating_cli.append_log(f"Nouveau calque CAO créé : {drawing_name} ({crs_auth}). Mode dessin actif.")
        else:
            QMessageBox.critical(self, "Erreur", "Impossible d'initialiser le nouveau calque CAO.")

    def _action_save(self):
        self.project.write()
        self.floating_cli.append_log("Projet sauvegardé.")

    def _action_undo(self):
        """Undo through the layer's QGIS undo stack (or plugin transaction manager)."""
        layer = self.canvas.currentLayer()
        stack = layer.undoStack() if isinstance(layer, QgsVectorLayer) and layer.isEditable() else None
        if stack is not None and stack.canUndo():
            text = stack.undoText()
            stack.undo()
            self.canvas.refresh()
            self.floating_cli.append_log(tr("Annuler : {0}").format(text) if text else tr("Annuler"))
            return
        tm = getattr(self.plugin, "transaction_manager", None)
        if tm is not None and hasattr(tm, "undo_last") and tm.undo_last():
            self.canvas.refresh()
            self.floating_cli.append_log(tr("Annuler"))
            return
        self.floating_cli.append_log(tr("Rien à annuler sur la couche active."))

    def _action_redo(self):
        layer = self.canvas.currentLayer()
        stack = layer.undoStack() if isinstance(layer, QgsVectorLayer) and layer.isEditable() else None
        if stack is not None and stack.canRedo():
            text = stack.redoText()
            stack.redo()
            self.canvas.refresh()
            self.floating_cli.append_log(tr("Rétablir : {0}").format(text) if text else tr("Rétablir"))
            return
        tm = getattr(self.plugin, "transaction_manager", None)
        if tm is not None and hasattr(tm, "redo_last") and tm.redo_last():
            self.canvas.refresh()
            self.floating_cli.append_log(tr("Rétablir"))
            return
        self.floating_cli.append_log(tr("Rien à rétablir sur la couche active."))

    def _action_set_pan(self):
        self.canvas.setMapTool(self.pan_tool)

    def _action_import_cad(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Importer un fichier CAO (AutoCAD DXF / DWG)",
            "",
            "Tous les fichiers CAO (*.dxf *.dwg);;AutoCAD DWG (*.dwg);;AutoCAD DXF (*.dxf);;Tous les fichiers (*.*)",
        )
        if not file_path:
            return

        # Show intelligent CRS selection & confirmation dialog with manual override
        dlg = CadCrsImportDialog(file_path, self.project.crs(), self)
        accepted_code = getattr(QDialog.DialogCode, "Accepted", 1) if hasattr(QDialog, "DialogCode") else 1
        if exec_dialog(dlg) != accepted_code:
            return

        is_conversion = dlg.is_conversion_mode()
        source_crs = dlg.source_crs()
        target_crs = dlg.target_crs() if is_conversion else None
        effective_crs = target_crs if is_conversion else source_crs
        output_gpkg = dlg.output_gpkg_path()

        if dlg.should_update_project() or is_conversion:
            self.project.setCrs(effective_crs)
            self.canvas.setDestinationCrs(effective_crs)
            if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "set_crs"):
                self.cad_status_bar.set_crs(effective_crs.authid())

        base_name = os.path.basename(file_path)
        mode_str = f"Reprojection vers {effective_crs.authid()}" if is_conversion else f"Conservation {source_crs.authid()}"
        self.floating_cli.append_log(f"Importation CAO en cours pour : {base_name} ({mode_str})...")

        from ..interop.cad_import_export import CadImportExport
        importer = CadImportExport(self.project)
        layers = importer.import_cad_drawing(
            file_path,
            target_crs=source_crs,
            reproject_to_crs=target_crs if is_conversion else None,
            output_gpkg=output_gpkg,
        )

        if layers:
            # Synchronize canvas layers with project (including grouped CAD layers)
            visible_layers = [l.layer() for l in self.project.layerTreeRoot().findLayers() if l.layer() and l.isVisible()]
            for lyr in layers:
                if lyr not in visible_layers:
                    visible_layers.insert(0, lyr)
            self.canvas.setLayers(visible_layers)
            self.canvas.setDestinationCrs(effective_crs)

            # Update Drawing Tab text and Titles
            if hasattr(self, "drawing_tabs") and hasattr(self.drawing_tabs, "set_drawing_title"):
                self.drawing_tabs.set_drawing_title(base_name)
            self.setWindowTitle(f"QGIS CAD Suite 2025 - [{base_name}]")
            if hasattr(self, "ribbon") and hasattr(self.ribbon, "lbl_title"):
                self.ribbon.lbl_title.setText(f"QGIS CAD Suite 2025 - [{base_name}]")

            # Calculate total features and bounding box
            total_features = 0
            combined_extent = None
            for lyr in layers:
                total_features += max(0, lyr.featureCount())
                if combined_extent is None:
                    combined_extent = QgsRectangle(lyr.extent())
                else:
                    combined_extent.combineExtentWith(lyr.extent())

            if combined_extent and not combined_extent.isEmpty():
                margin_x = combined_extent.width() * 0.15 if combined_extent.width() > 0 else 10.0
                margin_y = combined_extent.height() * 0.15 if combined_extent.height() > 0 else 10.0
                zoomed_rect = QgsRectangle(
                    combined_extent.xMinimum() - margin_x,
                    combined_extent.yMinimum() - margin_y,
                    combined_extent.xMaximum() + margin_x,
                    combined_extent.yMaximum() + margin_y,
                )
                self.canvas.setExtent(zoomed_rect)
            else:
                self.canvas.zoomToFullExtent()

            self.canvas.refresh()
            self.layer_tree_view.setCurrentLayer(layers[0])
            self._zoom_to_layer_extent_if_needed(layers[0])

            gpkg_note = f"\n• Stockage : Base GeoPackage persistante ({os.path.basename(output_gpkg)})" if output_gpkg else "\n• Stockage : Calques virtuels en mémoire"
            mode_msg = (
                f"• Mode de projection : Conversion & Reprojection géométrique\n"
                f"• SCR d'origine : {source_crs.authid()} ({source_crs.description()})\n"
                f"• SCR de destination : {effective_crs.authid()} ({effective_crs.description()})\n"
            ) if is_conversion else (
                f"• Mode de projection : Conservation du système natif\n"
                f"• SCR appliqué : {effective_crs.authid()} ({effective_crs.description()})\n"
            )

            QMessageBox.information(
                self,
                "Importation CAO Réussie",
                f"Dessin CAO importé avec succès !\n\n"
                f"• Fichier : {base_name}\n"
                f"• Calques créés : {len(layers)}\n"
                f"• Entités géométriques : {total_features}\n"
                f"{mode_msg}{gpkg_note}\n\n"
                f"La vue a été automatiquement cadrée sur votre dessin.",
            )
            self.floating_cli.append_log(
                f"Import CAO réussi : {base_name} ({len(layers)} calques, {total_features} entités, {effective_crs.authid()})."
            )
        else:
            from ..interop.cad_import_export import CadInteropManager
            err = getattr(CadInteropManager, "last_error", "") or ""
            detail = err or (
                "• Pour les fichiers DWG : assurez-vous que ODA File Converter est installé ou convertissez au format DXF.\n"
                "• Pour les fichiers DXF : vérifiez que le fichier contient des entités graphiques valides."
            )
            QMessageBox.warning(
                self,
                "Échec de l'importation CAO",
                f"Impossible d'extraire les entités du dessin CAO :\n{base_name}\n\n{detail}",
            )
            self.floating_cli.append_log(f"Échec import CAO : {base_name}" + (f" — {err}" if err else ""))

    def _action_export_dxf(self):
        file_path, _ = QFileDialog.getSaveFileName(
            self, "Exporter vers DXF", "Dessin1.dxf", "Fichiers DXF (*.dxf)"
        )
        if file_path:
            from ..interop.cad_import_export import CadImportExport
            from ..interop.cad_import_export import CadInteropManager
            exporter = CadImportExport(self.project)
            ok = exporter.export_to_dxf(file_path, self.canvas.layers())
            if ok:
                self.floating_cli.append_log(f"Exportation DXF réussie : {file_path}")
            else:
                err = getattr(CadInteropManager, "last_error", "") or tr("Échec de l'export DXF.")
                self.floating_cli.append_log(tr("Échec de l'export DXF : {0}").format(err))
                QMessageBox.warning(self, tr("Export DXF"), err)

    def _action_export_pdf(self):
        file_path, _ = QFileDialog.getSaveFileName(
            self, "Tracer / Exporter Plan PDF", "Plan_CAD.pdf", "Documents PDF (*.pdf)"
        )
        if file_path:
            from ..interop.cad_import_export import CadImportExport
            exporter = CadImportExport(self.project)
            exporter.export_to_pdf(file_path, "Plan CAO - QGIS CAD Suite")
            self.floating_cli.append_log(f"Plan PDF généré avec cartouche : {file_path}")
            if os.path.exists(file_path):
                webbrowser.open(file_path)

    def _action_import_raster(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Attacher une image raster / orthophoto", "", "Images géoréférencées (*.tif *.tiff *.ecw *.jp2 *.png *.jpg)"
        )
        if file_path:
            rlayer = QgsRasterLayer(file_path, os.path.basename(file_path))
            if rlayer.isValid():
                self.project.addMapLayer(rlayer)
                self.floating_cli.append_log(f"Raster attaché : {os.path.basename(file_path)}")

    def _action_add_geopackage(self):
        """Open or create a GeoPackage database and load CAD/GIS layers."""
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Sélectionner une base GeoPackage CAO / SIG", "", "Bases GeoPackage (*.gpkg)"
        )
        if not file_path:
            return

        import sqlite3
        try:
            conn = sqlite3.connect(file_path)
            c = conn.cursor()
            c.execute("SELECT table_name FROM gpkg_contents WHERE data_type = 'features'")
            tables = [row[0] for row in c.fetchall()]
            conn.close()

            loaded = []
            for tbl in tables:
                lyr = QgsVectorLayer(f"{file_path}|layername={tbl}", tbl, "ogr")
                if lyr.isValid():
                    self.project.addMapLayer(lyr)
                    loaded.append(lyr)

            if loaded:
                self.floating_cli.append_log(f"GeoPackage chargé : {os.path.basename(file_path)} ({len(loaded)} couches).")
                self.canvas.zoomToFullExtent()
                QMessageBox.information(self, "GeoPackage CAO", f"{len(loaded)} couche(s) chargée(s) depuis {os.path.basename(file_path)}.")
            else:
                QMessageBox.warning(self, "GeoPackage", "Aucune couche vectorielle trouvée dans ce GeoPackage.")
        except Exception as e:
            QMessageBox.critical(self, "Erreur GeoPackage", f"Impossible d'ouvrir le GeoPackage : {e}")

    def _action_add_postgis(self):
        """Connect to PostGIS database layers or open QGIS DB Manager."""
        self.floating_cli.append_log("Ouverture du gestionnaire de bases de données PostGIS...")
        opened = False
        if self.iface:
            # 1. Try opening DataSourceManager on postgres page
            if hasattr(self.iface, "openDataSourceManagerPage"):
                try:
                    self.iface.openDataSourceManagerPage("postgres")
                    opened = True
                except Exception:
                    pass
            # 2. Try DB Manager action or PostGIS action on main window
            if not opened and hasattr(self.iface, "mainWindow") and self.iface.mainWindow():
                for act_name in ("mActionDbManager", "mActionAddPostgisLayer"):
                    act = self.iface.mainWindow().findChild(QAction, act_name)
                    if act:
                        act.trigger()
                        opened = True
                        break
        if not opened:
            QMessageBox.information(
                self,
                "Connexion PostGIS CAO / SIG",
                "Gestionnaire de données PostGIS / PostgreSQL :\n\n"
                "• Connectez votre base PostgreSQL/PostGIS dans QGIS (Gestionnaire des sources Ctrl+L).\n"
                "• Vos tables spatiales s'intègrent directement et peuvent être converties en calques CAO avec l'outil 'Convertir SIG en CAO'."
            )

    def _action_add_vector(self):
        """Open generic vector data (Shapefile, GeoJSON, DXF, GeoPackage) into project."""
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Ajouter une couche vectorielle SIG / CAO",
            "",
            "Tous les formats vectoriels (*.shp *.geojson *.gpkg *.kml *.tab *.dxf *.dwg);;Shapefile ESRI (*.shp);;GeoJSON (*.geojson);;GeoPackage (*.gpkg);;Tous les fichiers (*.*)"
        )
        if file_path:
            base_name = os.path.splitext(os.path.basename(file_path))[0]
            lyr = QgsVectorLayer(file_path, base_name, "ogr")
            if lyr.isValid():
                self.project.addMapLayer(lyr)
                self.canvas.zoomToFullExtent()
                self.floating_cli.append_log(f"Couche vectorielle ajoutée : {base_name} ({lyr.featureCount()} entités).")
            else:
                QMessageBox.warning(self, "Erreur couche vectorielle", f"Impossible de charger le fichier :\n{file_path}")

    def _action_convert_gis_to_cad(self):
        """Convert current active GIS layer into a full CAD layer with ByLayer symbology and CAD fields."""
        layer = self.canvas.currentLayer()
        if not isinstance(layer, QgsVectorLayer):
            QMessageBox.warning(self, "Conversion SIG -> CAO", "Veuillez sélectionner une couche vectorielle SIG dans l'arborescence des calques.")
            return

        from ..interop.cad_import_export import CadInteropManager
        cad_lyr = CadInteropManager.convert_gis_to_cad(layer)
        if cad_lyr:
            self.canvas.setCurrentLayer(cad_lyr)
            self.canvas.setMapTool(self.map_tool)
            self.floating_cli.append_log(f"Couche SIG '{layer.name()}' convertie en calque CAO interactif.")
            QMessageBox.information(self, "Conversion Réussie", f"La couche '{layer.name()}' est désormais configurée comme calque CAO avec symbologie ByLayer et champs CAO.")

    def _action_export_cad_gpkg(self):
        """Export all CAD layers into a single persistent GeoPackage database."""
        file_path, _ = QFileDialog.getSaveFileName(
            self, "Exporter les calques CAO vers GeoPackage SIG", "Projet_CAD_SIG.gpkg", "Bases GeoPackage (*.gpkg)"
        )
        if not file_path:
            return
        if not file_path.lower().endswith(".gpkg"):
            file_path += ".gpkg"

        from ..interop.cad_import_export import CadInteropManager
        layers = [l for l in self.project.mapLayers().values() if isinstance(l, QgsVectorLayer)]
        ok = CadInteropManager.export_cad_to_gpkg(layers, file_path)
        if ok:
            self.floating_cli.append_log(f"Dessin CAO exporté vers GeoPackage : {os.path.basename(file_path)}")
            QMessageBox.information(self, "Exportation GeoPackage", f"Exportation réussie vers :\n{file_path}")
        else:
            QMessageBox.warning(self, "Exportation GeoPackage", "Échec de l'exportation vers GeoPackage.")

    def _action_sync_cad_to_gis(self):
        """Synchronize CAD leader notes and modifications back into source GIS layers."""
        from ..interop.cad_import_export import CadInteropManager
        current_layer = self.canvas.currentLayer()
        if not isinstance(current_layer, QgsVectorLayer):
            QMessageBox.warning(self, "Synchronisation CAO -> SIG", "Veuillez sélectionner un calque CAO contenant des repères ou entités liées.")
            return

        summary = CadInteropManager.sync_cad_leaders_to_gis(current_layer)
        updated_count = int(summary)
        skipped_count = getattr(summary, "skipped", 0)
        conflicts = getattr(summary, "conflicts", [])
        errors = getattr(summary, "errors", [])

        details_lines = [
            f"• Entités SIG mises à jour : {updated_count}",
            f"• Entités déjà à jour (inchangées) : {skipped_count}",
        ]
        if conflicts:
            details_lines.append(f"• Avertissements / Conflits : {len(conflicts)}")
        if errors:
            details_lines.append(f"• Erreurs de transaction : {len(errors)}")

        msg = "Rapport de Synchronisation CAO -> SIG :\n\n" + "\n".join(details_lines)
        log_msg = f"Sync CAO -> SIG : {updated_count} màj, {skipped_count} inchangées, {len(conflicts)} conflits, {len(errors)} err."
        self.floating_cli.append_log(log_msg)
        if errors:
            QMessageBox.critical(self, "Erreur Synchronisation CAO -> SIG", msg + "\n\n" + "\n".join(errors[:3]))
        else:
            QMessageBox.information(self, "Synchronisation CAO -> SIG", msg)

    def _action_sync_cad_gis(self):
        """Alias for CAD to GIS synchronization."""
        self._action_sync_cad_to_gis()

    def _action_generate_feature_leaders(self):
        """Intelligently generate CAD annotation leaders with arrows and notes for all features in active GIS layer."""
        from ..interop.cad_import_export import CadInteropManager
        cur = self.canvas.currentLayer()
        if not isinstance(cur, QgsVectorLayer) or not cur.isValid():
            QMessageBox.warning(self, tr("Générer Repères SIG"), tr("Veuillez sélectionner une couche vectorielle SIG active."))
            return

        ldr_layer = CadInteropManager.generate_feature_leaders(cur)
        if ldr_layer and ldr_layer.isValid():
            count = ldr_layer.featureCount()
            msg = tr("Génération terminée : {0} repères CAO créés pour '{1}'.").format(count, cur.name())
            self.floating_cli.append_log(msg)
            QMessageBox.information(self, tr("Générer Repères SIG"), msg)
        else:
            QMessageBox.warning(self, tr("Générer Repères SIG"), tr("Impossible de générer des repères pour cette couche (géométries vides ou invalides)."))

    def _action_layout_manager(self):
        """Safe opening of the QGIS Layout Manager or Layout Designer."""
        try:
            if self.iface and hasattr(self.iface, "showLayoutManager"):
                self.iface.showLayoutManager()
                self.floating_cli.append_log("Gestionnaire de mises en page ouvert.")
                return
            # Fallback when running outside main QGIS GUI or in test
            layouts = self.project.layoutManager().printLayouts()
            layout_names = [l.name() for l in layouts]
            msg = (
                f"Gestionnaire de mises en page CAO :\n\n"
                f"• Mises en page disponibles ({len(layouts)}) : {', '.join(layout_names) if layout_names else 'Aucune'}\n\n"
                f"Voulez-vous générer une nouvelle mise en page ISO A3 avec cartouche technique ?"
            )
            yes = qenum(QMessageBox, "StandardButton", "Yes")
            no = qenum(QMessageBox, "StandardButton", "No")
            res = QMessageBox.question(self, "Gestionnaire de mises en page", msg, yes | no)
            if res == yes:
                self._action_create_layout_a3()
        except Exception as e:
            self.floating_cli.append_log(f"Erreur gestionnaire mises en page : {e}")

    def _action_show_attribute_table(self, layer=None):
        """Open attribute table of current layer (TABLE command)."""
        if layer is None:
            layer = self.canvas.currentLayer()
        if not layer or not isinstance(layer, QgsVectorLayer):
            for lyr in self.project.mapLayers().values():
                if isinstance(lyr, QgsVectorLayer):
                    layer = lyr
                    break
        if not layer:
            QMessageBox.warning(self, "Table des attributs", "Aucun calque vectoriel disponible dans le projet.")
            return

        if self.iface and hasattr(self.iface, "showAttributeTable"):
            self.iface.showAttributeTable(layer)
            self.floating_cli.append_log(f"Table des attributs ouverte pour '{layer.name()}'.")
        else:
            try:
                from qgis.gui import QgsAttributeTableView, QgsAttributeTableModel, QgsAttributeTableFilterModel
                dlg = QDialog(self)
                dlg.setWindowTitle(f"Table des attributs - {layer.name()}")
                dlg.resize(750, 480)
                layout = QVBoxLayout(dlg)
                view = QgsAttributeTableView(dlg)
                model = QgsAttributeTableModel(layer)
                model.loadLayer()
                filter_model = QgsAttributeTableFilterModel(self.canvas, model, view)
                view.setModel(filter_model)
                layout.addWidget(view)
                dlg.setLayout(layout)
                self._table_dlg = dlg
                dlg.show()
                self.floating_cli.append_log(f"Table des attributs ouverte pour '{layer.name()}'.")
            except Exception as e:
                self.floating_cli.append_log(f"TABLE : {e}")

    def _action_calc(self):
        """Open expression calculator / QuickCalc (CALC)."""
        layer = self.canvas.currentLayer()
        opened = False
        try:
            from qgis.gui import QgsExpressionBuilderDialog
            dlg = QgsExpressionBuilderDialog(layer, parent=self)
            dlg.setWindowTitle("Calculatrice Géométrique & Mathématique CAO / SIG")
            if dlg.exec():
                expr = dlg.expressionText()
                if expr:
                    self.floating_cli.append_log(f"Expression calculée : {expr}")
            opened = True
        except Exception:
            pass
        if not opened:
            self._execute_cad_command("CALC")

    def _action_quick_select(self):
        """Open Select by Expression dialog (QSELECT)."""
        layer = self.canvas.currentLayer()
        if not layer or not isinstance(layer, QgsVectorLayer):
            for lyr in self.project.mapLayers().values():
                if isinstance(lyr, QgsVectorLayer):
                    layer = lyr
                    break
        if not layer:
            QMessageBox.warning(self, "Sélection Rapide", "Veuillez sélectionner un calque vectoriel.")
            return

        opened = False
        try:
            from qgis.gui import QgsExpressionSelectionDialog
            dlg = QgsExpressionSelectionDialog(layer, parent=self)
            dlg.setWindowTitle(f"Sélection rapide par expression (QSELECT) - {layer.name()}")
            self._qselect_dlg = dlg
            dlg.show()
            self.floating_cli.append_log(f"Dialogue Sélection par Expression ouvert pour '{layer.name()}'.")
            opened = True
        except Exception:
            pass
        if not opened:
            self._execute_cad_command("QSELECT")

    def _action_north(self):
        """Reset view orientation to true North (0° rotation)."""
        if hasattr(self.canvas, "setRotation"):
            self.canvas.setRotation(0.0)
            self.canvas.refresh()
            self.floating_cli.append_log("Orientation réinitialisée au Nord (0.0°).")

    def _action_units(self):
        """Display drawing units and CRS parameters (UNITS)."""
        self._execute_cad_command("UNITS")

    def _action_show_docs(self):
        readme = os.path.join(self.plugin.plugin_dir, "README.md")
        if os.path.exists(readme):
            webbrowser.open(f"file:///{readme.replace(os.sep, '/')}")
        else:
            webbrowser.open("https://github.com/mwjouini/qgis-cad-suite")

    def _action_show_help(self):
        """F1 shortcut: display AutoCAD command help in CLI."""
        if hasattr(self.plugin, "_display_help"):
            self.plugin._display_help()
        elif hasattr(self, "floating_cli"):
            self.floating_cli.append_log(tr("Aide : tapez HELP ou ? dans la ligne de commande."))

    def _action_show_about(self):
        rust_info = self.get_rust_engine_status()
        kernel_str = rust_info.get("backend", "Python")
        if rust_info.get("version"):
            kernel_str += f" v{rust_info['version']}"
        QMessageBox.about(
            self,
            "À Propos de QGIS CAD Suite 2025",
            "<b>QGIS CAD Suite</b> v0.1.0<br>"
            "Suite CAO professionnelle complète pour QGIS avec interface AutoCAD 2025.<br><br>"
            f"<b>Moteur géométrique :</b> {kernel_str}<br>"
            "<b>Auteur :</b> Mohamed Wael JOUINI<br>"
            "<b>Email :</b> mohamed.wael.jouini@gmail.com<br>"
            "<b>Compatibilité :</b> QGIS 3.22+ à QGIS 4.x (Qt6)<br>"
            "Conçu selon le rapport technique de conception de référence.",
        )

    # -------------------------------------------------------------
    # Status Bar Toggles & F2 Command History
    # -------------------------------------------------------------
    def _toggle_f2_history(self, force_open: Optional[bool] = None):
        """F2: expand / collapse the command-line history drawer (220px, clamped to the canvas)."""
        cli = getattr(self, "floating_cli", None)
        if cli is None:
            return
        if not cli.isVisible():
            cli.show()
        want = (not cli.is_history_expanded()) if force_open is None else bool(force_open)
        cli.set_history_expanded(want)
        self._f2_history_open = want
        cli.focus_input()
        self._reposition_overlays()

    def _toggle_model_paper_space(self):
        """Toggle between Model (Objet) space and Paper presentation space."""
        if hasattr(self, "layout_tabs") and hasattr(self.layout_tabs, "btn_model"):
            if self.layout_tabs.btn_model.isChecked():
                self.layout_tabs._select_layout1()
                if hasattr(self.cad_status_bar, "set_model_space"):
                    self.cad_status_bar.set_model_space(False)
            else:
                self.layout_tabs._select_model()
                if hasattr(self.cad_status_bar, "set_model_space"):
                    self.cad_status_bar.set_model_space(True)

    def _toggle_grid(self):
        self.mode_grid = not self.mode_grid
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_grid"):
            self.cad_status_bar.btn_grid.setChecked(self.mode_grid)
        self.canvas.refresh()
        self.floating_cli.append_log(f"Mode Grille (F7) : {'Activé' if self.mode_grid else 'Désactivé'}")

    def _toggle_infer(self):
        self.mode_infer = not getattr(self, "mode_infer", False)
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_infer"):
            self.cad_status_bar.btn_infer.setChecked(self.mode_infer)
        self.floating_cli.append_log(f"Déduction de contraintes INFER : {'Activé' if self.mode_infer else 'Désactivé'}")

    def _toggle_otrack(self):
        self.mode_otrack = not getattr(self, "mode_otrack", False)
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_otrack"):
            self.cad_status_bar.btn_otrack.setChecked(self.mode_otrack)
        self.floating_cli.append_log(f"Repérage accrochage OTRACK (F11) : {'Activé' if self.mode_otrack else 'Désactivé'}")

    def _toggle_trp(self):
        self.mode_trp = not getattr(self, "mode_trp", False)
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_trp"):
            self.cad_status_bar.btn_trp.setChecked(self.mode_trp)
        self.canvas.refresh()
        self.floating_cli.append_log(f"Transparence TRP : {'Activé' if self.mode_trp else 'Désactivé'}")

    def _toggle_qp(self):
        self.mode_qp = not getattr(self, "mode_qp", False)
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_qp"):
            self.cad_status_bar.btn_qp.setChecked(self.mode_qp)
        self.floating_cli.append_log(f"Propriétés rapides QP : {'Activé' if self.mode_qp else 'Désactivé'}")

    def _toggle_ortho(self):
        self.mode_ortho = not self.mode_ortho
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_ortho"):
            self.cad_status_bar.btn_ortho.setChecked(self.mode_ortho)
        if self.mode_ortho and self.mode_polar:
            self.mode_polar = False
            if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_polar"):
                self.cad_status_bar.btn_polar.setChecked(False)
        self.floating_cli.append_log(f"Mode Orthogonal (F8) : {'Activé' if self.mode_ortho else 'Désactivé'}")

    def _toggle_polar(self):
        self.mode_polar = not self.mode_polar
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_polar"):
            self.cad_status_bar.btn_polar.setChecked(self.mode_polar)
        if self.mode_polar and self.mode_ortho:
            self.mode_ortho = False
            if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_ortho"):
                self.cad_status_bar.btn_ortho.setChecked(False)
        self.floating_cli.append_log(f"Mode Polaire (F10) : {'Activé' if self.mode_polar else 'Désactivé'}")

    def _toggle_osnap(self):
        """OSNAP (F3) toggles the project's QGIS snapping (shared with QGIS)."""
        self.mode_osnap = not self.mode_osnap
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_osnap"):
            self.cad_status_bar.btn_osnap.setChecked(self.mode_osnap)
        try:
            # snappingConfig() returns a copy: it must be written back.
            cfg = self.project.snappingConfig()
            cfg.setEnabled(self.mode_osnap)
            self.project.setSnappingConfig(cfg)
        except Exception:
            pass
        self.floating_cli.append_log(f"Accrochage aux objets (OSNAP F3) : {'Activé' if self.mode_osnap else 'Désactivé'}")

    def _toggle_snap(self):
        self.mode_snap = not getattr(self, "mode_snap", False)
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_snap"):
            self.cad_status_bar.btn_snap.setChecked(self.mode_snap)
        self.floating_cli.append_log(f"Accrochage Grille SNAP (F9) : {'Activé' if self.mode_snap else 'Désactivé'}")

    def _toggle_dyn(self):
        self.mode_dyn = not getattr(self, "mode_dyn", True)
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_dyn"):
            self.cad_status_bar.btn_dyn.setChecked(self.mode_dyn)
        self.floating_cli.append_log(f"Saisie Dynamique DYN (F12) : {'Activé' if self.mode_dyn else 'Désactivé'}")

    def _toggle_lwt(self):
        self.mode_lwt = not getattr(self, "mode_lwt", True)
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_lwt"):
            self.cad_status_bar.btn_lwt.setChecked(self.mode_lwt)
        self.floating_cli.append_log(f"Affichage Épaisseurs de Ligne LWT : {'Activé' if self.mode_lwt else 'Désactivé'}")
        self.canvas.refresh()

    def _toggle_isodraft(self):
        self.mode_isodraft = not getattr(self, "mode_isodraft", False)
        if hasattr(self, "cad_status_bar") and hasattr(self.cad_status_bar, "btn_isodraft"):
            self.cad_status_bar.btn_isodraft.setChecked(self.mode_isodraft)
        self.floating_cli.append_log(f"Mode Dessin Isométrique (ISODRAFT) : {'Activé' if self.mode_isodraft else 'Désactivé'}")

    def _on_scale_changed(self, scale_text: str):
        try:
            val = float(scale_text.replace("1:", "").strip())
            if val > 0 and abs(self.canvas.scale() - val) > 0.5:
                self.canvas.zoomScale(val)
                self.floating_cli.append_log(f"Échelle d'affichage CAO : {scale_text}")
        except Exception:
            pass

    # -------------------------------------------------------------
    # Navigation & View Action Callbacks
    # -------------------------------------------------------------
    def _action_zoom_in(self):
        self.canvas.zoomIn()

    def _action_zoom_out(self):
        self.canvas.zoomOut()

    def _action_zoom_window(self):
        self.canvas.setMapTool(self.zoom_in_tool)
        self.floating_cli.append_log("Zoom Fenêtre actif. Définissez le rectangle d'agrandissement.")

    def _open_existing_layout(self, name: str) -> bool:
        """Open an existing print layout instead of regenerating it (keeps user edits)."""
        try:
            layout = self.project.layoutManager().layoutByName(name)
        except Exception:
            layout = None
        if layout is None:
            return False
        if self.iface:
            self.iface.openLayoutDesigner(layout)
        self._log(tr("Présentation « {0} » ouverte.").format(name))
        return True

    def _action_create_layout_a3(self, *_args, force_new: bool = False):
        if not force_new and self._open_existing_layout("Plan_CAO_A3"):
            return
        from ..styles_layout.layout_templates import CadLayoutTemplateManager
        layout = CadLayoutTemplateManager.create_cad_a3_layout(
            layout_name="Plan_CAO_A3",
            project_title="Plan CAO - Format A3 Paysage"
        )
        if self.iface:
            self.iface.openLayoutDesigner(layout)
        self.floating_cli.append_log("Mise en page technique ISO 7200 format A3 générée.")

    def _action_create_layout_a4(self, *_args, force_new: bool = False):
        if not force_new and self._open_existing_layout("Plan_CAO_A4"):
            return
        from ..styles_layout.layout_templates import CadLayoutTemplateManager
        layout = CadLayoutTemplateManager.create_cad_a4_layout(
            layout_name="Plan_CAO_A4",
            project_title="Plan CAO - Format A4 Paysage"
        )
        if self.iface:
            self.iface.openLayoutDesigner(layout)
        self.floating_cli.append_log("Mise en page technique ISO 7200 format A4 générée.")


    def _action_add_layout(self, *_args):
        """[+] layout tab: new A3 sheet with a unique name (existing sheets are kept)."""
        from ..styles_layout.layout_templates import CadLayoutTemplateManager
        mgr = self.project.layoutManager()
        n = 1
        while mgr.layoutByName(f"Plan_CAO_A3_{n}") is not None:
            n += 1
        name = f"Plan_CAO_A3_{n}"
        layout = CadLayoutTemplateManager.create_cad_a3_layout(layout_name=name, project_title=tr("Plan CAO - Format A3 Paysage"))
        if self.iface and layout is not None:
            self.iface.openLayoutDesigner(layout)
        self._log(tr("Nouvelle présentation « {0} » (A3 paysage).").format(name))

    def _action_close_drawing(self, *_args):
        """File tab ×: leave the drawing (its layers stay in the QGIS project) and show the Start tab."""
        cmd = getattr(self.plugin, "active_command", None)
        if cmd is not None and getattr(cmd, "is_active", False):
            self._cancel_active_command()
        self._show_start_page()
        self._log(tr("Dessin fermé dans l'onglet (les calques restent dans le projet QGIS). "
                     "Cliquez sur l'onglet du dessin pour y revenir."))

    def _action_new_cad_layer(self):
        """Quickly add an active CAD layer with standard schema."""
        self._action_new()

    def _action_annotate_gis_feature(self):
        """Smart CAD-GIS leader: click a GIS feature to attach an arrow with a note."""
        self.floating_cli.append_log(tr("Repère SIG : cliquez sur une entité SIG pour lui associer une flèche avec note."))
        self._execute_cad_command("GISLEADER")

    def _action_check_crs_heuristics(self):
        crs = self.canvas.mapSettings().destinationCrs() if hasattr(self.canvas, "mapSettings") else self.project.crs()
        ext = self.canvas.extent()
        cx = (ext.xMinimum() + ext.xMaximum()) / 2.0
        cy = (ext.yMinimum() + ext.yMaximum()) / 2.0
        try:
            from qgis.core import QgsUnitTypes
            units = QgsUnitTypes.toString(crs.mapUnits())
        except Exception:
            units = str(crs.mapUnits())
        msg = (
            f"<b>{tr('Analyse du système de coordonnées (SCR)')}</b><br><br>"
            f"• {tr('SCR courant')} : <b>{crs.authid() or tr('non défini')}</b> ({crs.description()})<br>"
            f"• {tr('Centre du canevas')} : X={cx:.1f}, Y={cy:.1f}<br>"
            f"• {tr('Unités cartographiques')} : {units}<br><br>"
            f"{tr('Les coordonnées sont analysées pour détecter les projections françaises (CC42..CC50, Lambert-93).')}"
        )
        QMessageBox.information(self, tr("Analyse SCR"), msg)

    def _toggle_layers_dock(self):
        self.layers_dock.setVisible(not self.layers_dock.isVisible())

    def _toggle_properties_dock(self):
        self.prop_dock.setVisible(not self.prop_dock.isVisible())
        if self.prop_dock.isVisible():
            self.prop_dock.update_from_layer(self.canvas.currentLayer())

    def _on_cli_prompt_changed(self, prompt: str):
        """Show the hidden command line while a command needs input; hide it again afterwards."""
        if prompt and self.floating_cli.isHidden():
            self._cli_auto_shown = True
            self.floating_cli.show()
            self._reposition_overlays()
            self.floating_cli.raise_()
        elif not prompt and getattr(self, "_cli_auto_shown", False):
            self._cli_auto_shown = False
            self.floating_cli.hide()

    def _toggle_cli_dock(self):
        self._cli_auto_shown = False
        new_vis = not self.floating_cli.isVisible()
        self.floating_cli.setVisible(new_vis)
        if new_vis:
            self._reposition_overlays()
            self.floating_cli.raise_()
            self.floating_cli.line_edit.setFocus()
        self.cad_status_bar.set_command_prompt(self.floating_cli.lbl_prompt.text() if self.floating_cli.busy else "")

    def _action_zoom_previous(self):
        if hasattr(self.canvas, "zoomToPreviousExtent"):
            self.canvas.zoomToPreviousExtent()
            if self.floating_cli.isVisible():
                self.floating_cli.append_log(tr("Zoom précédent."))

    def _action_zoom_next(self):
        if hasattr(self.canvas, "zoomToNextExtent"):
            self.canvas.zoomToNextExtent()
            if self.floating_cli.isVisible():
                self.floating_cli.append_log(tr("Zoom suivant."))

    def _toggle_clean_screen(self):
        """Clean screen (Ctrl+0): hide ribbon and palettes, restore them afterwards."""
        self.is_clean_screen = not self.is_clean_screen
        widgets = {"ribbon": self.ribbon, "layers": self.layers_dock, "props": self.prop_dock}
        if self.is_clean_screen:
            self._clean_screen_restore = {k: (not w.isHidden()) for k, w in widgets.items()}
            for w in widgets.values():
                w.setVisible(False)
        else:
            for k, w in widgets.items():
                w.setVisible(self._clean_screen_restore.get(k, True))
        if self.floating_cli.isVisible():
            self.floating_cli.append_log(
                tr("Écran propre (Ctrl+0) : {0}").format(tr("activé") if self.is_clean_screen else tr("désactivé")))

    def keyPressEvent(self, event):
        if event.key() == qenum(Qt, "Key", "Key_Escape"):
            self._on_escape()
            event.accept()
            return
        super().keyPressEvent(event)

    # -------------------------------------------------------------
    # Lifecycle
    # -------------------------------------------------------------
    def _on_annotation_scale_changed(self, scale_text: str):
        """Update annotation scale indicator and log to command line."""
        self.annotation_scale = scale_text
        if hasattr(self, "floating_cli"):
            self.floating_cli.append_log(tr("Échelle d'annotation : {0}").format(scale_text))

    def _action_cut(self):
        self._action_copy_clip()
        layer = self.canvas.currentLayer()
        if isinstance(layer, QgsVectorLayer) and layer.selectedFeatureCount() > 0:
            if not layer.isEditable():
                layer.startEditing()
            layer.deleteSelectedFeatures()
            self.canvas.refresh()

    def _action_copy_clip(self):
        layer = self.canvas.currentLayer()
        if isinstance(layer, QgsVectorLayer) and layer.selectedFeatureCount() > 0:
            self._clipboard_features = [f for f in layer.getSelectedFeatures()]
            if hasattr(self, "floating_cli"):
                self.floating_cli.append_log(tr("{0} entité(s) copiée(s) dans le presse-papiers CAO.").format(len(self._clipboard_features)))

    def _action_paste_clip(self):
        feats = getattr(self, "_clipboard_features", None) or []
        layer = self.canvas.currentLayer()
        if not feats or not isinstance(layer, QgsVectorLayer):
            return
        if not layer.isEditable():
            layer.startEditing()
        from qgis.core import QgsFeature
        layer.beginEditCommand(tr("Coller entités CAO"))
        added = 0
        for src in feats:
            nf = QgsFeature(layer.fields())
            nf.setGeometry(src.geometry())
            if layer.addFeature(nf):
                added += 1
        layer.endEditCommand()
        self.canvas.refresh()
        if hasattr(self, "floating_cli"):
            self.floating_cli.append_log(tr("{0} entité(s) collée(s).").format(added))

    def _action_isolate_selected(self):
        layer = self.canvas.currentLayer()
        if isinstance(layer, QgsVectorLayer) and layer.selectedFeatureCount() > 0:
            fids = ",".join(str(fid) for fid in layer.selectedFeatureIds())
            self._isolated_layer_subsets = getattr(self, "_isolated_layer_subsets", {})
            if layer.id() not in self._isolated_layer_subsets:
                self._isolated_layer_subsets[layer.id()] = layer.subsetString()
            layer.setSubsetString(f"$id IN ({fids})")
            self.canvas.refresh()

    def _action_unisolate(self):
        subsets = getattr(self, "_isolated_layer_subsets", {}) or {}
        for lid, prev in list(subsets.items()):
            lyr = self.project.mapLayer(lid)
            if isinstance(lyr, QgsVectorLayer):
                lyr.setSubsetString(prev or "")
        self._isolated_layer_subsets = {}
        self.canvas.refresh()

    def reset_workspace(self):
        """Show the default palettes again (Layers left, Properties right, ribbon)."""
        if self.is_clean_screen:
            self._toggle_clean_screen()
        self.ribbon.setVisible(True)
        self.ribbon.set_collapsed(False)
        for dock, area in ((self.layers_dock, qenum(Qt, "DockWidgetArea", "LeftDockWidgetArea")),
                           (self.prop_dock, get_dock_area_right())):
            dock.setFloating(False)
            self.addDockWidget(area, dock)
            dock.setVisible(True)
        self.resizeDocks([self.layers_dock, self.prop_dock], [220, 260], qenum(Qt, "Orientation", "Horizontal"))

    def _save_window_state(self):
        # Never persist the temporary "clean screen" layout (it would come back
        # with every palette hidden on the next start).
        if self.is_clean_screen:
            self._toggle_clean_screen()
        try:
            from qgis.core import QgsSettings
            s = QgsSettings()
            s.setValue("qgis_cad_suite/studio_geometry", self.saveGeometry())
            s.setValue("qgis_cad_suite/studio_windowstate", self.saveState())
        except Exception:
            pass

    def closeEvent(self, event):
        """
        Closing only hides the studio (it can be reopened instantly from the
        menu); a running command bound to the studio canvas is cancelled.
        Resources are released by :meth:`teardown` on plugin unload.
        """
        self._save_window_state()
        try:
            cmd = getattr(self.plugin, "active_command", None)
            if cmd is not None and getattr(cmd, "is_active", False) and getattr(cmd, "canvas", None) is self.canvas:
                self.plugin.cancel_active_command()
        except Exception:
            pass
        self.dyn_input.hide()
        super().closeEvent(event)

    def teardown(self):
        """Release every connection, shortcut, map tool and canvas item."""
        if self._torn_down:
            return
        self._torn_down = True
        self._save_window_state()
        self._disconnect_all()
        for t_attr in ("_watch_timer",):
            tm = getattr(self, t_attr, None)
            if tm is not None and not is_deleted(tm):
                tm.stop()
        mgr = getattr(self, "layer_manager", None)
        if mgr is not None and not is_deleted(mgr):
            mgr.disconnect_project()
        try:
            self.canvas.removeEventFilter(self)
        except Exception:
            pass
        for sc in getattr(self, "_shortcuts", []):
            safe_disconnect(sc.activated, owner=sc)
            sc.setEnabled(False)
            sc.setParent(None)
            sc.deleteLater()
        self._shortcuts = []
        try:
            for tool in (self.cad_map_tool, self.pan_tool, self.zoom_in_tool, self.zoom_out_tool):
                if tool is not None and self.canvas.mapTool() is tool:
                    self.canvas.unsetMapTool(tool)
            self.cad_map_tool.cleanup()
        except Exception:
            pass
        if self.layer_bridge is not None:
            try:
                self.layer_bridge.deleteLater()
            except Exception:
                pass
            self.layer_bridge = None
        try:
            self.layer_tree_view.setModel(None)
        except Exception:
            pass
        if getattr(self.plugin, "studio_window", None) is self:
            self.plugin.studio_window = None
        # Break the window <-> plugin cycle so neither outlives an unload.
        self.plugin = None
