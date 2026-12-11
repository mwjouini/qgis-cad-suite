# -*- coding: utf-8 -*-
"""
CAD toolbar for the QGIS main window.

Actions are registered with QGIS' shortcut manager (Settings > Keyboard
Shortcuts) so users can rebind them; default shortcuts are only applied when
they do not collide with an existing QGIS binding. Everything created here is
removed again in :meth:`CadToolbarManager.unload`.
"""

import html
from typing import Dict, List, Optional, Tuple

from ..compat import (
    QAction,
    QIcon,
    QToolBar,
    tr,
    register_main_window_action,
    unregister_main_window_action,
    safe_disconnect,
)
from .cad_icons import CadIconFactory


def _qgis_dark() -> bool:
    """The QGIS main window follows the application palette, not the CAD Studio theme mode."""
    try:
        from .cad_theme import palette_is_dark
        return bool(palette_is_dark())
    except Exception:
        return False


def command_tooltip(title: str, command: str = "", shortcut: str = "", help_text: str = "") -> str:
    """Rich AutoCAD 2025 HTML tooltip: bold title, 1-line description, divider, monospace command/aliases."""
    desc, aliases = "", []
    if command:
        try:
            from .cad_floating_cli import command_help
            desc, aliases = command_help(command)
        except Exception:
            pass
    help_text = help_text or desc
    parts = [f"<b style='font-size:9.5pt;'>{html.escape(str(title))}</b>"]
    if help_text:
        parts.append(f"<br><span>{html.escape(str(help_text))}</span>")
    footer = []
    if command:
        alias_str = (
            f" ({html.escape(tr('Alias'))} : {', '.join(html.escape(str(a)) for a in aliases[:4])})"
            if aliases
            else ""
        )
        footer.append(
            f"<span style='color:#38BDF8;font-family:Consolas,monospace;'>"
            f"{html.escape(tr('Commande'))} : {html.escape(str(command))}{alias_str}</span>"
        )
    if shortcut:
        footer.append(
            f"<span>{html.escape(tr('Raccourci'))} : <b>{html.escape(str(shortcut))}</b></span>"
        )
    if footer:
        parts.append("<hr style='border:none;border-top:1px solid #3B4453;margin:3px 0;'>")
        parts.append("<br>".join(footer))
    return "".join(parts)


