# -*- coding: utf-8 -*-
"""
QGIS CAD Suite - Main Plugin Class.
Coordinates CAD Engine, AutoCAD-style Command Line Dock, Command Registry,
Editing Transactions, Interoperability, and Canvas interaction tools.
Features:
- Dedicated top-level Menu "QGIS CAD Suite" on the main QGIS MenuBar.
- Dedicated Standalone CAD Studio Workspace Window (CadStudioMainWindow).
"""

import os
from typing import Optional

from qgis.core import (
    QgsMessageLog,
    Qgis,
    QgsVectorLayer,
    QgsProject,
)
from qgis.gui import QgisInterface

# Qt Compatibility Layer (supporting Qt5/QGIS 3.x and Qt6/QGIS 4.x)
from .compat import (
    QCoreApplication,
    QIcon,
    QMenu,
    QAction,
    QMessageBox,
    get_dock_area_bottom,
    get_dock_area_right,
    is_deleted,
    safe_disconnect,
)

# Core CAD modules
from .core.cadengine import CadEngine
from .commands.registry import CommandRegistry
from .commands.base_command import CadCommand
from .edit.transaction_manager import CadTransactionManager
from .crs_units.crs_units import CadCrsUnitsManager
from .styles_layout.dimension_styles import CadDimensionManager
from .styles_layout.hatch_styles import CadHatchManager
from .styles_layout.layout_templates import CadLayoutTemplateManager
from .interop.cad_import_export import CadInteropManager

# UI modules
from .ui.command_line_dock import CadCommandLineDock
from .ui.properties_dock import CadPropertiesDock
from .ui.cad_toolbar import CadToolbarManager
from .ui.cad_map_tool import CadMapTool
from .ui.cad_studio_window import CadStudioMainWindow