class CadToolbarManager:
    """Manages the QGIS CAD Suite toolbar and its action bindings."""

    def __init__(self, plugin, iface):
        self.plugin = plugin
        self.iface = iface
        self.toolbar: Optional[QToolBar] = None
        self.actions: Dict[str, QAction] = {}
        self._action_icons: List[Tuple[str, str]] = []
        self._registered = []

    def create_toolbar(self) -> QToolBar:
        """Create and populate the dedicated CAD toolbar in QGIS."""
        self.toolbar = self.iface.addToolBar(tr("QGIS CAD Suite"))
        self.toolbar.setObjectName("QgisCadSuiteToolbar")
        self.toolbar.setToolTip(tr("QGIS CAD Suite — outils de dessin CAO"))

        self.add_cad_action(
            "studio", tr("CAD Studio"), self.plugin.open_cad_studio_window,
            icon=CadIconFactory.get_icon("new_window", 24, dark=_qgis_dark()),
            icon_name="new_window",
            tooltip=command_tooltip(tr("Ouvrir l'espace de travail CAD Studio"),
                                    help_text=tr("Fenêtre dédiée : ruban, ligne de commande, accrochages.")),
        )
        self.add_cad_action(
            "cmd_dock", tr("Ligne de commande"), self.plugin.open_main_ui,
            icon=CadIconFactory.get_icon("cli", 24, dark=_qgis_dark()),
            icon_name="cli",
            shortcut="Ctrl+Alt+9",
            tooltip=command_tooltip(tr("Ligne de commande CAO"), shortcut="Ctrl+Alt+9",
                                    help_text=tr("Tapez des commandes AutoCAD (L, PL, C, O…) avec autocomplétion.")),
            register=True,
        )
        self.toolbar.addSeparator()

        for key, title, icon in (
            ("LINE", tr("Ligne"), "line"),
            ("PLINE", tr("Polyligne"), "polyline"),
            ("CIRCLE", tr("Cercle"), "circle"),
        ):
            self.add_cad_action(
                key, title, (lambda checked=False, k=key: self.plugin.execute_command_name(k)),
                icon=CadIconFactory.get_icon(icon, 24, dark=_qgis_dark()), icon_name=icon, tooltip=command_tooltip(title, key),
            )
        self.toolbar.addSeparator()
        for key, title, icon in (
            ("OFFSET", tr("Décaler"), "offset"),
            ("FILLET", tr("Raccord"), "fillet"),
            ("ROTATE", tr("Rotation"), "rotate"),
            ("SCALE", tr("Échelle"), "scale"),
            ("MIRROR", tr("Miroir"), "mirror"),
        ):
            self.add_cad_action(
                key, title, (lambda checked=False, k=key: self.plugin.execute_command_name(k)),
                icon=CadIconFactory.get_icon(icon, 24, dark=_qgis_dark()), icon_name=icon, tooltip=command_tooltip(title, key),
            )
        self.toolbar.addSeparator()
        self.add_cad_action(
            "properties", tr("Propriétés CAO"), self.plugin.toggle_properties_dock,
            icon=CadIconFactory.get_icon("properties", 24, dark=_qgis_dark()),
            icon_name="properties",
            shortcut="Ctrl+Shift+1",
            tooltip=command_tooltip(tr("Palette Propriétés CAO"), shortcut="Ctrl+Shift+1",
                                    help_text=tr("Propriétés CAO et attributs SIG de l'entité sélectionnée.")),
            register=True,
        )
        return self.toolbar

    def add_cad_action(
        self,
        name: str,
        text: str,
        callback,
        icon: Optional[QIcon] = None,
        shortcut: Optional[str] = None,
        tooltip: Optional[str] = None,
        register: bool = False,
        icon_name: Optional[str] = None,
    ) -> QAction:
        """Create, register and attach an action to the toolbar."""
        parent = self.iface.mainWindow() if self.iface else None
        action = QAction(text, parent)
        action.setObjectName(f"mActionCadSuite_{name}")
        if icon:
            action.setIcon(icon)
        if icon_name:
            self._action_icons.append((name, icon_name))
        if tooltip:
            action.setToolTip(tooltip)
        action.triggered.connect(callback)
        if shortcut or register:
            applied = register_main_window_action(self.iface, action, shortcut or "")
            self._registered.append(action)
            if shortcut and not applied and tooltip:
                action.setToolTip(tooltip.replace(shortcut, tr("non attribué (conflit QGIS)")))
        if self.toolbar is not None:
            self.toolbar.addAction(action)
        self.actions[name] = action
        return action

    def refresh_icons(self, dark: Optional[bool] = None):
        """Re-render toolbar icons when the QGIS application palette changes."""
        for name, icon_name in self._action_icons:
            act = self.actions.get(name)
            if act is not None:
                act.setIcon(CadIconFactory.get_icon(icon_name, 24, dark=_qgis_dark() if dark is None else dark))

    def unload(self):
        """Remove actions, shortcut registrations and the toolbar itself."""
        for action in self._registered:
            unregister_main_window_action(self.iface, action)
        self._registered = []
        self._action_icons = []
        for action in self.actions.values():
            safe_disconnect(action.triggered)
            if self.toolbar is not None:
                self.toolbar.removeAction(action)
            action.deleteLater()
        self.actions.clear()
        if self.toolbar is not None:
            try:
                mw = self.iface.mainWindow() if self.iface else None
                if mw is not None:
                    mw.removeToolBar(self.toolbar)
            except Exception:
                pass
            self.toolbar.deleteLater()
            self.toolbar = None