class QgisCadSuitePlugin:
    """
    Main plugin coordinator for QGIS CAD Suite.
    Integrates an enterprise-level CAD drafting environment into QGIS.
    """

    PLUGIN_NAME = "QGIS CAD Suite"
    VERSION = "0.1.0"

    def __init__(self, iface: QgisInterface):
        self.iface = iface
        self.canvas = iface.mapCanvas() if iface else None
        self.plugin_dir = os.path.dirname(os.path.abspath(__file__))

        # Core CAD subsystems
        self.cad_engine = CadEngine()
        self.command_registry = CommandRegistry()
        self.transaction_manager = CadTransactionManager(iface)
        self.crs_units_manager = CadCrsUnitsManager()
        self.dimension_manager = CadDimensionManager()
        self.hatch_manager = CadHatchManager()
        self.layout_manager = CadLayoutTemplateManager()
        self.interop_manager = CadInteropManager()

        # State management
        self.active_command: Optional[CadCommand] = None
        self.previous_map_tool = None
        self.last_command_name: Optional[str] = None
        self.recent_commands = []

        # Dedicated Studio Window
        self.studio_window: Optional[CadStudioMainWindow] = None

        # UI elements
        self.cad_menu: Optional[QMenu] = None
        self.command_dock: Optional[CadCommandLineDock] = None
        self.properties_dock: Optional[CadPropertiesDock] = None
        self.toolbar_manager: Optional[CadToolbarManager] = None
        self.map_tool: Optional[CadMapTool] = None
        self._selection_layer = None

    def tr(self, message: str) -> str:
        """Translate message using Qt translation infrastructure."""
        return QCoreApplication.translate("QgisCadSuitePlugin", message)

    def initGui(self):
        """
        Initialize plugin GUI:
        1. Top-level QGIS MenuBar entry "&QGIS CAD Suite".
        2. Action to open full dedicated CAD Studio window.
        3. CAD Toolbar and DockWidgets.
        """
        if self.toolbar_manager is not None or self.cad_menu is not None:
            self.unload()  # initGui() twice without unload(): never duplicate menu/toolbar/docks
        icon_path = os.path.join(self.plugin_dir, "icon.png")
        plugin_icon = QIcon(icon_path) if os.path.exists(icon_path) else QIcon()
        main_window = self.iface.mainWindow() if self.iface else None

        # 1. Interactive canvas tool for the main QGIS canvas
        if self.canvas:
            self.map_tool = CadMapTool(self.canvas, self)

        # 2. Command line dock in the QGIS main window (hidden by default)
        self.command_dock = CadCommandLineDock(main_window)
        self.command_dock.command_submitted.connect(self.handle_command_line_input)
        self.command_dock.command_canceled.connect(self.cancel_active_command)
        if self.iface:
            self.iface.addDockWidget(get_dock_area_bottom(), self.command_dock)
            self.command_dock.setVisible(False)

        # 3. Properties palette dock in the QGIS main window
        self.properties_dock = CadPropertiesDock(main_window)
        if self.iface:
            self.iface.addDockWidget(get_dock_area_right(), self.properties_dock)
            self.properties_dock.setVisible(False)

        # 4. Toolbar + actions (registered in QGIS' shortcut manager)
        if self.iface:
            self.toolbar_manager = CadToolbarManager(self, self.iface)
            self.toolbar_manager.create_toolbar()

        # 5. Top-level menu (re-uses the toolbar actions: one action per
        #    shortcut, so no "ambiguous shortcut" conflicts)
        if main_window is not None:
            self.cad_menu = QMenu(self.tr("&QGIS CAD Suite"), main_window)
            self.cad_menu.setObjectName("mQgisCadSuiteMenu")
            self._populate_top_level_menu(plugin_icon)
            menubar = main_window.menuBar()
            help_menu = None
            try:
                help_menu = self.iface.helpMenu() if hasattr(self.iface, "helpMenu") else None
            except Exception:
                help_menu = None
            if help_menu is not None and hasattr(help_menu, "menuAction") and help_menu.menuAction() in menubar.actions():
                menubar.insertMenu(help_menu.menuAction(), self.cad_menu)
            else:
                menubar.addMenu(self.cad_menu)

        # 6. Keep the Properties palette in sync with the active layer / selection
        if self.iface:
            self.iface.currentLayerChanged.connect(self._on_layer_or_selection_changed)
        self._selection_layer = None

        # Welcome banner in CLI
        self._print_welcome_banner()

        rust_info = self.get_rust_status()
        QgsMessageLog.logMessage(
            f"{self.PLUGIN_NAME} v{self.VERSION} loaded successfully (kernel: {rust_info['backend']}).",
            self.PLUGIN_NAME,
            Qgis.Info,
        )

    def get_rust_status(self) -> dict:
        """Query optional Rust native accelerator status without ever raising."""
        try:
            from .core import rust_bridge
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
            return {
                "available": avail,
                "backend": "Rust" if avail else "Python",
                "version": ver,
            }
        except Exception:
            return {"available": False, "backend": "Python", "version": ""}

    def _populate_top_level_menu(self, plugin_icon: QIcon):
        """Construct entries for the top-level QGIS MenuBar menu."""
        from .ui.cad_icons import CadIconFactory

        def ic(name):
            return CadIconFactory.get_icon(name, 16)

        def run(cmd):
            return lambda checked=False: self.execute_command_name(cmd)

        tb_actions = self.toolbar_manager.actions if self.toolbar_manager else {}

        act_open_studio = QAction(plugin_icon, self.tr("Ouvrir l'espace de travail CAD Studio…"), self.cad_menu)
        act_open_studio.setToolTip(self.tr("Fenêtre dédiée : ruban, ligne de commande, accrochages"))
        act_open_studio.triggered.connect(self.open_cad_studio_window)
        self.cad_menu.addAction(act_open_studio)
        self.cad_menu.addSeparator()

        # Same QAction objects as the toolbar -> a shortcut is bound only once
        for key in ("cmd_dock", "properties"):
            if key in tb_actions:
                self.cad_menu.addAction(tb_actions[key])
        if "cmd_dock" not in tb_actions:
            self.cad_menu.addAction(self.tr("Ligne de commande")).triggered.connect(self.open_main_ui)
            self.cad_menu.addAction(self.tr("Propriétés CAO")).triggered.connect(self.toggle_properties_dock)
        self.cad_menu.addSeparator()

        menu_draw = self.cad_menu.addMenu(ic("line"), self.tr("Dessin"))
        for label, cmd, icon in ((self.tr("Ligne  (LINE / L)"), "LINE", "line"),
                                 (self.tr("Polyligne  (PLINE / PL)"), "PLINE", "polyline"),
                                 (self.tr("Cercle  (CIRCLE / C)"), "CIRCLE", "circle"),
                                 (self.tr("Rectangle  (RECTANG)"), "RECTANGLE", "rectangle")):
            menu_draw.addAction(ic(icon), label).triggered.connect(run(cmd))

        menu_mod = self.cad_menu.addMenu(ic("move"), self.tr("Modification"))
        for label, cmd, icon in ((self.tr("Décaler  (OFFSET / O)"), "OFFSET", "offset"),
                                 (self.tr("Raccord  (FILLET / F)"), "FILLET", "fillet"),
                                 (self.tr("Rotation  (ROTATE / RO)"), "ROTATE", "rotate"),
                                 (self.tr("Échelle  (SCALE / SC)"), "SCALE", "scale"),
                                 (self.tr("Miroir  (MIRROR / MI)"), "MIRROR", "mirror")):
            menu_mod.addAction(ic(icon), label).triggered.connect(run(cmd))

        menu_interop = self.cad_menu.addMenu(ic("sync_cad_gis"), self.tr("Interopérabilité CAO ↔ SIG"))
        menu_interop.addAction(ic("dwg"), self.tr("Importer un dessin DWG/DXF…")).triggered.connect(self._action_import_cad)
        menu_interop.addAction(ic("gis_to_cad"), self.tr("Convertir la couche active en calque CAO…")).triggered.connect(self._action_convert_gis_to_cad)
        menu_interop.addAction(ic("gpkg"), self.tr("Exporter les calques CAO vers GeoPackage…")).triggered.connect(self._action_export_cad_gpkg)
        menu_interop.addAction(ic("dxf"), self.tr("Exporter les couches vers DXF…")).triggered.connect(self._action_export_dxf)
        menu_interop.addAction(ic("plot"), self.tr("Exporter un plan PDF (cartouche A3)…")).triggered.connect(self._action_export_pdf)

        self.cad_menu.addSeparator()
        self.cad_menu.addAction(ic("docs"), self.tr("Documentation & rapport de conception…")).triggered.connect(self._action_show_documentation)
        self.cad_menu.addAction(ic("about"), self.tr("À propos de QGIS CAD Suite…")).triggered.connect(self._action_show_about)

    def open_cad_studio_window(self):
        """
        Open the dedicated CAD Studio QMainWindow.
        Offers a complete standalone workspace window mimicking QGIS / AutoCAD.
        """
        if self.studio_window is not None and is_deleted(self.studio_window):
            self.studio_window = None
        if self.studio_window is None:
            self.studio_window = CadStudioMainWindow(self, self.iface.mainWindow() if self.iface else None)

        self.studio_window.show()
        self.studio_window.raise_()
        self.studio_window.activateWindow()
        return self.studio_window

    def unload(self):
        """
        Remove everything initGui() created. Every step is isolated so one
        failure cannot leave menus / docks / toolbars behind (which would be
        duplicated on the next plugin reload).
        """
        def step(fn):
            try:
                fn()
            except Exception as e:  # pragma: no cover - defensive
                QgsMessageLog.logMessage(f"unload: {e}", self.PLUGIN_NAME, Qgis.Warning)

        # 1. Active command first (it may own rubber bands on either canvas)
        def _cancel():
            if self.active_command is not None and getattr(self.active_command, "is_active", False):
                self.active_command.cancel()
            self.active_command = None
        step(_cancel)

        # 2. Studio window: release its signals / shortcuts / map tools, then delete
        def _studio():
            win = self.studio_window
            self.studio_window = None
            if win is not None and not is_deleted(win):
                win.teardown()
                win.hide()
                win.deleteLater()
            if win is not None:
                # Break Python reference cycles (studio/ribbon/map tool -> plugin) so the
                # plugin and its managers are garbage collected after unload.
                for obj in (getattr(win, "ribbon", None), getattr(win, "cad_map_tool", None), win):
                    if obj is not None and "plugin" in getattr(obj, "__dict__", {}):
                        obj.plugin = None
        step(_studio)

        # 3. Main-canvas map tool: restore the user's previous tool
        def _map_tool():
            canvas = self.canvas
            if canvas is not None and not is_deleted(canvas) and self.map_tool is not None:
                if canvas.mapTool() is self.map_tool:
                    canvas.unsetMapTool(self.map_tool)
                    prev = self.previous_map_tool
                    if prev is not None and not is_deleted(prev) and prev is not self.map_tool:
                        canvas.setMapTool(prev)
            if self.map_tool is not None and not is_deleted(self.map_tool):
                self.map_tool.cleanup()
                # The tool is a child of the canvas: without this it outlives the plugin
                # (and keeps `self` alive through tool.plugin)
                self.map_tool.setParent(None)
                self.map_tool.deleteLater()
            self.map_tool = None
            self.previous_map_tool = None
        step(_map_tool)

        # 4. Signals
        if self.iface:
            step(lambda: safe_disconnect(self.iface.currentLayerChanged, self._on_layer_or_selection_changed, owner=self.iface))
        step(lambda: self._watch_selection(None))

        # 5. Menu
        def _menu():
            if self.cad_menu is not None:
                mw = self.iface.mainWindow() if self.iface else None
                if mw is not None:
                    mw.menuBar().removeAction(self.cad_menu.menuAction())
                self.cad_menu.deleteLater()
            self.cad_menu = None
        step(_menu)

        # 6. Toolbar (+ shortcut-manager registrations)
        def _toolbar():
            if self.toolbar_manager:
                self.toolbar_manager.unload()
            self.toolbar_manager = None
        step(_toolbar)

        # 7. Docks (disconnect our slots first: a queued signal must not reach a dead plugin)
        def _docks():
            cmd_dock = self.command_dock
            if cmd_dock is not None and not is_deleted(cmd_dock):
                safe_disconnect(cmd_dock.command_submitted, self.handle_command_line_input, owner=cmd_dock)
                safe_disconnect(cmd_dock.command_canceled, self.cancel_active_command, owner=cmd_dock)
                if hasattr(cmd_dock, "disconnect_theme"):
                    cmd_dock.disconnect_theme()
            for attr in ("command_dock", "properties_dock"):
                dock = getattr(self, attr)
                if dock is not None and not is_deleted(dock):
                    dock.hide()
                    if self.iface:
                        self.iface.removeDockWidget(dock)
                    dock.setParent(None)
                    dock.deleteLater()
                setattr(self, attr, None)
        step(_docks)

        # 8. Translator installed by classFactory(), so a reload never stacks catalogues
        def _translator():
            from . import _remove_localization
            _remove_localization()
        step(_translator)

        # 9. Drop references to Qt objects / user state so nothing keeps them alive
        self.active_command = None
        self._selection_layer = None
        self.recent_commands = []
        self.last_command_name = None

        QgsMessageLog.logMessage(
            f"{self.PLUGIN_NAME} unloaded.",
            self.PLUGIN_NAME,
            Qgis.Info,
        )

    def open_main_ui(self):
        """Focus or toggle the main Command Line dock widget."""
        if self.command_dock:
            is_vis = self.command_dock.isVisible()
            self.command_dock.setVisible(not is_vis)
            if not is_vis:
                self.command_dock.raise_()
                self.command_dock.focus_input()

    def toggle_properties_dock(self):
        """Toggle visibility of the Properties Palette."""
        if self.properties_dock:
            is_vis = self.properties_dock.isVisible()
            self.properties_dock.setVisible(not is_vis)
            if not is_vis:
                self._update_properties_dock()

    def execute_command(self, command_name: str):
        """
        Start execution of a CAD command specified by name or alias.
        Alias for execute_command_name for API compatibility.
        """
        return self.execute_command_name(command_name)

    def _studio_alive(self) -> bool:
        """True when studio_window exists and its C++ QMainWindow is still alive."""
        return self.studio_window is not None and not is_deleted(self.studio_window)

    def _append_cli_log(self, msg: str):
        """Log a message to both the QGIS command dock and the Studio floating CLI (when alive)."""
        if self.command_dock and not is_deleted(self.command_dock):
            self.command_dock.append_history(msg)
        if self._studio_alive() and getattr(self.studio_window, "floating_cli", None):
            self.studio_window.floating_cli.append_log(msg)

    def execute_command_name(self, command_name: str):
        """
        Start execution of a CAD command specified by name or alias.
        :param command_name: Command name (e.g. 'LINE', 'CIRCLE', 'OFFSET')
        """
        cmd_class = self.command_registry.get_command_class(command_name)
        if not cmd_class:
            msg = f"Unknown command \"{command_name}\". Press F1 or type HELP for list of commands."
            self._append_cli_log(msg)
            return

        # Track canonical command name for Enter/Space repeat-last-command and recent history
        canonical = getattr(cmd_class, "NAME", None) or command_name.strip().upper()
        self.last_command_name = canonical
        self.recent_commands = [canonical] + [c for c in self.recent_commands if c != canonical][:9]

        # Cancel currently active command if any
        if self.active_command and self.active_command.is_active:
            self.active_command.cancel()

        # Activate CAD map tool on appropriate canvas
        if self._studio_alive() and self.studio_window.isVisible():
            if hasattr(self.studio_window, "cad_map_tool") and self.studio_window.cad_map_tool:
                self.studio_window.canvas.setMapTool(self.studio_window.cad_map_tool)
        elif self.canvas and self.map_tool and not is_deleted(self.canvas):
            current = self.canvas.mapTool()
            # Remember the user's GIS tool once, never our own CAD tool
            if current is not None and current is not self.map_tool:
                self.previous_map_tool = current
            self.canvas.setMapTool(self.map_tool)

        # Instantiate and start new command safely
        cmd = cmd_class(self, self.iface)
        self.active_command = cmd
        try:
            cmd.start()
        except Exception as exc:
            self._append_cli_log(f"Command '{canonical}' error: {exc}")
            QgsMessageLog.logMessage(f"Command '{canonical}' failed to start: {exc}", self.PLUGIN_NAME, Qgis.Critical)
            if self.active_command is cmd:
                self.finish_active_command()
            return

        # Focus CLI input only if already explicitly opened by user
        if (
            self._studio_alive()
            and self.studio_window.isVisible()
            and getattr(self.studio_window, "floating_cli", None)
            and self.studio_window.floating_cli.isVisible()
        ):
            self.studio_window.floating_cli.line_edit.setFocus()
        elif self.command_dock and not is_deleted(self.command_dock) and self.command_dock.isVisible():
            self.command_dock.focus_input()

    def handle_command_line_input(self, raw_input: str):
        """
        Interpret user input submitted from the command line.
        Routes to active command if running, otherwise resolves as a new command.
        Empty input (Enter / Space) repeats the last executed command (AutoCAD convention).
        """
        text = raw_input.strip()

        # 1. If an interactive command is actively prompting for input
        if self.active_command and self.active_command.is_active:
            self.active_command.handle_input(text)
            return

        # 2. No command active: empty Enter/Space repeats last command
        if not text:
            if self.last_command_name:
                self.execute_command_name(self.last_command_name)
            return

        upper = text.upper()
        if upper in ("HELP", "?"):
            self._display_help()
            return
        elif upper in ("CLEAR", "CLS"):
            if self.command_dock and not is_deleted(self.command_dock):
                self.command_dock.txt_history.clear()
            if self._studio_alive() and getattr(self.studio_window, "floating_cli", None):
                self.studio_window.floating_cli.history_view.clear()
            return
        elif upper in ("PROPERTIES", "PR", "PROPS", "CH", "MO"):
            if self._studio_alive() and self.studio_window.isVisible() and getattr(self.studio_window, "prop_dock", None):
                dock = self.studio_window.prop_dock
                dock.setVisible(not dock.isVisible())
                if dock.isVisible():
                    dock.raise_()
            else:
                self.toggle_properties_dock()
            return
        elif upper in ("STUDIO", "WORKSPACE", "CAD"):
            self.open_cad_studio_window()
            return
        elif upper in ("LA", "LAYER", "CALQUE") and not self.command_registry.get_command_class(upper):
            if self._studio_alive() and self.studio_window.isVisible() and getattr(self.studio_window, "layers_dock", None):
                dock = self.studio_window.layers_dock
                dock.setVisible(not dock.isVisible())
                if dock.isVisible():
                    dock.raise_()
                return
        elif upper in ("TEXTSCR", "GRAPHSCR") and not self.command_registry.get_command_class(upper):
            if self._studio_alive() and hasattr(self.studio_window, "_toggle_f2_history"):
                self.studio_window._toggle_f2_history(force_open=(upper == "TEXTSCR"))
                return
        elif upper in ("CLEANSCREENON", "CLEANSCREENOFF") and not self.command_registry.get_command_class(upper):
            if self._studio_alive() and hasattr(self.studio_window, "_toggle_clean_screen"):
                want_on = (upper == "CLEANSCREENON")
                if bool(getattr(self.studio_window, "is_clean_screen", False)) != want_on:
                    self.studio_window._toggle_clean_screen()
                return
        elif upper in ("COLORTHEME", "DARKMODE", "LIGHTMODE") and not self.command_registry.get_command_class(upper):
            if self._studio_alive() and hasattr(self.studio_window, "set_theme"):
                if upper in ("DARKMODE", "LIGHTMODE"):
                    try:
                        from .ui.cad_theme import set_theme_mode
                        set_theme_mode("dark" if upper == "DARKMODE" else "light")
                    except Exception:
                        self.studio_window.set_theme(upper == "DARKMODE")
                else:
                    self.studio_window._toggle_theme()
                return
        elif upper in ("U", "UNDO") and not self.command_registry.get_command_class(upper):
            ok = self.transaction_manager.undo_last()
            if not ok and self._studio_alive() and hasattr(self.studio_window, "_action_undo"):
                self.studio_window._action_undo()
                return
            self._append_cli_log("UNDO: dernière opération annulée." if ok else "UNDO: rien à annuler.")
            return
        elif upper == "REDO" and not self.command_registry.get_command_class(upper):
            ok = self.transaction_manager.redo_last()
            if not ok and self._studio_alive() and hasattr(self.studio_window, "_action_redo"):
                self.studio_window._action_redo()
                return
            self._append_cli_log("REDO: dernière opération rétablie." if ok else "REDO: rien à rétablir.")
            return

        self.execute_command_name(upper)

    def cancel_active_command(self):
        """Cancel active command (triggered by Esc key)."""
        if self.active_command and self.active_command.is_active:
            self.active_command.cancel()
        self.finish_active_command()

    def finish_active_command(self):
        """Reset state after a command completes or cancels."""
        self.active_command = None
        if self.command_dock and not is_deleted(self.command_dock):
            self.command_dock.set_prompt(self.tr("Commande :"))
        if self._studio_alive() and getattr(self.studio_window, "floating_cli", None):
            self.studio_window.floating_cli.reset_prompt()
            dyn = getattr(self.studio_window, "dyn_input", None)
            if dyn is not None:
                dyn.hide()
        # Main QGIS canvas: give the user back the GIS tool they were using
        canvas = self.canvas
        prev = self.previous_map_tool
        if (canvas is not None and self.map_tool is not None and not is_deleted(canvas)
                and canvas.mapTool() is self.map_tool and prev is not None and not is_deleted(prev)):
            canvas.setMapTool(prev)
        self.previous_map_tool = None

    def _watch_selection(self, layer):
        """Follow selection changes of the active layer for the Properties palette."""
        old = getattr(self, "_selection_layer", None)
        if old is not None and not is_deleted(old):
            safe_disconnect(old.selectionChanged, self._on_layer_or_selection_changed, owner=old)
        self._selection_layer = None
        if isinstance(layer, QgsVectorLayer):
            layer.selectionChanged.connect(self._on_layer_or_selection_changed)
            self._selection_layer = layer

    def _on_layer_or_selection_changed(self, *args):
        """Update properties dock when layer or selection changes."""
        if self.iface:
            try:
                layer = self.iface.activeLayer()
                if layer is not getattr(self, "_selection_layer", None):
                    self._watch_selection(layer if isinstance(layer, QgsVectorLayer) else None)
            except Exception:
                pass
        if self.properties_dock and self.properties_dock.isVisible():
            self._update_properties_dock()

    def _update_properties_dock(self):
        """Refresh property table from current selection."""
        if not self.iface or not self.properties_dock:
            return
        layer = self.iface.activeLayer()
        if isinstance(layer, QgsVectorLayer):
            self.properties_dock.update_from_layer(layer)
        else:
            self.properties_dock.update_from_feature(None, None)

    def _print_welcome_banner(self):
        """Print AutoCAD-like welcome header in CLI console."""
        if self.command_dock:
            banner = (
                "=================================================================\n"
                f" {self.PLUGIN_NAME} v{self.VERSION} - AutoCAD-like Drafting for QGIS\n"
                " Commands: LINE (L), PLINE (PL), CIRCLE (C), OFFSET (O), FILLET (F)\n"
                " Type 'STUDIO' to open full dedicated CAD workspace window.\n"
                "================================================================="
            )
            self.command_dock.append_history(banner)

    def _display_help(self):
        """Display registered commands and shortcuts."""
        aliases = self.command_registry.get_all_aliases()
        lines = ["--- QGIS CAD Suite Commands & Shortcuts ---"]
        for alias, cmd in sorted(aliases.items()):
            lines.append(f"  {alias:<12} -> {cmd}")
        lines.append("Type 'STUDIO' to open dedicated CAD window.")
        lines.append("Type 'CLEAR' to clear console.")
        self._append_cli_log("\n".join(lines))

    # ---------------- Interop Actions ----------------

    def _action_import_cad(self):
        from .compat import QFileDialog, QDialog, exec_dialog
        from .interop.cad_crs_dialog import CadCrsImportDialog

        parent = self.iface.mainWindow() if self.iface else None
        path, _ = QFileDialog.getOpenFileName(
            parent,
            "Importer un dessin CAO (AutoCAD DWG / DXF)",
            "",
            "Tous les fichiers CAO (*.dxf *.dwg);;AutoCAD DWG (*.dwg);;AutoCAD DXF (*.dxf);;Tous les fichiers (*.*)",
        )
        if not path:
            return

        # Show intelligent CRS selection & manual override dialog
        dlg = CadCrsImportDialog(path, QgsProject.instance().crs(), parent)
        accepted_code = getattr(QDialog.DialogCode, "Accepted", 1) if hasattr(QDialog, "DialogCode") else 1
        if exec_dialog(dlg) != accepted_code:
            return

        is_conversion = dlg.is_conversion_mode()
        source_crs = dlg.source_crs()
        target_crs = dlg.target_crs() if is_conversion else None
        effective_crs = target_crs if is_conversion else source_crs
        output_gpkg = dlg.output_gpkg_path()

        if dlg.should_update_project() or is_conversion:
            QgsProject.instance().setCrs(effective_crs)
            if self.iface and self.iface.mapCanvas():
                self.iface.mapCanvas().setDestinationCrs(effective_crs)

        layers = self.interop_manager.import_cad_drawing(
            path,
            target_crs=source_crs,
            reproject_to_crs=target_crs if is_conversion else None,
            output_gpkg=output_gpkg,
        )

        msg = f"Import CAO réussi : {len(layers)} calque(s) chargé(s) [{effective_crs.authid()}]."
        if output_gpkg:
            msg += f" Stocké dans GeoPackage: {os.path.basename(output_gpkg)}"
        if self.command_dock and layers:
            self.command_dock.append_history(msg)
        if not layers:
            err = getattr(self.interop_manager, "last_error", "") or ""
            msg = f"Aucune entité importée depuis {os.path.basename(path)}." + (f" {err}" if err else "")
            if self.command_dock:
                self.command_dock.append_history(msg)
            if self.iface:
                self.iface.messageBar().pushWarning("QGIS CAD Suite", msg)
            return
        elif self.iface and hasattr(self.iface, "messageBar"):
            self.iface.messageBar().pushSuccess("QGIS CAD Suite", msg)

    def _action_convert_gis_to_cad(self):
        """Convert current active GIS layer into a CAD layer with CAD schema and symbology."""
        if not self.iface:
            return
        layer = self.iface.activeLayer()
        if not isinstance(layer, QgsVectorLayer):
            if hasattr(self.iface, "messageBar"):
                self.iface.messageBar().pushWarning("QGIS CAD Suite", "Veuillez sélectionner une couche vectorielle SIG.")
            return

        cad_layer = self.interop_manager.convert_gis_to_cad(layer)
        if cad_layer:
            msg = f"Couche '{layer.name()}' convertie en calque CAO interactif."
            if self.command_dock:
                self.command_dock.append_history(msg)
            if hasattr(self.iface, "messageBar"):
                self.iface.messageBar().pushSuccess("QGIS CAD Suite", msg)

    def _action_export_cad_gpkg(self):
        """Export all CAD layers into a single persistent GeoPackage database."""
        from .compat import QFileDialog
        parent = self.iface.mainWindow() if self.iface else None
        path, _ = QFileDialog.getSaveFileName(
            parent,
            "Exporter les calques CAO vers GeoPackage SIG",
            "Dessin_CAD_SIG.gpkg",
            "Base GeoPackage (*.gpkg)",
        )
        if not path:
            return
        if not path.lower().endswith(".gpkg"):
            path += ".gpkg"

        layers = [l for l in QgsProject.instance().mapLayers().values() if isinstance(l, QgsVectorLayer)]
        ok = self.interop_manager.export_cad_to_gpkg(layers, path)
        msg = f"Export GeoPackage {'réussi' if ok else 'échoué'} : {os.path.basename(path)}"
        if self.command_dock:
            self.command_dock.append_history(msg)
        if self.iface and hasattr(self.iface, "messageBar"):
            if ok:
                self.iface.messageBar().pushSuccess("QGIS CAD Suite", msg)
            else:
                self.iface.messageBar().pushWarning("QGIS CAD Suite", msg)

    def _action_export_dxf(self):
        from .compat import QFileDialog
        path, _ = QFileDialog.getSaveFileName(
            self.iface.mainWindow() if self.iface else None,
            "Exporter vers AutoCAD DXF",
            "",
            "AutoCAD DXF (*.dxf)",
        )
        if path:
            if not path.lower().endswith(".dxf"):
                path += ".dxf"
            layers = [l for l in QgsProject.instance().mapLayers().values() if isinstance(l, QgsVectorLayer)]
            ok = self.interop_manager.export_to_dxf(layers, path)
            if ok:
                msg = self.tr("Export DXF réussi : {0}").format(os.path.basename(path))
            else:
                err = getattr(self.interop_manager, "last_error", "") or self.tr("erreur inconnue")
                msg = self.tr("Échec de l'export DXF : {0}").format(err)
            self._append_cli_log(msg)
            if self.iface and hasattr(self.iface, "messageBar"):
                if ok:
                    self.iface.messageBar().pushSuccess("QGIS CAD Suite", msg)
                else:
                    self.iface.messageBar().pushWarning("QGIS CAD Suite", msg)

    def _action_export_pdf(self):
        from .compat import QFileDialog
        path, _ = QFileDialog.getSaveFileName(
            self.iface.mainWindow() if self.iface else None,
            "Exporter Plan PDF",
            "",
            "Document PDF (*.pdf)",
        )
        if path:
            if not path.lower().endswith(".pdf"):
                path += ".pdf"
            layout = self.layout_manager.create_cad_a3_layout(
                layout_name="Export_A3",
                project_title=QgsProject.instance().title() or "Plan QGIS CAD Suite",
            )
            ok = self.interop_manager.export_to_pdf(layout, path)
            msg = (
                self.tr("Export PDF réussi : {0}").format(os.path.basename(path))
                if ok
                else self.tr("Échec de l'export PDF : {0}").format(
                    getattr(self.interop_manager, "last_error", "") or self.tr("erreur inconnue")
                )
            )
            self._append_cli_log(msg)
            if self.iface and hasattr(self.iface, "messageBar"):
                if ok:
                    self.iface.messageBar().pushSuccess("QGIS CAD Suite", msg)
                else:
                    self.iface.messageBar().pushWarning("QGIS CAD Suite", msg)

    def _action_show_documentation(self):
        doc_path = os.path.join(os.path.dirname(self.plugin_dir), "docs", "QGIS-CAD-Suite-rapport.md")
        msg = f"Le rapport technique de référence et l'architecture complète se trouvent dans :\n\n{doc_path}"
        QMessageBox.information(self.iface.mainWindow() if self.iface else None, "Documentation QGIS CAD Suite", msg)

    def _action_show_about(self):
        about_text = (
            f"<b>{self.PLUGIN_NAME}</b> - Version {self.VERSION}<br><br>"
            "Suite CAO complète pour QGIS avec interface AutoCAD-like, dessin et édition avancés, "
            "espace de travail dédié (CAD Studio), interopérabilité CAD↔GIS et export PDF.<br><br>"
            "<b>Auteur :</b> Mohamed Wael JOUINI<br>"
            "<b>Contact :</b> mohamed.wael.jouini@gmail.com<br>"
            "<b>Compatibilité :</b> QGIS 3.22+ à QGIS 4.x (Qt6)"
        )
        QMessageBox.about(self.iface.mainWindow() if self.iface else None, "À Propos de QGIS CAD Suite", about_text)
