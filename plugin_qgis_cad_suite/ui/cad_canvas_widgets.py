# -*- coding: utf-8 -*-
"""
Canvas accessories, overlays & status controls for QGIS CAD Suite Studio (AutoCAD 2025 Parity).

- CadDrawingTabBar: AutoCAD 2025 file tabs bar ([Home] [Dessin 1.dwg x] [+]) with Start/Drawing hooks.
- CadLayoutTabBar: Model / Paper space layout tabs below the canvas.
- CadCanvasHud: borderless AutoCAD in-canvas viewport controls ([-] [Haut v] [Filaire 2D v]).
- CadViewCubeWidget (alias CadCompassWidget): 3D-shaded metallic beveled ViewCube with compass ring,
  vector Home icon, curved 90 deg arrows, hover facet highlighting, and non-overlapping SCU pill.
- CadNavigationBar: right-edge vertical Navigation Bar (Wheel, Pan, 4 distinct Zooms, Orbit).
- CadUcsIconWidget: bottom-left colored WCS/UCS axis glyph with canvas rotation sync.
- CadDynamicInput: multi-box AutoCAD cursor HUD (Prompt + Distance/X + Angle/Y + Tab focus + Lock).
- CadModernStatusBar: coordinates, CRS selector, target layer pill, single unified scale combo,
  AutoCAD 2025 drafting toggles (MODEL, GRID, SNAP, ORTHO, POLAR, OSNAP, OTRACK, DYN, LWT, ISO),
  and compact Dark/Light theme & Clean Screen controls.
"""

import math
from typing import Callable, List, Optional

from ..compat import (
    QtCore,
    QtGui,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QComboBox,
    QMenu,
    QFrame,
    QScrollArea,
    QFont,
    QColor,
    QPainter,
    QPainterPath,
    QPen,
    QBrush,
    QRectF,
    QPointF,
    QPolygonF,
    QSize,
    QSizePolicy,
    QPalette,
    QEvent,
    Qt,
    qenum,
    tr,
    is_deleted,
)
from .cad_icons import CadIconFactory
from .cad_crosshair import (
    theme_tokens,
    tok,
    canvas_is_dark,
    connect_theme_observer,
    theme_font,
    theme_module,
)


def _antialias(p: QPainter):
    p.setRenderHint(qenum(QPainter, "RenderHint", "Antialiasing"), True)


def _pal(widget, role: str) -> QColor:
    return widget.palette().color(qenum(QPalette, "ColorRole", role))


def _live_dark() -> bool:
    """Current CAD theme (cad_theme.is_dark_theme), dark when unknown."""
    ct = theme_module()
    fn = getattr(ct, "is_dark_theme", None) if ct is not None else None
    if callable(fn):
        try:
            return bool(fn())
        except Exception:
            pass
    return True


def _find_canvas(widget):
    """Closest ancestor (or self) exposing ``canvasColor()`` (the QgsMapCanvas)."""
    w = widget
    for _ in range(6):
        if w is None:
            return None
        if hasattr(w, "canvasColor"):
            return w
        try:
            w = w.parent()
        except Exception:
            return None
    return None


def _canvas_is_dark(widget) -> bool:
    """True when the map canvas behind an overlay is dark (canvas colour is the truth)."""
    val = canvas_is_dark(_find_canvas(widget))
    if val is not None:
        return val
    try:
        win = widget.window()
        if win is not None and hasattr(win, "is_dark_theme"):
            return bool(win.is_dark_theme)
        if win is not None and hasattr(win, "cad_dark"):
            return bool(win.cad_dark)
    except Exception:
        pass
    return _pal(widget, "Window").lightness() < 128


def _watch_canvas_theme(widget, slot):
    """Restyle ``widget`` when the canvas background or the CAD theme changes."""
    canvas = _find_canvas(widget)
    sig = getattr(canvas, "canvasColorChanged", None) if canvas is not None else None
    if sig is not None:
        try:
            sig.connect(slot)
        except Exception:
            pass
    connect_theme_observer(slot)


def _qss_snippet(name: str, *args, **kwargs) -> str:
    """Call a ``cad_theme`` QSS snippet helper; empty string when unavailable."""
    ct = theme_module()
    fn = getattr(ct, name, None) if ct is not None else None
    if callable(fn):
        try:
            return fn(*args, **kwargs)
        except Exception:
            return ""
    return ""


def _mode_button_qss(t, selector: str = "QToolButton") -> str:
    """Checkable status toggle QSS (off + on states) from cad_theme snippets."""
    off = _qss_snippet("mode_button_qss", t, False, selector)
    on = _qss_snippet("mode_button_qss", t, True, f"{selector}:checked")
    if off or on:
        return off + on
    return (
        f"{selector} {{ color: {t.get('dim')}; background: transparent; border: 1px solid transparent;"
        f" border-radius: 2px; padding: 1px 5px; }}"
        f"{selector}:hover {{ color: {t.get('text')}; background: {t.get('hover')}; }}"
        f"{selector}:checked {{ color: {t.get('accent_soft_text')}; background: {t.get('accent_soft')};"
        f" border: 1px solid {t.get('accent')}; font-weight: 600; }}"
    )


def _popup_menu(menu: QMenu, global_pos):
    """PyQt5 & PyQt6 safe QMenu popup execution."""
    if hasattr(menu, "exec"):
        return menu.exec(global_pos)
    return menu.exec_(global_pos)


class CadStatusBarScrollArea(QScrollArea):
    """Horizontal, scrollbar-less container so bars never force a minimum width."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("CadThinScroll")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(qenum(Qt, "ScrollBarPolicy", "ScrollBarAlwaysOff"))
        self.setVerticalScrollBarPolicy(qenum(Qt, "ScrollBarPolicy", "ScrollBarAlwaysOff"))
        self.setFrameShape(qenum(QFrame, "Shape", "NoFrame"))
        self.setSizePolicy(
            qenum(QSizePolicy, "Policy", "Expanding"),
            qenum(QSizePolicy, "Policy", "Preferred"),
        )

    def sizeHint(self):
        hint = super().sizeHint()
        w = self.widget()
        if w is not None:
            hint.setHeight(w.sizeHint().height())
            hint.setWidth(w.sizeHint().width() + 2)
        return hint

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        w = self.widget()
        if w is not None:
            hint.setHeight(w.sizeHint().height())
        hint.setWidth(80)
        return hint

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.angleDelta().x()
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta)


class CadDrawingTabBar(QFrame):
    """AutoCAD 2025 File Tabs Bar ([Home] [Dessin 1.dwg x] [+])."""

    def __init__(
        self,
        on_new_click: Optional[Callable] = None,
        on_start_click: Optional[Callable] = None,
        on_drawing_click: Optional[Callable] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("CadDrawingTabBar")
        self.on_new_click = on_new_click
        self.on_start_click = on_start_click
        self.on_drawing_click = on_drawing_click
        self._dark = _live_dark()
        self._drawing_tabs: List[QWidget] = []
        self.setSizePolicy(qenum(QSizePolicy, "Policy", "Expanding"), qenum(QSizePolicy, "Policy", "Fixed"))

        outer_layout = QHBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        self.scroll_area = CadStatusBarScrollArea(self)
        self.container = QWidget()
        self._tabs_layout = QHBoxLayout(self.container)
        self._tabs_layout.setContentsMargins(4, 2, 4, 0)
        self._tabs_layout.setSpacing(2)

        # AutoCAD 2025 Home / Start Icon Button
        self.btn_start = QPushButton(self.container)
        self.btn_start.setObjectName("BtnFileTabStart")
        self.btn_start.setCheckable(True)
        self.btn_start.setToolTip(tr("Page d'accueil CAO / Démarrage"))
        self.btn_start.setIcon(CadIconFactory.get_icon("home", 15, dark=_live_dark()))
        self.btn_start.setFixedSize(30, 24)
        self.btn_start.clicked.connect(self._on_start_clicked)
        self._tabs_layout.addWidget(self.btn_start)

        # Primary Drawing Tab (Dessin 1.dwg with inline close 'x' button)
        self.btn_dwg1 = QPushButton("  Dessin 1.dwg   ", self.container)
        self.btn_dwg1.setObjectName("BtnFileTabActive")
        self.btn_dwg1.setCheckable(True)
        self.btn_dwg1.setChecked(True)
        self.btn_dwg1.setIcon(CadIconFactory.get_icon("dwg", 14, dark=_live_dark()))
        self.btn_dwg1.setMinimumWidth(124)
        self.btn_dwg1.setFixedHeight(24)
        self.btn_dwg1.clicked.connect(self._on_dwg_clicked)

        # Subtle inline close 'x' button docked inside the right edge of the drawing tab
        tab_inner = QHBoxLayout(self.btn_dwg1)
        tab_inner.setContentsMargins(0, 0, 4, 0)
        tab_inner.addStretch(1)
        self.btn_dwg1_close = QToolButton(self.btn_dwg1)
        self.btn_dwg1_close.setObjectName("BtnFileTabClose")
        self.btn_dwg1_close.setText("×")
        self.btn_dwg1_close.setToolTip(tr("Fermer le dessin actif"))
        self.btn_dwg1_close.setFixedSize(14, 14)
        self.btn_dwg1_close.setCursor(qenum(Qt, "CursorShape", "PointingHandCursor"))
        self.btn_dwg1_close.clicked.connect(self._on_close_dwg1)
        tab_inner.addWidget(self.btn_dwg1_close)
        self._apply_close_btn_style(self.btn_dwg1_close, True)

        self._tabs_layout.addWidget(self.btn_dwg1)
        self._drawing_tabs.append(self.btn_dwg1)

        # Add Tab [+]
        self.btn_add = QPushButton("+", self.container)
        self.btn_add.setObjectName("BtnFileTabAdd")
        self.btn_add.setToolTip(tr("Nouveau dessin CAO (Ctrl+N)"))
        self.btn_add.setFixedSize(24, 24)
        if on_new_click:
            self.btn_add.clicked.connect(on_new_click)
        self._tabs_layout.addWidget(self.btn_add)

        self._tabs_layout.addStretch(1)
        self.scroll_area.setWidget(self.container)
        outer_layout.addWidget(self.scroll_area, 1)
        self.setFixedHeight(28)
        connect_theme_observer(self._on_theme_signal)

    def _on_theme_signal(self, resolved=None, *args):
        if not is_deleted(self) and isinstance(resolved, str):
            self.apply_theme(resolved == "dark")

    def _apply_close_btn_style(self, btn: QToolButton, dark: bool):
        t = theme_tokens(dark)
        btn.setStyleSheet(
            f"QToolButton#BtnFileTabClose {{"
            f" background: transparent; border: none; color: {t.get('dim')};"
            f" font-size: 11px; font-weight: bold; padding: 0px; border-radius: 2px;"
            f"}}"
            f"QToolButton#BtnFileTabClose:hover {{"
            f" background: {t.get('error')}; color: {t.get('accent_text')};"
            f"}}"
        )

    def add_drawing_tab(self, title: str) -> QPushButton:
        """Add an additional drawing tab before the [+] button."""
        btn = QPushButton(f"  {title}   ", self.container)
        btn.setObjectName("BtnFileTabActive")
        btn.setCheckable(True)
        btn.setIcon(CadIconFactory.get_icon("dwg", 14, dark=self._dark))
        btn.setMinimumWidth(116)
        btn.setFixedHeight(24)

        inner = QHBoxLayout(btn)
        inner.setContentsMargins(0, 0, 4, 0)
        inner.addStretch(1)
        btn_close = QToolButton(btn)
        btn_close.setObjectName("BtnFileTabClose")
        btn_close.setText("×")
        btn_close.setFixedSize(14, 14)
        self._apply_close_btn_style(btn_close, self._dark)

        def _remove():
            if btn in self._drawing_tabs:
                self._drawing_tabs.remove(btn)
            self._tabs_layout.removeWidget(btn)
            btn.deleteLater()
            if self._drawing_tabs:
                self._select_drawing_tab(self._drawing_tabs[-1])

        btn_close.clicked.connect(_remove)
        inner.addWidget(btn_close)

        btn.clicked.connect(lambda: self._select_drawing_tab(btn))
        idx = self._tabs_layout.indexOf(self.btn_add)
        self._tabs_layout.insertWidget(max(1, idx), btn)
        self._drawing_tabs.append(btn)
        self._select_drawing_tab(btn)
        return btn

    def _select_drawing_tab(self, target_btn: QPushButton):
        self.btn_start.setChecked(False)
        for b in self._drawing_tabs:
            b.setChecked(b is target_btn)
        if callable(self.on_drawing_click):
            self.on_drawing_click()

    def _on_close_dwg1(self):
        # Closing the primary drawing tab returns to Start or triggers New cleanly
        win = self.window()
        if win and hasattr(win, "floating_cli"):
            win.floating_cli.append_log(tr("Utilisez Nouveau (Ctrl+N) ou Ouvrir (Ctrl+O) pour changer de dessin."))

    def apply_theme(self, dark: bool):
        self._dark = bool(dark)
        self.btn_start.setIcon(CadIconFactory.get_icon("home", 15, dark=self._dark))
        for b in self._drawing_tabs:
            if not is_deleted(b):
                b.setIcon(CadIconFactory.get_icon("dwg", 14, dark=self._dark))
                for cb in b.findChildren(QToolButton):
                    self._apply_close_btn_style(cb, self._dark)

    def set_right_widget(self, widget):
        """Dock an info widget (e.g. the drawing-target badge) at the right end."""
        widget.setParent(self)
        widget.setMaximumWidth(340)
        self.layout().addWidget(widget, 0)
        self.layout().setContentsMargins(0, 0, 8, 0)
        widget.show()

    def _on_start_clicked(self):
        self.btn_start.setChecked(True)
        for b in self._drawing_tabs:
            if not is_deleted(b):
                b.setChecked(False)
        if callable(self.on_start_click):
            self.on_start_click()
        else:
            win = self.window()
            if win and hasattr(win, "floating_cli"):
                win.floating_cli.append_log(
                    tr("Onglet Début : utilisez Nouveau (Ctrl+N) ou Ouvrir (Ctrl+O) pour charger un plan.")
                )

    def _on_dwg_clicked(self):
        self._select_drawing_tab(self.btn_dwg1)

    def set_drawing_title(self, name: str):
        """Update active drawing tab label."""
        clean = (name or "Dessin 1.dwg").strip()
        self.btn_dwg1.setText(f"  {clean}   ")
        self.btn_dwg1.setToolTip(clean)


class CadLayoutTabBar(QFrame):
    """Model / Paper layout tabs bar ([Objet], [Présentation 1], [Présentation 2], [+])."""

    def __init__(
        self,
        on_model_click: Callable,
        on_layout_click: Callable,
        on_add_layout: Optional[Callable] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("CadLayoutTabBar")
        self.on_model = on_model_click
        self.on_layout = on_layout_click
        self.on_add_layout = on_add_layout
        self._dark = _live_dark()
        self.setSizePolicy(qenum(QSizePolicy, "Policy", "Expanding"), qenum(QSizePolicy, "Policy", "Fixed"))

        outer_layout = QHBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        self.scroll_area = CadStatusBarScrollArea(self)
        self.container = QWidget()
        layout = QHBoxLayout(self.container)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(2)

        self.btn_model = QPushButton(" " + tr("Objet"), self.container)
        self.btn_model.setIcon(CadIconFactory.get_icon("grid", 13, dark=_live_dark()))
        self.btn_model.setToolTip(tr("Espace objet (Model) : dessin à l'échelle 1:1 dans le SCR du projet"))
        self.btn_model.setCheckable(True)
        self.btn_model.setChecked(True)
        self.btn_model.clicked.connect(self._select_model)
        layout.addWidget(self.btn_model)

        self.btn_layout1 = QPushButton(" " + tr("Présentation 1 (A3)"), self.container)
        self.btn_layout1.setIcon(CadIconFactory.get_icon("layout", 13, dark=_live_dark()))
        self.btn_layout1.setToolTip(tr("Génère une mise en page ISO A3 paysage avec cartouche"))
        self.btn_layout1.setCheckable(True)
        self.btn_layout1.clicked.connect(self._select_layout1)
        layout.addWidget(self.btn_layout1)

        self.btn_layout2 = QPushButton(" " + tr("Présentation 2 (A4)"), self.container)
        self.btn_layout2.setIcon(CadIconFactory.get_icon("layout", 13, dark=_live_dark()))
        self.btn_layout2.setToolTip(tr("Génère une mise en page ISO A4 paysage avec cartouche"))
        self.btn_layout2.setCheckable(True)
        self.btn_layout2.clicked.connect(self._select_layout2)
        layout.addWidget(self.btn_layout2)

        self.btn_add_tab = QPushButton("+", self.container)
        self.btn_add_tab.setToolTip(tr("Nouvelle présentation de tracé papier"))
        self.btn_add_tab.setFixedWidth(24)
        if on_add_layout:
            self.btn_add_tab.clicked.connect(on_add_layout)
        layout.addWidget(self.btn_add_tab)

        self.container.setContextMenuPolicy(qenum(Qt, "ContextMenuPolicy", "CustomContextMenu"))
        self.container.customContextMenuRequested.connect(self._show_tab_context_menu)

        layout.addStretch(1)
        self.scroll_area.setWidget(self.container)
        outer_layout.addWidget(self.scroll_area, 1)
        self.setFixedHeight(max(26, self.container.sizeHint().height() + 2))
        connect_theme_observer(self._on_theme_signal)

    def _on_theme_signal(self, resolved=None, *args):
        if not is_deleted(self) and isinstance(resolved, str):
            self.apply_theme(resolved == "dark")

    def apply_theme(self, dark: bool):
        self._dark = bool(dark)
        self.btn_model.setIcon(CadIconFactory.get_icon("grid", 13, dark=self._dark))
        self.btn_layout1.setIcon(CadIconFactory.get_icon("layout", 13, dark=self._dark))
        self.btn_layout2.setIcon(CadIconFactory.get_icon("layout", 13, dark=self._dark))

    def _show_tab_context_menu(self, pos):
        menu = QMenu(self)
        menu.addAction(tr("Nouvelle présentation…")).triggered.connect(
            lambda: self.on_add_layout() if self.on_add_layout else None
        )
        menu.addAction(tr("Gestionnaire des mises en page…")).triggered.connect(
            lambda: self.on_layout("A3") if self.on_layout else None
        )
        _popup_menu(menu, self.container.mapToGlobal(pos))

    def _select_model(self):
        self.btn_model.setChecked(True)
        self.btn_layout1.setChecked(False)
        self.btn_layout2.setChecked(False)
        if self.on_model:
            self.on_model()

    def _select_layout1(self):
        self.btn_model.setChecked(False)
        self.btn_layout1.setChecked(True)
        self.btn_layout2.setChecked(False)
        if self.on_layout:
            self.on_layout("A3")

    def _select_layout2(self):
        self.btn_model.setChecked(False)
        self.btn_layout1.setChecked(False)
        self.btn_layout2.setChecked(True)
        if self.on_layout:
            self.on_layout("A4")


class CadCanvasHud(QWidget):
    """
    Authentic AutoCAD 2025 borderless in-canvas viewport controls:
    [-]  [Haut v]  [Filaire 2D v]
    Transparent text strip when idle; subtle cyan hover pill on mouseover.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("CadCanvasHud")
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_StyledBackground"), False)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        popup = qenum(QToolButton, "ToolButtonPopupMode", "InstantPopup")
        fixed = qenum(QSizePolicy, "Policy", "Fixed")

        self.btn_minus = QToolButton(self)
        self.btn_minus.setText("[-]")
        self.btn_minus.setToolTip(tr("Contrôles de fenêtre (ViewCube, Barre de navigation, SCU, Grille)"))
        self.btn_minus.setSizePolicy(fixed, fixed)
        self.btn_minus.setPopupMode(popup)
        self._menu_vp = QMenu(self)
        self._act_vc = self._menu_vp.addAction(tr("Afficher ViewCube"))
        self._act_vc.setCheckable(True)
        self._act_vc.setChecked(True)
        self._act_vc.triggered.connect(lambda chk: self._toggle_overlay("compass_widget", chk))

        self._act_nav = self._menu_vp.addAction(tr("Afficher Barre de navigation"))
        self._act_nav.setCheckable(True)
        self._act_nav.setChecked(True)
        self._act_nav.triggered.connect(lambda chk: self._toggle_overlay("nav_bar", chk))

        self._act_ucs = self._menu_vp.addAction(tr("Afficher Icône SCU"))
        self._act_ucs.setCheckable(True)
        self._act_ucs.setChecked(True)
        self._act_ucs.triggered.connect(lambda chk: self._toggle_overlay("ucs_icon", chk))

        self._menu_vp.addSeparator()
        self._menu_vp.addAction(tr("Réduire / afficher les contrôles")).triggered.connect(self._toggle_hud_options)
        self.btn_minus.setMenu(self._menu_vp)
        layout.addWidget(self.btn_minus)

        self.btn_view = QToolButton(self)
        self.btn_view.setText(f"[{tr('Haut')} ▾]")
        self.btn_view.setToolTip(tr("Orientation de la vue (rotation du canevas)"))
        self.btn_view.setSizePolicy(fixed, fixed)
        self.btn_view.setPopupMode(popup)
        menu_view = QMenu(self)
        menu_view.addAction(tr("Haut — Nord en haut (0°)")).triggered.connect(lambda: self._set_view_angle(0.0, tr("Haut")))
        menu_view.addAction(tr("Droite (90°)")).triggered.connect(lambda: self._set_view_angle(90.0, tr("Droite")))
        menu_view.addAction(tr("Bas (180°)")).triggered.connect(lambda: self._set_view_angle(180.0, tr("Bas")))
        menu_view.addAction(tr("Gauche (270°)")).triggered.connect(lambda: self._set_view_angle(270.0, tr("Gauche")))
        menu_view.addSeparator()
        menu_view.addAction(tr("Isométrique SO")).triggered.connect(lambda: self._set_isometric("SO"))
        menu_view.addAction(tr("Isométrique SE")).triggered.connect(lambda: self._set_isometric("SE"))
        menu_view.addAction(tr("Isométrique NE")).triggered.connect(lambda: self._set_isometric("NE"))
        menu_view.addAction(tr("Isométrique NO")).triggered.connect(lambda: self._set_isometric("NO"))
        self.btn_view.setMenu(menu_view)
        layout.addWidget(self.btn_view)

        self.btn_style = QToolButton(self)
        self.btn_style.setText(f"[{tr('Filaire 2D')} ▾]")
        self.btn_style.setToolTip(tr("Style visuel / couleur de fond du canevas"))
        self.btn_style.setSizePolicy(fixed, fixed)
        self.btn_style.setPopupMode(popup)
        menu_style = QMenu(self)
        menu_style.addAction(tr("Filaire 2D (Fond sombre CAO)")).triggered.connect(
            lambda: self._set_visual_style(True, tr("Filaire 2D"))
        )
        menu_style.addAction(tr("Clair / Impression (Fond blanc)")).triggered.connect(
            lambda: self._set_visual_style(False, tr("Clair 2D"))
        )
        menu_style.addAction(tr("Fond du projet (SIG)")).triggered.connect(
            lambda: self._set_visual_style(False, tr("Fond SIG"))
        )
        self.btn_style.setMenu(menu_style)
        layout.addWidget(self.btn_style)

        self._dark = None
        self.apply_theme(_canvas_is_dark(self))
        self.adjustSize()
        _watch_canvas_theme(self, self._on_theme_signal)

    def _on_theme_signal(self, *args):
        if not is_deleted(self):
            self.apply_theme(_canvas_is_dark(self))

    def apply_theme(self, dark: bool):
        """D10: borderless translucent text strip; subtle accent pill on hover (token driven)."""
        self._dark = bool(dark)
        t = theme_tokens(self._dark)
        fam = theme_font("base").family()
        hover_txt = t.get("text_active") if self._dark else t.get("text")
        qss = (
            f"QWidget#CadCanvasHud {{ background: transparent; border: none; }}"
            f"QWidget#CadCanvasHud QToolButton {{"
            f" color: {t.get('hud_text', t.get('dim'))};"
            f" background: transparent;"
            f" border: 1px solid transparent;"
            f" border-radius: 3px;"
            f" padding: 1px 5px;"
            f" font-family: '{fam}';"
            f" font-size: 8.5pt;"
            f"}}"
            f"QWidget#CadCanvasHud QToolButton:hover {{"
            f" color: {hover_txt};"
            f" background: {t.get('hud_hover_bg')};"
            f" border: 1px solid transparent;"
            f"}}"
            f"QWidget#CadCanvasHud QToolButton:pressed, QWidget#CadCanvasHud QToolButton:open {{"
            f" color: {hover_txt};"
            f" background: {t.get('accent_soft')};"
            f" border: 1px solid {t.get('accent')};"
            f"}}"
            f"QWidget#CadCanvasHud QToolButton::menu-indicator {{"
            f" image: none; width: 0px;"
            f"}}"
        )
        self.setStyleSheet(qss)
        for btn in (self.btn_minus, self.btn_view, self.btn_style):
            btn.adjustSize()
        self.adjustSize()

    def _toggle_overlay(self, attr_name: str, visible: bool):
        win = self.window()
        if win is not None and hasattr(win, attr_name):
            w = getattr(win, attr_name)
            if w is not None and not is_deleted(w):
                w.setVisible(bool(visible))

    def _toggle_hud_options(self):
        visible = self.btn_view.isVisible()
        self.btn_view.setVisible(not visible)
        self.btn_style.setVisible(not visible)
        self.btn_minus.setText("[+]" if visible else "[-]")
        self.adjustSize()

    def _set_view_angle(self, angle: float, label: str):
        self.btn_view.setText(f"[{label} ▾]")
        self.btn_view.adjustSize()
        self.adjustSize()
        canvas = self.parent()
        if canvas and hasattr(canvas, "setRotation"):
            canvas.setRotation(angle)
            canvas.refresh()
            win = self.window()
            if win and hasattr(win, "compass_widget"):
                win.compass_widget.set_rotation(angle)
            if win and hasattr(win, "ucs_icon") and hasattr(win.ucs_icon, "set_rotation"):
                win.ucs_icon.set_rotation(angle)
            if win and hasattr(win, "floating_cli"):
                win.floating_cli.append_log(tr("Orientation canevas : {0} ({1}°)").format(label, angle))

    def _set_isometric(self, direction: str):
        self.btn_view.setText(f"[Iso {direction} ▾]")
        self.btn_view.adjustSize()
        self.adjustSize()
        win = self.window()
        if win and hasattr(win, "_toggle_isodraft"):
            if not getattr(win, "mode_isodraft", False):
                win._toggle_isodraft()
            if hasattr(win, "floating_cli"):
                win.floating_cli.append_log(tr("Mode de dessin isométrique actif ({0}).").format(direction))

    def _set_visual_style(self, dark: bool, label: str):
        self.btn_style.setText(f"[{label} ▾]")
        self.btn_style.adjustSize()
        self.adjustSize()
        win = self.window()
        if win and hasattr(win, "_apply_canvas_theme"):
            win.is_dark_theme = dark
            win._apply_canvas_theme(dark)
            self.apply_theme(dark)
            if hasattr(win, "floating_cli"):
                win.floating_cli.append_log(tr("Fond du canevas : {0}").format(label))


class CadViewCubeWidget(QWidget):
    """
    AutoCAD-style 3D-shaded ViewCube & compass (110x120 px, MASTER_DESIGN_SYSTEM.md §4.1).
    - Compass ring r=38 centred (55, 56); cardinal letters sit on the ring in small opaque
      badges (N red), so S (y=89..99) never touches the cube (y=34..78) nor the SCU pill (y=103..118).
    - Beveled cube 44x44 outer / 30x30 inner HAUT face with gradient facets derived from tokens,
      per-facet accent hover highlight.
    - Vector Home icon (top-left), vector 90 deg rotation arrows (top-right).
    - Idle opacity 0.78, hover 1.0. Every colour comes from cad_theme tokens of the canvas theme.
    """

    CX, CY = 55.0, 56.0
    R_RING = 38.0
    OUTER_HALF = 22.0
    INNER_HALF = 15.0
    SCU_RECT = (31.0, 103.0, 48.0, 15.0)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("CadViewCube")
        self.setFixedSize(110, 120)
        self.setCursor(qenum(Qt, "CursorShape", "PointingHandCursor"))
        self.setToolTip(tr("ViewCube CAO — Cliquez sur les faces, bords, flèches 90° ou Accueil pour orienter la vue"))
        self._current_rotation = 0.0
        self._hover_zone: Optional[str] = None
        self._hovered_widget: bool = False
        self.setMouseTracking(True)
        _watch_canvas_theme(self, self._on_theme_signal)

    def _on_theme_signal(self, *args):
        if not is_deleted(self):
            self.update()

    def set_rotation(self, angle: float):
        self._current_rotation = float(angle) % 360.0
        self.update()

    # ------------------------------------------------------------------
    # Hit-testing (110 x 120 px frame, centre at CX, CY)
    # ------------------------------------------------------------------
    def _hit_test(self, pos) -> Optional[str]:
        x, y = float(pos.x()), float(pos.y())
        if 2.0 <= x <= 24.0 and 2.0 <= y <= 24.0:
            return "home"
        if 70.0 <= x <= 88.0 and 2.0 <= y <= 22.0:
            return "ccw"
        if 89.0 <= x <= 108.0 and 2.0 <= y <= 22.0:
            return "cw"
        sx, sy, sw, sh = self.SCU_RECT
        if sx - 1.0 <= x <= sx + sw + 1.0 and sy - 1.0 <= y <= sy + sh + 1.0:
            return "scu"
        dx, dy = x - self.CX, y - self.CY
        if abs(dx) <= self.INNER_HALF and abs(dy) <= self.INNER_HALF:
            return "top"
        if abs(dx) <= self.OUTER_HALF + 0.5 and abs(dy) <= self.OUTER_HALF + 0.5:
            if abs(dx) > abs(dy):
                return "edge_e" if dx > 0 else "edge_w"
            return "edge_s" if dy > 0 else "edge_n"
        if 30.0 <= math.hypot(dx, dy) <= 46.0:
            return "ring"
        return None

    def enterEvent(self, event):
        self._hovered_widget = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered_widget = False
        self._hover_zone = None
        self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        zone = self._hit_test(event.pos())
        if zone != self._hover_zone:
            self._hover_zone = zone
            self.update()
        super().mouseMoveEvent(event)

    def _apply_canvas_rotation(self, angle: float, label: str):
        canvas = self.parent()
        if canvas and hasattr(canvas, "setRotation"):
            rot = float(angle) % 360.0
            canvas.setRotation(rot)
            canvas.refresh()
            self.set_rotation(rot)
            win = self.window()
            if win and hasattr(win, "canvas_hud") and hasattr(win.canvas_hud, "btn_view"):
                win.canvas_hud.btn_view.setText(f"[{label} ▾]")
                win.canvas_hud.btn_view.adjustSize()
                win.canvas_hud.adjustSize()
            if win and hasattr(win, "ucs_icon") and hasattr(win.ucs_icon, "set_rotation"):
                win.ucs_icon.set_rotation(rot)
            if win and hasattr(win, "floating_cli") and win.floating_cli.isVisible():
                win.floating_cli.append_log(tr("Orientation vue : {0} ({1:.0f}°)").format(label, rot))

    def _open_scu_menu(self, global_pos):
        menu = QMenu(self)
        menu.addAction(tr("SCU Général (Nord 0°)")).triggered.connect(lambda: self._apply_canvas_rotation(0.0, tr("Haut")))
        menu.addAction(tr("Pivoter +90° (Horaire)")).triggered.connect(
            lambda: self._apply_canvas_rotation((self._current_rotation + 90.0) % 360.0, f"{int((self._current_rotation + 90) % 360)}°")
        )
        menu.addAction(tr("Pivoter -90° (Anti-horaire)")).triggered.connect(
            lambda: self._apply_canvas_rotation((self._current_rotation - 90.0) % 360.0, f"{int((self._current_rotation - 90) % 360)}°")
        )
        menu.addSeparator()
        canvas = self.parent()
        if canvas and hasattr(canvas, "zoomToFullExtent"):
            menu.addAction(tr("Vue de départ (Zoom étendu)")).triggered.connect(canvas.zoomToFullExtent)
        _popup_menu(menu, global_pos)

    def mousePressEvent(self, event):
        canvas = self.parent()
        zone = self._hit_test(event.pos())
        if zone == "home":
            if canvas and hasattr(canvas, "zoomToFullExtent"):
                canvas.zoomToFullExtent()
            self._apply_canvas_rotation(0.0, tr("Haut"))
        elif zone == "ccw":
            new_rot = (self._current_rotation - 90.0) % 360.0
            self._apply_canvas_rotation(new_rot, tr("Haut") if new_rot == 0 else f"{int(new_rot)}°")
        elif zone == "cw":
            new_rot = (self._current_rotation + 90.0) % 360.0
            self._apply_canvas_rotation(new_rot, tr("Haut") if new_rot == 0 else f"{int(new_rot)}°")
        elif zone == "scu":
            self._open_scu_menu(self.mapToGlobal(event.pos()))
        elif zone == "edge_e":
            self._apply_canvas_rotation(90.0, tr("Droite"))
        elif zone == "edge_s":
            self._apply_canvas_rotation(180.0, tr("Bas"))
        elif zone == "edge_w":
            self._apply_canvas_rotation(270.0, tr("Gauche"))
        else:
            # top, edge_n, ring -> North up
            self._apply_canvas_rotation(0.0, tr("Haut"))
        event.accept()

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    @staticmethod
    def _grad(x1, y1, x2, y2, c1: QColor, c2: QColor):
        g = QtGui.QLinearGradient(QPointF(x1, y1), QPointF(x2, y2))
        g.setColorAt(0.0, c1)
        g.setColorAt(1.0, c2)
        return g

    def _palette(self, dark: bool) -> dict:
        t = theme_tokens(dark)
        pal = {
            "fg": tok(t, "text"),
            "dim": tok(t, "dim"),
            "ring": tok(t, "border_strong", alpha=220),
            "tick": tok(t, "border_strong", alpha=150),
            "halo": tok(t, "base", alpha=150) if dark else tok(t, "panel", alpha=190),
            "badge": tok(t, "overlay_bg"),
            "north": tok(t, "error"),
            "accent_fill": tok(t, "accent", alpha=160),
            "accent_stroke": tok(t, "accent_hover", "accent"),
            "on_accent": tok(t, "accent_text"),
            "scu_bg": tok(t, "panel", alpha=235),
            "scu_border": tok(t, "border"),
            "scu_hover_bg": tok(t, "accent_soft"),
            "shadow": tok(t, "base", alpha=120) if dark else tok(t, "border_strong", alpha=70),
        }
        if dark:
            c = tok(t, "border_strong")
            pal.update({
                "top": (c.lighter(106), c.darker(110)),
                "left": (c.darker(104), c.darker(128)),
                "right": (c.darker(138), c.darker(165)),
                "bottom": (c.darker(170), c.darker(210)),
                "face": (c.darker(112), c.darker(146)),
                "seam": tok(t, "base", alpha=220),
                "inner_rim": c.lighter(135),
                "outer_rim": c,
                "face_text": tok(t, "text_active", "text"),
            })
        else:
            pal.update({
                "top": (tok(t, "panel"), tok(t, "hover")),
                "left": (tok(t, "panel_alt"), tok(t, "border")),
                "right": (tok(t, "border"), tok(t, "border_strong")),
                "bottom": (tok(t, "border_strong"), tok(t, "border_strong").darker(118)),
                "face": (tok(t, "panel"), tok(t, "base")),
                "seam": tok(t, "border_strong", alpha=210),
                "inner_rim": tok(t, "panel"),
                "outer_rim": tok(t, "border_strong"),
                "face_text": tok(t, "text"),
            })
        return pal

    def paintEvent(self, event):
        dark = _canvas_is_dark(self)
        c = self._palette(dark)
        cx, cy = self.CX, self.CY
        hz = self._hover_zone

        p = QPainter(self)
        _antialias(p)
        p.setOpacity(1.0 if self._hovered_widget else 0.78)

        # 1. Soft halo + compass ring (rotates with the canvas)
        p.setPen(qenum(Qt, "PenStyle", "NoPen"))
        p.setBrush(QBrush(c["halo"]))
        p.drawEllipse(QPointF(cx, cy), self.R_RING + 5.0, self.R_RING + 5.0)

        p.save()
        p.translate(cx, cy)
        p.rotate(-self._current_rotation)
        r_ring = self.R_RING
        p.setPen(QPen(c["accent_stroke"] if hz == "ring" else c["ring"], 1.5))
        p.setBrush(qenum(Qt, "BrushStyle", "NoBrush"))
        p.drawEllipse(QPointF(0.0, 0.0), r_ring, r_ring)

        p.setPen(QPen(c["tick"], 1.0))
        for i in range(16):
            if i % 4 == 0:
                continue
            ang = math.radians(i * 22.5)
            r1, r2 = r_ring - 2.5, r_ring + 2.0
            p.drawLine(QPointF(r1 * math.cos(ang), r1 * math.sin(ang)), QPointF(r2 * math.cos(ang), r2 * math.sin(ang)))

        cardinals = (
            ("N", 0.0, -r_ring, c["north"], 9.5),
            ("E", r_ring, 0.0, c["fg"], 8.5),
            ("S", 0.0, r_ring, c["fg"], 8.5),
            ("O", -r_ring, 0.0, c["fg"], 8.5),
        )
        f = QFont(theme_font("base").family())
        f.setBold(True)
        for letter, lx, ly, col, px_sz in cardinals:
            p.save()
            p.translate(lx, ly)
            p.rotate(self._current_rotation)  # keep letters upright
            p.setPen(qenum(Qt, "PenStyle", "NoPen"))
            p.setBrush(QBrush(c["badge"]))
            p.drawRoundedRect(QRectF(-6.0, -5.0, 12.0, 10.0), 3.0, 3.0)
            f.setPixelSize(int(round(px_sz)))
            p.setFont(f)
            p.setPen(col)
            p.drawText(QRectF(-7.0, -6.0, 14.0, 12.0), qenum(Qt, "AlignmentFlag", "AlignCenter"), letter)
            p.restore()
        p.restore()

        # 2. Beveled cube
        oh, ih = self.OUTER_HALF, self.INNER_HALF
        p.setPen(qenum(Qt, "PenStyle", "NoPen"))
        p.setBrush(QBrush(c["shadow"]))
        p.drawRoundedRect(QRectF(cx - oh + 1.5, cy - oh + 2.0, oh * 2.0, oh * 2.0), 3.0, 3.0)

        facets = (
            ("edge_n", QPolygonF([QPointF(cx - oh, cy - oh), QPointF(cx + oh, cy - oh),
                                  QPointF(cx + ih, cy - ih), QPointF(cx - ih, cy - ih)]),
             self._grad(cx, cy - oh, cx, cy - ih, *c["top"])),
            ("edge_w", QPolygonF([QPointF(cx - oh, cy - oh), QPointF(cx - ih, cy - ih),
                                  QPointF(cx - ih, cy + ih), QPointF(cx - oh, cy + oh)]),
             self._grad(cx - oh, cy, cx - ih, cy, *c["left"])),
            ("edge_e", QPolygonF([QPointF(cx + ih, cy - ih), QPointF(cx + oh, cy - oh),
                                  QPointF(cx + oh, cy + oh), QPointF(cx + ih, cy + ih)]),
             self._grad(cx + ih, cy, cx + oh, cy, *c["right"])),
            ("edge_s", QPolygonF([QPointF(cx - ih, cy + ih), QPointF(cx + ih, cy + ih),
                                  QPointF(cx + oh, cy + oh), QPointF(cx - oh, cy + oh)]),
             self._grad(cx, cy + ih, cx, cy + oh, *c["bottom"])),
        )
        for zone_id, poly, grad in facets:
            p.setPen(QPen(c["seam"], 0.8))
            p.setBrush(QBrush(grad))
            p.drawPolygon(poly)
            if hz == zone_id:
                p.setPen(QPen(c["accent_stroke"], 1.2))
                p.setBrush(QBrush(c["accent_fill"]))
                p.drawPolygon(poly)

        p.setPen(QPen(c["outer_rim"], 1.0))
        p.setBrush(qenum(Qt, "BrushStyle", "NoBrush"))
        p.drawRect(QRectF(cx - oh, cy - oh, oh * 2.0, oh * 2.0))

        top_face = QRectF(cx - ih, cy - ih, ih * 2.0, ih * 2.0)
        p.setPen(QPen(c["inner_rim"], 1.0))
        p.setBrush(QBrush(self._grad(cx - ih, cy - ih, cx + ih, cy + ih, *c["face"])))
        p.drawRect(top_face)
        if hz == "top":
            p.setPen(QPen(c["accent_stroke"], 1.2))
            p.setBrush(QBrush(c["accent_fill"]))
            p.drawRect(top_face)
        font_h = QFont(theme_font("base").family())
        font_h.setPixelSize(9)
        font_h.setBold(True)
        p.setFont(font_h)
        p.setPen(c["on_accent"] if hz == "top" else c["face_text"])
        p.drawText(top_face, qenum(Qt, "AlignmentFlag", "AlignCenter"), tr("HAUT"))

        # 3. Home (top-left)
        if hz == "home":
            p.setPen(QPen(c["accent_stroke"], 1.0))
            p.setBrush(QBrush(c["accent_fill"]))
            p.drawEllipse(QRectF(4.0, 4.0, 19.0, 19.0))
        p.setPen(QPen(c["on_accent"] if hz == "home" else c["fg"], 1.35))
        p.setBrush(qenum(Qt, "BrushStyle", "NoBrush"))
        roof = QPainterPath()
        roof.moveTo(7.0, 13.0)
        roof.lineTo(13.5, 7.2)
        roof.lineTo(20.0, 13.0)
        p.drawPath(roof)
        p.drawRect(QRectF(9.5, 13.0, 8.0, 6.2))

        # 4. 90 deg rotation arrows (top-right)
        for zone_id, hover_rect, arc_rect, start, sweep, head in (
            ("ccw", QRectF(71.0, 4.0, 16.0, 16.0), QRectF(74.5, 7.5, 9.5, 9.5), 20.0, 210.0,
             [QPointF(73.2, 13.2), QPointF(76.2, 11.2), QPointF(76.5, 14.8)]),
            ("cw", QRectF(89.0, 4.0, 16.0, 16.0), QRectF(92.0, 7.5, 9.5, 9.5), 160.0, -210.0,
             [QPointF(102.8, 13.2), QPointF(99.8, 11.2), QPointF(99.5, 14.8)]),
        ):
            if hz == zone_id:
                p.setPen(QPen(c["accent_stroke"], 1.0))
                p.setBrush(QBrush(c["accent_fill"]))
                p.drawEllipse(hover_rect)
            col = c["on_accent"] if hz == zone_id else c["dim"]
            p.setPen(QPen(col, 1.35))
            p.setBrush(qenum(Qt, "BrushStyle", "NoBrush"))
            arc = QPainterPath()
            arc.arcMoveTo(arc_rect, start)
            arc.arcTo(arc_rect, start, sweep)
            p.drawPath(arc)
            p.setBrush(QBrush(col))
            p.drawPolygon(QPolygonF(head))

        # 5. SCU pill (y = 103..118, 4 px clear of the S badge)
        scu_rect = QRectF(*self.SCU_RECT)
        if hz == "scu":
            p.setPen(QPen(c["accent_stroke"], 1.0))
            p.setBrush(QBrush(c["scu_hover_bg"]))
        else:
            p.setPen(QPen(c["scu_border"], 1.0))
            p.setBrush(QBrush(c["scu_bg"]))
        p.drawRoundedRect(scu_rect, 3.0, 3.0)
        font_scu = QFont(theme_font("base").family())
        font_scu.setPixelSize(8)
        font_scu.setBold(True)
        p.setFont(font_scu)
        p.setPen(c["fg"])
        p.drawText(scu_rect, qenum(Qt, "AlignmentFlag", "AlignCenter"), "SCU ▾")
        p.end()


# Backward-compatible alias for existing studio window bindings
CadCompassWidget = CadViewCubeWidget


class CadNavigationBar(QFrame):
    """
    AutoCAD right-edge vertical Navigation Bar (§4.2): SteeringWheel, Pan, Zoom Extents,
    Zoom Window, Zoom In, Zoom Out, Orbit. 32 px wide translucent overlay docked to the
    right edge of the canvas, below the ViewCube.
    """

    RIGHT_MARGIN = 14

    def __init__(self, main_window, parent=None):
        super().__init__(parent)
        self.main_window = main_window
        self.setObjectName("CadNavBar")
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_StyledBackground"), True)
        self._dark = True
        self._dividers: List[QFrame] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 3, 2, 3)
        layout.setSpacing(2)

        mw = main_window
        groups = [
            [("nav_wheel", tr("Disque de navigation (Zoom Étendu)"), lambda: mw.canvas.zoomToFullExtent())],
            [("pan", tr("Panoramique (P)"), getattr(mw, "_action_set_pan", lambda: None))],
            [
                ("zoom_extents", tr("Zoom étendu (Z, E)"), lambda: mw.canvas.zoomToFullExtent()),
                ("zoom_window", tr("Zoom fenêtre (Z, W)"), getattr(mw, "_action_zoom_window", lambda: None)),
                ("zoom_in", tr("Zoom avant (+)"), getattr(mw, "_action_zoom_in", lambda: None)),
                ("zoom_out", tr("Zoom arrière (−)"), getattr(mw, "_action_zoom_out", lambda: None)),
            ],
            [("nav_orbit", tr("Orbite / Rotation 90°"), self._rotate_90)],
        ]
        self._nav_buttons = []
        for g_idx, grp in enumerate(groups):
            if g_idx > 0:
                div = QFrame(self)
                div.setObjectName("CadNavBarDivider")
                div.setFrameShape(qenum(QFrame, "Shape", "HLine"))
                div.setFixedHeight(1)
                layout.addWidget(div)
                self._dividers.append(div)
            for icon_name, tip, cb in grp:
                btn = QToolButton(self)
                btn.setObjectName(f"NavBtn_{icon_name}")
                btn.setIconSize(QSize(18, 18))
                btn.setFixedSize(28, 28)
                btn.setToolTip(tip)
                btn.setAutoRaise(True)
                btn.clicked.connect(lambda chk=False, fn=cb: fn())
                layout.addWidget(btn)
                self._nav_buttons.append((btn, icon_name))

        self.setFixedWidth(32)
        self.apply_theme(_canvas_is_dark(self))
        self.adjustSize()
        _watch_canvas_theme(self, self._on_theme_signal)
        if parent is not None:
            parent.installEventFilter(self)

    def _on_theme_signal(self, *args):
        if not is_deleted(self):
            self.apply_theme(_canvas_is_dark(self))

    def eventFilter(self, obj, event):
        if obj is self.parent() and event.type() == qenum(QEvent, "Type", "Resize"):
            self.dock_right()
        return False

    def dock_right(self, top: Optional[int] = None):
        """Keep the bar on the RIGHT edge of the canvas (right: 14 px, below the ViewCube)."""
        par = self.parent()
        if par is None or is_deleted(par):
            return
        if top is None:
            top = self.y() if self.y() > 0 else 138
        self.move(max(6, par.width() - self.width() - self.RIGHT_MARGIN), int(top))

    def _rotate_90(self):
        mw = self.main_window
        if mw and hasattr(mw, "canvas") and hasattr(mw.canvas, "setRotation"):
            rot = (mw.canvas.rotation() + 90.0) % 360.0
            mw.canvas.setRotation(rot)
            mw.canvas.refresh()
            if hasattr(mw, "compass_widget"):
                mw.compass_widget.set_rotation(rot)
            if hasattr(mw, "ucs_icon") and hasattr(mw.ucs_icon, "set_rotation"):
                mw.ucs_icon.set_rotation(rot)

    def apply_theme(self, dark: bool):
        self._dark = bool(dark)
        t = theme_tokens(self._dark)
        overlay = _qss_snippet("overlay_qss", t, "QFrame#CadNavBar", 4) or (
            f"QFrame#CadNavBar {{ background: {t.get('overlay_bg')}; border: 1px solid {t.get('overlay_border')};"
            f" border-radius: 4px; }}"
        )
        self.setStyleSheet(
            overlay
            + f"QFrame#CadNavBar QToolButton {{ background: transparent; border: 1px solid transparent;"
            f" border-radius: 3px; padding: 3px; }}"
            f"QFrame#CadNavBar QToolButton:hover {{ background: {t.get('hover')}; border-color: {t.get('accent')}; }}"
            f"QFrame#CadNavBar QToolButton:pressed {{ background: {t.get('accent_soft')}; border-color: {t.get('accent')}; }}"
            f"QFrame#CadNavBarDivider {{ background: {t.get('border')}; border: none; margin: 1px 4px; }}"
        )
        self._refresh_icon_pixmaps()

    def _refresh_icon_pixmaps(self):
        for btn, name in self._nav_buttons:
            btn.setIcon(CadIconFactory.get_icon(name, 18, dark=self._dark))

    def refresh_icons(self, dark: bool = True):
        """Studio hook on theme change: the bar follows the canvas it floats on."""
        self.apply_theme(_canvas_is_dark(self))


class CadUcsIconWidget(QWidget):
    """Colored WCS/UCS origin axis glyph (bottom-left of the canvas)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(64, 64)
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_TransparentForMouseEvents"), True)
        self._rotation = 0.0
        _watch_canvas_theme(self, self._on_theme_signal)

    def _on_theme_signal(self, *args):
        if not is_deleted(self):
            self.update()

    def set_rotation(self, angle: float):
        self._rotation = float(angle) % 360.0
        self.update()

    def paintEvent(self, event):
        t = theme_tokens(_canvas_is_dark(self))
        xcol = tok(t, "ucs_x")
        ycol = tok(t, "ucs_y")
        origin_col = tok(t, "dim")

        p = QPainter(self)
        _antialias(p)
        ox, oy = 14.0, 50.0
        if abs(self._rotation) > 0.1:
            p.translate(32.0, 32.0)
            p.rotate(-self._rotation)
            p.translate(-32.0, -32.0)

        p.setPen(QPen(origin_col, 1.1))
        p.setBrush(qenum(Qt, "BrushStyle", "NoBrush"))
        p.drawRect(QRectF(ox - 3.5, oy - 3.5, 7.0, 7.0))

        p.setPen(QPen(xcol, 1.7))
        p.drawLine(QPointF(ox + 3.5, oy), QPointF(ox + 34.0, oy))
        p.setBrush(QBrush(xcol))
        p.setPen(qenum(Qt, "PenStyle", "NoPen"))
        p.drawPolygon(QPolygonF([QPointF(ox + 40.0, oy), QPointF(ox + 32.0, oy - 3.2), QPointF(ox + 32.0, oy + 3.2)]))

        p.setPen(QPen(ycol, 1.7))
        p.drawLine(QPointF(ox, oy - 3.5), QPointF(ox, oy - 34.0))
        p.setBrush(QBrush(ycol))
        p.setPen(qenum(Qt, "PenStyle", "NoPen"))
        p.drawPolygon(QPolygonF([QPointF(ox, oy - 40.0), QPointF(ox - 3.2, oy - 32.0), QPointF(ox + 3.2, oy - 32.0)]))

        font = QFont(theme_font("base").family())
        font.setPixelSize(10)
        font.setBold(True)
        p.setFont(font)
        p.setPen(xcol)
        p.drawText(QPointF(ox + 42.0, oy + 4.0), "X")
        p.setPen(ycol)
        p.drawText(QPointF(ox - 3.5, oy - 41.5), "Y")
        p.end()


class CadDynamicInput(QWidget):
    """
    AutoCAD Dynamic Input cursor HUD (§3.2, D8).

    - Prompt pill (UI font, ``[▾]`` cue when the prompt has options).
    - Two input boxes: Distance + Angle (a reference point exists) or X + Y.
      Live values follow the cursor; typing goes into the focused box,
      Tab locks the typed value (padlock glyph, warn colour) and moves focus
      to the next box, Enter commits through the command-line path
      (:meth:`commit_text` builds the text, the map tool submits it).
    - Painted (no stylesheet re-polish per mouse move), every colour from tokens.
    - Transparent for mouse events; never takes keyboard focus from the canvas.
    - 100% backward compatible with ``show_at(pixel_pos, prompt, detail)`` and
      ``show_dynamic(...)``.
    """

    OFFSET = 18
    MARGIN = 8
    GAP = 4
    BOX_H = 20

    def __init__(self, canvas):
        super().__init__(canvas)
        self.setObjectName("CadDynamicInput")
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_TransparentForMouseEvents"), True)
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_TranslucentBackground"), True)
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_NoSystemBackground"), True)
        self.setFocusPolicy(qenum(Qt, "FocusPolicy", "NoFocus"))

        self._dark = True
        self._colors = {}
        self._active_field = 0
        self._locked1 = False
        self._locked2 = False
        self._buffers = ["", ""]
        self._locked_text = ["", ""]
        self._live = ["", ""]
        self._mode = "polar"
        self._prompt = ""
        self._has_options = False
        self._last_text = ""
        self._layout_cache = None

        self._prompt_font = theme_font("base")
        self._prompt_fm = QtGui.QFontMetrics(self._prompt_font)
        self._field_font = theme_font("dyn", mono=True)
        self._field_font.setBold(True)
        self._field_fm = QtGui.QFontMetrics(self._field_font)

        self.apply_theme(_canvas_is_dark(self))
        _watch_canvas_theme(self, self._on_theme_signal)
        self.hide()

    # ------------------------------------------------------------------
    # Theme
    # ------------------------------------------------------------------
    def _on_theme_signal(self, *args):
        if not is_deleted(self):
            self.apply_theme(_canvas_is_dark(self))

    def apply_theme(self, dark: bool):
        self._dark = bool(dark)
        t = theme_tokens(self._dark)
        self._colors = {
            "pill_bg": tok(t, "dyn_bg", "overlay_bg"),
            "pill_border": tok(t, "overlay_border", "border_strong"),
            "pill_text": tok(t, "text"),
            "cue": tok(t, "accent_hover", "accent"),
            "field_bg": tok(t, "dyn_field_bg", "panel"),
            "field_border": tok(t, "border"),
            "field_text": tok(t, "dim"),
            "focus_bg": tok(t, "dyn_field_focus", "accent_soft"),
            "focus_border": tok(t, "accent"),
            "focus_text": tok(t, "text_active", "text") if self._dark else tok(t, "text"),
            "lock": tok(t, "warn"),
            "sep": tok(t, "dim"),
        }
        self.update()

    # ------------------------------------------------------------------
    # Legacy / public read-outs
    # ------------------------------------------------------------------
    def text(self) -> str:
        """Backward-compatible accessor (legacy callers treated CadDynamicInput like QLabel)."""
        return self._last_text

    @property
    def active_field(self) -> int:
        return self._active_field

    @property
    def mode(self) -> str:
        return self._mode

    def field_values(self):
        """Displayed text of both boxes (typed buffer > locked value > live value)."""
        return (self._display_value(0), self._display_value(1))

    def _display_value(self, idx: int) -> str:
        if self._buffers[idx]:
            return self._buffers[idx]
        if self._is_locked(idx):
            return self._locked_text[idx]
        return self._live[idx]

    def _is_locked(self, idx: int) -> bool:
        return self._locked1 if idx == 0 else self._locked2

    def _set_locked(self, idx: int, val: bool):
        if idx == 0:
            self._locked1 = bool(val)
        else:
            self._locked2 = bool(val)

    # ------------------------------------------------------------------
    # Keyboard editing (driven by CadMapTool; focus stays on the canvas)
    # ------------------------------------------------------------------
    def has_input(self) -> bool:
        return bool(self._buffers[0] or self._buffers[1] or self._locked1 or self._locked2)

    def is_typing(self) -> bool:
        return bool(self._buffers[0] or self._buffers[1])

    def type_text(self, text: str):
        if not text:
            return
        idx = self._active_field
        self._buffers[idx] += text
        if self._is_locked(idx):
            self._set_locked(idx, False)
        self._relayout()

    def backspace(self) -> bool:
        idx = self._active_field
        if self._buffers[idx]:
            self._buffers[idx] = self._buffers[idx][:-1]
        elif self._is_locked(idx):
            self._set_locked(idx, False)
            self._locked_text[idx] = ""
        else:
            return False
        self._relayout()
        return True

    def cycle_field(self, backwards: bool = False):
        """Tab: lock the typed value of the focused box, then focus the next box."""
        idx = self._active_field
        buf = self._buffers[idx].strip()
        if buf and _to_float(buf) is not None:
            self._locked_text[idx] = buf
            self._set_locked(idx, True)
            self._buffers[idx] = ""
        self._active_field = (idx - 1) % 2 if backwards else (idx + 1) % 2
        self._relayout()

    def reset_input(self):
        """Forget typed / locked values (after commit, Esc or a new prompt)."""
        self._buffers = ["", ""]
        self._locked_text = ["", ""]
        self._locked1 = self._locked2 = False
        self._active_field = 0
        self._relayout()

    def locked_values(self):
        """(value1, value2) floats for locked or currently typed numeric boxes, else None."""
        out = []
        for idx in (0, 1):
            raw = self._buffers[idx] or (self._locked_text[idx] if self._is_locked(idx) else "")
            out.append(_to_float(raw) if raw else None)
        return tuple(out)

    def raw_input_text(self) -> str:
        return (self._buffers[0] or self._locked_text[0] or "").strip()

    def commit_text(self, live1: Optional[float] = None, live2: Optional[float] = None, polar_builder=None) -> str:
        """
        Text to submit on Enter (same syntax as the command line):
        - only box 1 typed (number or keyword) -> the raw text (radius, DDE distance, option);
        - polar mode with an angle -> ``@dist<angle`` (or ``polar_builder(dist, ang)``);
        - cartesian mode with X and Y -> ``X,Y``.
        """
        v1, v2 = self.locked_values()
        raw1 = self.raw_input_text()
        has2 = bool(self._buffers[1] or self._locked2)
        if not has2:
            return raw1
        if raw1 and v1 is None:
            return raw1  # keyword typed in box 1
        if self._mode == "polar":
            dist = v1 if v1 is not None else live1
            ang = v2 if v2 is not None else live2
            if dist is None or ang is None:
                return raw1
            if callable(polar_builder):
                txt = polar_builder(dist, ang)
                if txt:
                    return txt
            return f"@{_fmt_num(dist)}<{_fmt_num(ang)}"
        x = v1 if v1 is not None else live1
        y = v2 if v2 is not None else live2
        if x is None or y is None:
            return raw1
        return f"{_fmt_num(x)},{_fmt_num(y)}"

    # ------------------------------------------------------------------
    # Showing
    # ------------------------------------------------------------------
    def show_dynamic(
        self,
        pixel_pos,
        prompt: str,
        val1: str,
        val2: str = "",
        mode: str = "polar",
        active_field: Optional[int] = None,
        locked1: Optional[bool] = None,
        locked2: Optional[bool] = None,
        has_options: bool = False,
    ):
        """Show the HUD near the cursor; ``val1``/``val2`` are the live (cursor) values."""
        if active_field is not None:
            self._active_field = 0 if int(active_field) == 0 else 1
        if locked1 is not None and bool(locked1) != self._locked1:
            self._locked1 = bool(locked1)
            if self._locked1 and not self._locked_text[0]:
                self._locked_text[0] = (val1 or "").strip()
        if locked2 is not None and bool(locked2) != self._locked2:
            self._locked2 = bool(locked2)
            if self._locked2 and not self._locked_text[1]:
                self._locked_text[1] = (val2 or "").strip()
        if mode != self._mode:
            self._mode = mode
        clean_prompt = (prompt or "").strip()
        if len(clean_prompt) > 54:
            clean_prompt = clean_prompt[:51] + "…"
        self._prompt = clean_prompt
        self._has_options = bool(has_options and clean_prompt and "▾" not in clean_prompt)
        self._live = [(val1 or "").strip(), (val2 or "").strip()]

        v1, v2 = self.field_values()
        if not clean_prompt and not v1 and not v2:
            self.hide()
            return
        self._last_text = f"{clean_prompt} {v1} {v2}".strip()
        self._relayout(update=False)

        w, h = self.width(), self.height()
        x = int(pixel_pos.x()) + self.OFFSET
        y = int(pixel_pos.y()) + self.OFFSET
        canvas = self.parent()
        if canvas is not None:
            cw, ch = canvas.width(), canvas.height()
            if x + w > cw - self.MARGIN:
                x = int(pixel_pos.x()) - w - self.OFFSET
            if y + h > ch - self.MARGIN:
                y = int(pixel_pos.y()) - h - self.OFFSET
        x, y = max(self.MARGIN, x), max(self.MARGIN, y)
        if self.x() != x or self.y() != y:
            self.move(x, y)
        if not self.isVisible():
            self.show()
            self.raise_()
        self.update()

    def show_at(self, pixel_pos, prompt: str, detail: str):
        """Backward-compatible helper parsing 'dist ∠ ang°' or 'x , y' into the two boxes."""
        detail = (detail or "").strip()
        has_opts = "[" in (prompt or "") and "]" in (prompt or "")
        val1, val2, mode = detail, "", "polar"
        if "∠" in detail:
            a, b = detail.split("∠", 1)
            val1, val2, mode = a.strip(), b.strip(), "polar"
        elif "," in detail:
            a, b = detail.split(",", 1)
            val1, val2, mode = a.strip(), b.strip(), "cartesian"
        self.show_dynamic(pixel_pos, prompt, val1, val2, mode=mode, has_options=has_opts)

    # ------------------------------------------------------------------
    # Layout & painting
    # ------------------------------------------------------------------
    def _text_w(self, fm, text: str) -> int:
        return fm.horizontalAdvance(text) if hasattr(fm, "horizontalAdvance") else fm.width(text)

    def _relayout(self, update: bool = True):
        prompt = self._prompt + ("  [▾]" if self._has_options else "")
        v1, v2 = self.field_values()
        key = (prompt, v1, v2, self._locked1, self._locked2, self._active_field, self._mode)
        if key != self._layout_cache:
            self._layout_cache = key
            pw = self._text_w(self._prompt_fm, prompt) + 14 if prompt else 0
            ph = self._prompt_fm.height() + 6 if prompt else 0
            f1 = self._field_w(0, v1)
            f2 = self._field_w(1, v2)
            sep_w = self._text_w(self._field_fm, "∠") + 2 if (v1 and v2) else 0
            fields_w = f1 + (self.GAP + sep_w + self.GAP if v2 and v1 else 0) + f2
            total_w = max(pw, fields_w) + 2
            total_h = ph + (3 if ph and (v1 or v2) else 0) + (self.BOX_H if (v1 or v2) else 0) + 2
            self._geom = (prompt, pw, ph, f1, f2, sep_w)
            if self.width() != total_w or self.height() != total_h:
                self.resize(max(1, total_w), max(1, total_h))
        if update:
            self.update()

    def _field_w(self, idx: int, text: str) -> int:
        if not text:
            return 0
        base = 62 if idx == 0 else 56
        lock = 12 if self._is_locked(idx) and not self._buffers[idx] else 0
        caret = 3 if (self._active_field == idx and self._buffers[idx]) else 0
        return max(base, self._text_w(self._field_fm, text) + 14 + lock + caret)

    def _paint_lock(self, p: QPainter, x: float, y: float, col: QColor):
        """8 px vector padlock (no emoji font fallback)."""
        p.setPen(QPen(col, 1.2))
        p.setBrush(qenum(Qt, "BrushStyle", "NoBrush"))
        p.drawArc(QRectF(x + 1.5, y, 5.0, 6.0), 0, 180 * 16)
        p.setPen(qenum(Qt, "PenStyle", "NoPen"))
        p.setBrush(QBrush(col))
        p.drawRoundedRect(QRectF(x, y + 3.0, 8.0, 5.5), 1.0, 1.0)

    def paintEvent(self, event):
        if not getattr(self, "_geom", None):
            return
        prompt, pw, ph, f1, f2, sep_w = self._geom
        v1, v2 = self.field_values()
        c = self._colors
        p = QPainter(self)
        _antialias(p)
        y = 1.0
        if prompt:
            rect = QRectF(1.0, y, pw, ph)
            p.setPen(QPen(c["pill_border"], 1.0))
            p.setBrush(QBrush(c["pill_bg"]))
            p.drawRoundedRect(rect, 3.0, 3.0)
            p.setFont(self._prompt_font)
            p.setPen(c["pill_text"])
            p.drawText(rect.adjusted(7, 0, -7, 0), qenum(Qt, "AlignmentFlag", "AlignVCenter"), prompt)
            y += ph + 3.0
        x = 1.0
        p.setFont(self._field_font)
        for idx, (fw, text) in enumerate(((f1, v1), (f2, v2))):
            if not text:
                continue
            if idx == 1 and v1 and sep_w:
                p.setPen(c["sep"])
                p.drawText(QRectF(x + self.GAP, y, sep_w, self.BOX_H), qenum(Qt, "AlignmentFlag", "AlignCenter"),
                           "∠" if self._mode == "polar" else ",")
                x += self.GAP + sep_w + self.GAP
            locked = self._is_locked(idx) and not self._buffers[idx]
            focused = (idx == self._active_field)
            rect = QRectF(x, y, fw, self.BOX_H)
            if focused:
                bg, border, fg, bw = c["focus_bg"], c["focus_border"], c["focus_text"], 1.5
            else:
                bg, border, fg, bw = c["field_bg"], c["field_border"], c["field_text"], 1.0
            if locked:
                border, bw = c["lock"], 1.0 if not focused else 1.5
            p.setPen(QPen(border, bw))
            p.setBrush(QBrush(bg))
            p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 2.0, 2.0)
            text_rect = rect.adjusted(6, 0, -(18 if locked else 6), 0)
            p.setPen(fg)
            p.drawText(text_rect, qenum(Qt, "AlignmentFlag", "AlignVCenter"), text)
            if focused and self._buffers[idx]:
                tx = text_rect.x() + self._text_w(self._field_fm, text) + 1.5
                p.setPen(QPen(fg, 1.0))
                p.drawLine(QPointF(tx, y + 4.0), QPointF(tx, y + self.BOX_H - 4.0))
            if locked:
                self._paint_lock(p, rect.right() - 13.0, y + 5.5, c["lock"])
            x += fw
        p.end()


def _to_float(text: str) -> Optional[float]:
    try:
        val = float(str(text).strip().rstrip("°").strip())
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _fmt_num(val: float) -> str:
    txt = f"{float(val):.9f}".rstrip("0").rstrip(".")
    return txt if txt not in ("", "-0") else "0"


class CadModernStatusBar(QFrame):
    """
    AutoCAD 2025 Studio Status Bar:
    - Coordinates (Consolas 9pt Bold), CRS selector, Target Layer badge, prompt spacer.
    - Right drafting toggles in authentic AutoCAD order:
      MODEL | GRID SNAP ORTHO POLAR OSNAP OTRACK DYN LWT ISO | SINGLE Scale Combo | Gear, Theme, Clean Screen.
    - Full Dark & Light theme switching via `apply_theme(dark: bool)` (zero hardcoded dark leftovers in Light!).
    """

    # Token-driven toggle QSS (D5: no hard-coded dark inline QSS). Kept as class
    # constants for backward compatibility; apply_theme() regenerates them live.
    MODE_BUTTON_STYLE_DARK = _mode_button_qss(theme_tokens(True))
    MODE_BUTTON_STYLE_LIGHT = _mode_button_qss(theme_tokens(False))

    # Backward-compatible class constant
    MODE_BUTTON_STYLE = MODE_BUTTON_STYLE_DARK

    _STANDARD_SCALES = [
        "1:1", "1:2", "1:5", "1:10", "1:20", "1:50",
        "1:100", "1:200", "1:500", "1:1000", "1:2000", "1:5000",
    ]

    def __init__(self, main_window, parent=None):
        super().__init__(parent)
        self.setObjectName("CadModernStatusBar")
        self.main_window = main_window
        self.setSizePolicy(qenum(QSizePolicy, "Policy", "Expanding"), qenum(QSizePolicy, "Policy", "Fixed"))
        self._decimals = 3
        self._units = ""
        self._dark = True
        self._syncing_scale = False
        self._mode_buttons: List[QToolButton] = []
        self._separators: List[QFrame] = []

        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(6, 2, 6, 2)
        self.layout.setSpacing(6)
        ignored = qenum(QSizePolicy, "Policy", "Ignored")
        preferred = qenum(QSizePolicy, "Policy", "Preferred")

        # 1. Coordinates in canvas CRS (crisp compact AutoCAD monospace)
        self._coord_format = "decimal"  # decimal | dms (geographic) | relative (projected)
        self._ref_point = None
        self._crs_geographic = None
        self._last_xy = None
        self.lbl_coords = QLabel("0.000, 0.000, 0.000", self)
        self.lbl_coords.setObjectName("CoordsLabel")
        f_coord = theme_font("coords", mono=True)
        f_coord.setBold(True)
        self.lbl_coords.setFont(f_coord)
        self.lbl_coords.setToolTip(tr("Coordonnées du curseur dans le SCR du projet — cliquez pour changer le format"))
        self.lbl_coords.setCursor(qenum(Qt, "CursorShape", "PointingHandCursor"))
        self.lbl_coords.setFixedWidth(165)
        self.lbl_coords.setSizePolicy(qenum(QSizePolicy, "Policy", "Fixed"), preferred)
        self.lbl_coords.mousePressEvent = self._on_coords_clicked
        self.layout.addWidget(self.lbl_coords, 0)

        # 2. CRS selector (click to change the project CRS)
        self.btn_crs = QToolButton(self)
        self.btn_crs.setObjectName("CrsButton")
        self.btn_crs.setText("EPSG:—")
        self.btn_crs.setIcon(CadIconFactory.get_icon("crs_check", 14, dark=_live_dark()))
        self.btn_crs.setToolButtonStyle(qenum(Qt, "ToolButtonStyle", "ToolButtonTextBesideIcon"))
        self.btn_crs.setToolTip(tr("SCR du projet — cliquez pour le modifier"))
        self.btn_crs.clicked.connect(self._choose_crs)
        self.layout.addWidget(self.btn_crs)
        self.lbl_crs = self.btn_crs  # backward-compatible alias

        # 3. Target layer badge (docked into CadDrawingTabBar right side by CadStudioMainWindow)
        self.lbl_target = QLabel(self)
        self.lbl_target.setObjectName("TargetLayerBadge")
        self.lbl_target.setMinimumWidth(30)
        self.lbl_target.setMaximumWidth(340)
        self.lbl_target.setSizePolicy(preferred, preferred)
        self.lbl_target.setAlignment(qenum(Qt, "AlignmentFlag", "AlignCenter"))
        self.layout.addWidget(self.lbl_target, 0)

        # 4. Command prompt (useful while the floating CLI is hidden)
        self.lbl_cmd_prompt = QLabel("", self)
        self.lbl_cmd_prompt.setObjectName("CmdPromptLabel")
        self.lbl_cmd_prompt.setMinimumWidth(0)
        self.lbl_cmd_prompt.setSizePolicy(ignored, preferred)
        self.layout.addWidget(self.lbl_cmd_prompt, 1)

        self._add_bar_separator()

        # 5. AutoCAD 2025 Drafting Status Bar Toggles
        self.toggles_container = QWidget()
        self.toggles_container.setObjectName("CadStatusBarTogglesContainer")
        self.toggles_layout = QHBoxLayout(self.toggles_container)
        self.toggles_layout.setContentsMargins(0, 0, 0, 0)
        self.toggles_layout.setSpacing(2)

        self.scroll_area = CadStatusBarScrollArea(self)
        self.scroll_area.setWidget(self.toggles_container)
        self.scroll_area.setSizePolicy(preferred, preferred)
        self.layout.addWidget(self.scroll_area, 0)

        mw = self.main_window

        # MODEL / PAPER placed FIRST (left of drafting toggles — authentic AutoCAD 2025 order)
        self.btn_model_space = self._create_mode_button(
            text="MODEL",
            tooltip=tr("<b>Espace Objet / Papier</b> (MODEL / PAPER)<br>Cliquez pour basculer"),
            flag_name=None,
            toggle_method="_toggle_model_paper_space",
            default=True,
            object_name="BtnModelSpace",
            width=48,
        )
        self.lbl_model = self.btn_model_space

        self._add_separator()

        self.btn_grid = self._create_mode_button(
            text="GRID",
            tooltip=tr("<b>Grille de dessin</b> (F7)"),
            flag_name="mode_grid",
            toggle_method="_toggle_grid",
            default=True,
            object_name="BtnGrid",
            width=42,
        )
        self.btn_snap = self._create_mode_button(
            text="SNAP",
            tooltip=tr("<b>Accrochage à la grille</b> (F9)"),
            flag_name="mode_snap",
            toggle_method="_toggle_snap",
            default=False,
            object_name="BtnSnap",
            width=42,
        )
        self.btn_ortho = self._create_mode_button(
            text="ORTHO",
            tooltip=tr("<b>Mode orthogonal</b> (F8)"),
            flag_name="mode_ortho",
            toggle_method="_toggle_ortho",
            default=False,
            object_name="BtnOrtho",
            width=48,
        )
        self.btn_polar = self._create_mode_button(
            text="POLAR",
            tooltip=tr("<b>Repérage polaire</b> (F10)"),
            flag_name="mode_polar",
            toggle_method="_toggle_polar",
            default=False,
            object_name="BtnPolar",
            width=48,
        )
        self.btn_osnap = self._create_mode_button(
            text="OSNAP",
            tooltip=tr("<b>Accrochage aux objets</b> (F3)<br>Clic droit pour les options d'accrochage"),
            flag_name="mode_osnap",
            toggle_method="_toggle_osnap",
            default=True,
            object_name="BtnOsnap",
            width=62,
        )
        self._setup_osnap_menu()

        self.btn_otrack = self._create_mode_button(
            text="OTRACK",
            tooltip=tr("<b>Repérage d'accrochage aux objets</b> (F11)"),
            flag_name="mode_otrack",
            toggle_method="_toggle_otrack",
            default=False,
            object_name="BtnOtrack",
            width=52,
        )
        self.btn_dyn = self._create_mode_button(
            text="DYN",
            tooltip=tr("<b>Saisie dynamique</b> (F12)"),
            flag_name="mode_dyn",
            toggle_method="_toggle_dyn",
            default=True,
            object_name="BtnDyn",
            width=40,
        )
        self.btn_lwt = self._create_mode_button(
            text="LWT",
            tooltip=tr("<b>Afficher les épaisseurs de ligne</b> (LWT)"),
            flag_name="mode_lwt",
            toggle_method="_toggle_lwt",
            default=True,
            object_name="BtnLwt",
            width=38,
        )
        self.btn_isodraft = self._create_mode_button(
            text="ISO",
            tooltip=tr("<b>Dessin isométrique</b> (ISODRAFT)"),
            flag_name="mode_isodraft",
            toggle_method="_toggle_isodraft",
            default=False,
            object_name="BtnIsodraft",
            width=34,
        )

        self._add_separator()

        # SINGLE unified AutoCAD 2025 Scale Combo (eliminates duplicate 1:100 + 1:1!)
        self.combo_annotation_scale = QComboBox(self.toggles_container)
        self.combo_annotation_scale.setObjectName("ComboAnnotationScale")
        self.combo_annotation_scale.setEditable(True)
        self.combo_annotation_scale.addItems(self._STANDARD_SCALES)
        self.combo_annotation_scale.setCurrentText("1:100")
        self.combo_annotation_scale.setToolTip(tr("<b>Échelle d'annotation et de vue</b> (AutoCAD 2025)"))
        self.combo_annotation_scale.setFixedHeight(22)
        self.combo_annotation_scale.setMinimumWidth(78)
        self.combo_annotation_scale.setMaximumWidth(96)
        self.combo_annotation_scale.currentTextChanged.connect(self._on_unified_scale_changed)

        # Keep backward-compatible Python aliases pointing to the SAME single widget
        self.combo_scale = self.combo_annotation_scale
        self.combo_anno_scale = self.combo_annotation_scale
        self.toggles_layout.addWidget(self.combo_annotation_scale)

        self._add_separator()

        # Workspace gear + Compact Theme Toggle + Clean Screen
        self.btn_workspace = QToolButton(self.toggles_container)
        self.btn_workspace.setObjectName("BtnWorkspaceGear")
        self.btn_workspace.setIcon(CadIconFactory.get_icon("workspace_gear", 15, dark=_live_dark()))
        self.btn_workspace.setToolTip(tr("<b>Changement d'espace de travail</b> (AutoCAD)"))
        self.btn_workspace.setFixedSize(24, 22)
        ws_menu = QMenu(self.btn_workspace)
        for idx, ws_name in enumerate([tr("Dessin 2D et annotation"), tr("Données CAO / SIG"), tr("Cadastre & Topographie")]):
            ws_menu.addAction(ws_name).triggered.connect(
                lambda chk=False, i=idx: mw.ribbon.combo_workspace.setCurrentIndex(i) if hasattr(mw, "ribbon") else None
            )
        self.btn_workspace.setPopupMode(qenum(QToolButton, "ToolButtonPopupMode", "InstantPopup"))
        self.btn_workspace.setMenu(ws_menu)
        self.toggles_layout.addWidget(self.btn_workspace)

        # Compact checkable Theme Toggle (icon-only 26x22 so status bar stays sleek at 1280px)
        self.btn_theme = QToolButton(self.toggles_container)
        self.btn_theme.setObjectName("BtnThemeToggle")
        self.btn_theme.setIcon(CadIconFactory.get_icon("theme", 15, dark=_live_dark()))
        self.btn_theme.setToolTip(tr("<b>Thème Sombre / Clair CAO</b><br>Bascule le thème du Studio sans modifier QGIS"))
        self.btn_theme.setCheckable(True)
        self.btn_theme.setChecked(bool(getattr(mw, "cad_dark", True)))
        self.btn_theme.setFixedSize(26, 22)
        if hasattr(mw, "_toggle_theme"):
            self.btn_theme.clicked.connect(mw._toggle_theme)
        self.toggles_layout.addWidget(self.btn_theme)

        self.btn_clean_screen = QToolButton(self.toggles_container)
        self.btn_clean_screen.setObjectName("BtnCleanScreen")
        self.btn_clean_screen.setIcon(CadIconFactory.get_icon("clean_screen", 15, dark=_live_dark()))
        self.btn_clean_screen.setToolTip(tr("<b>Écran propre</b> (Ctrl+0)<br>Masque ruban et palettes"))
        self.btn_clean_screen.setFixedSize(26, 22)
        if hasattr(mw, "_toggle_clean_screen"):
            self.btn_clean_screen.clicked.connect(mw._toggle_clean_screen)
        self.toggles_layout.addWidget(self.btn_clean_screen)

        self._last_layer_ref = None
        self._tokens = {}
        self.apply_theme(bool(getattr(mw, "cad_dark", True)))
        self.set_target_layer(None)
        connect_theme_observer(self._on_theme_signal)
        bar_h = max(30, self.toggles_container.sizeHint().height() + 4, self.lbl_coords.sizeHint().height() + 6)
        self.setFixedHeight(bar_h)

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setHeight(30)
        return hint

    def minimumSizeHint(self):
        return QSize(320, 30)

    def _on_theme_signal(self, resolved=None, *args):
        if is_deleted(self):
            return
        if isinstance(resolved, str) and resolved in ("dark", "light"):
            self.apply_theme(resolved == "dark")
        else:
            self.apply_theme(bool(getattr(self.main_window, "cad_dark", self._dark)))

    def apply_theme(self, dark: bool):
        """Restyle every status-bar widget from cad_theme tokens & QSS snippets (Dark or Light)."""
        self._dark = bool(dark)
        t = theme_tokens(self._dark)
        self._tokens = t
        btn_style = _mode_button_qss(t, "QToolButton")
        osnap_extra = (
            "QToolButton#BtnOsnap { padding-right: 12px; }"
            "QToolButton#BtnOsnap::menu-indicator {"
            " subcontrol-position: right center; subcontrol-origin: padding; width: 8px; right: 3px;"
            "}"
        )
        for btn in self._mode_buttons:
            btn.setStyleSheet(btn_style + (osnap_extra if btn is self.btn_osnap else ""))
            self._fit_mode_button(btn)
        icon_btn_qss = _mode_button_qss(t, "QToolButton") + "QToolButton { padding: 0px; min-width: 0px; }"
        for btn in (self.btn_workspace, self.btn_theme, self.btn_clean_screen):
            btn.setStyleSheet(icon_btn_qss + "QToolButton::menu-indicator { image: none; width: 0px; }")

        self.lbl_coords.setStyleSheet(
            _qss_snippet("coords_label_qss", t, "QLabel#CoordsLabel")
            or f"QLabel#CoordsLabel {{ color: {t.get('text')}; font-weight: bold; padding: 0px 4px; }}"
        )
        self.lbl_target.setStyleSheet(
            _qss_snippet("badge_qss", t, "neutral", "QLabel#TargetLayerBadge")
            + f"QLabel#TargetLayerBadge {{ font-size: 8.5pt; }}"
            f"QLabel#TargetLayerBadge[warn=\"true\"] {{ color: {t.get('warn')}; }}"
        )
        self.combo_annotation_scale.setStyleSheet(
            _qss_snippet("combo_qss", t, "QComboBox#ComboAnnotationScale")
            + "QComboBox#ComboAnnotationScale { min-width: 72px; max-height: 22px; }"
        )
        for sep in self._separators:
            sep.setStyleSheet(f"background-color: {t.get('border')}; border: none; margin: 2px 3px;")

        self.btn_crs.setIcon(CadIconFactory.get_icon("crs_check", 14, dark=self._dark))
        self.btn_workspace.setIcon(CadIconFactory.get_icon("workspace_gear", 15, dark=self._dark))
        self.btn_theme.setIcon(CadIconFactory.get_icon("theme", 15, dark=self._dark))
        self.btn_clean_screen.setIcon(CadIconFactory.get_icon("clean_screen", 15, dark=self._dark))

        if self._last_layer_ref is not None or self.lbl_target.text():
            self.set_target_layer(self._last_layer_ref)

    def _fit_mode_button(self, btn: QToolButton):
        """Never elide toggle labels (MODEL, ORTHO, OTRACK...): width from the real bold font."""
        btn.ensurePolished()
        f = QFont(btn.font())
        f.setBold(True)
        fm = QtGui.QFontMetrics(f)
        text = btn.text()
        adv = fm.horizontalAdvance(text) if hasattr(fm, "horizontalAdvance") else fm.width(text)
        extra = 26 if btn is getattr(self, "btn_osnap", None) else 14
        min_w = int(btn.property("cadMinWidth") or 0)
        btn.setFixedWidth(max(min_w, adv + extra))

    def _on_unified_scale_changed(self, text: str):
        if self._syncing_scale:
            return
        mw = self.main_window
        if mw is not None:
            if hasattr(mw, "_on_annotation_scale_changed"):
                try:
                    mw._on_annotation_scale_changed(text)
                except Exception:
                    pass
            if hasattr(mw, "_on_scale_changed"):
                try:
                    mw._on_scale_changed(text)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    def _add_bar_separator(self):
        sep = QFrame(self)
        sep.setObjectName("StatusBarBarSeparator")
        sep.setFrameShape(qenum(QFrame, "Shape", "VLine"))
        sep.setFixedWidth(1)
        sep.setFixedHeight(16)
        self.layout.addWidget(sep)
        self._separators.append(sep)

    def _add_separator(self):
        sep = QFrame(self.toggles_container)
        sep.setObjectName("RibbonSeparator")
        sep.setFrameShape(qenum(QFrame, "Shape", "VLine"))
        sep.setFixedWidth(1)
        sep.setFixedHeight(16)
        self.toggles_layout.addWidget(sep)
        self._separators.append(sep)

    def _create_mode_button(
        self,
        text: str,
        tooltip: str,
        flag_name: Optional[str] = None,
        toggle_method: Optional[str] = None,
        default: bool = False,
        object_name: Optional[str] = None,
        width: int = 46,
    ) -> QToolButton:
        btn = QToolButton(self.toggles_container)
        if object_name:
            btn.setObjectName(object_name)
        btn.setText(text)
        btn.setCheckable(True)
        btn.setFixedSize(width, 22)
        btn.setProperty("cadMinWidth", width)
        btn_font = QFont()
        btn_font.setPixelSize(10)
        btn_font.setBold(True)
        btn.setFont(btn_font)
        btn.setToolTip(tooltip)

        mw = self.main_window
        initial_val = default
        if mw is not None and flag_name and hasattr(mw, flag_name):
            initial_val = bool(getattr(mw, flag_name))
        btn.setChecked(initial_val)

        def _on_clicked(checked=False):
            if mw is not None and toggle_method:
                fn = getattr(mw, toggle_method, None)
                if callable(fn):
                    fn()
                    if flag_name == "mode_grid":
                        self._refresh_canvas_grid()
                    return
            if mw is not None and flag_name:
                new_state = btn.isChecked()
                setattr(mw, flag_name, new_state)
                if flag_name == "mode_ortho" and new_state and hasattr(self, "btn_polar"):
                    self.btn_polar.setChecked(False)
                    if hasattr(mw, "mode_polar"):
                        mw.mode_polar = False
                elif flag_name == "mode_polar" and new_state and hasattr(self, "btn_ortho"):
                    self.btn_ortho.setChecked(False)
                    if hasattr(mw, "mode_ortho"):
                        mw.mode_ortho = False
                if flag_name == "mode_grid":
                    self._refresh_canvas_grid()

        btn.clicked.connect(_on_clicked)
        self.toggles_layout.addWidget(btn)
        self._mode_buttons.append(btn)
        return btn

    def _refresh_canvas_grid(self):
        mw = self.main_window
        if mw is None:
            return
        mt = getattr(mw, "cad_map_tool", None)
        if mt is not None and getattr(mt, "crosshair_overlay", None) is not None:
            ov = mt.crosshair_overlay
            if not is_deleted(ov):
                ov.set_grid_visible(bool(getattr(mw, "mode_grid", True)))

    def _add_toggle(
        self,
        name: str,
        help_text: str,
        shortcut: str,
        default: bool,
        callback: Optional[Callable],
        icon_name: Optional[str] = None,
    ) -> QToolButton:
        btn = QToolButton(self.toggles_container)
        btn.setText(name)
        if icon_name:
            btn.setIcon(CadIconFactory.get_icon(icon_name, 14, dark=self._dark))
            btn.setToolButtonStyle(qenum(Qt, "ToolButtonStyle", "ToolButtonTextBesideIcon"))
        btn.setCheckable(True)
        btn.setChecked(default)
        tip = f"<b>{help_text}</b>"
        if shortcut:
            tip += f" ({shortcut})"
        btn.setToolTip(tip)
        if callback:
            btn.clicked.connect(callback)
        self.toggles_layout.addWidget(btn)
        return btn

    def set_annotation_scale(self, scale: str):
        """Set the active scale in the unified scale combo."""
        self._syncing_scale = True
        try:
            idx = self.combo_annotation_scale.findText(scale)
            if idx >= 0:
                self.combo_annotation_scale.setCurrentIndex(idx)
            else:
                self.combo_annotation_scale.setCurrentText(scale)
        finally:
            self._syncing_scale = False

    def get_annotation_scale(self) -> str:
        """Get the active scale string (e.g. '1:100')."""
        return self.combo_annotation_scale.currentText()

    def set_model_space(self, is_model: bool):
        """Update MODEL/PAPER space indicator."""
        if hasattr(self, "btn_model_space"):
            self.btn_model_space.setChecked(bool(is_model))
            self.btn_model_space.setText("MODEL" if is_model else "PAPER")

    def set_mode(self, flag_name: str, enabled: bool):
        """Update toggle button state for a specific mode flag."""
        btn_map = {
            "mode_snap": getattr(self, "btn_snap", None),
            "mode_grid": getattr(self, "btn_grid", None),
            "mode_ortho": getattr(self, "btn_ortho", None),
            "mode_polar": getattr(self, "btn_polar", None),
            "mode_osnap": getattr(self, "btn_osnap", None),
            "mode_otrack": getattr(self, "btn_otrack", None),
            "mode_dyn": getattr(self, "btn_dyn", None),
            "mode_lwt": getattr(self, "btn_lwt", None),
            "mode_isodraft": getattr(self, "btn_isodraft", None),
        }
        btn = btn_map.get(flag_name)
        if btn is not None:
            btn.setChecked(bool(enabled))
        if flag_name == "mode_grid":
            self._refresh_canvas_grid()

    def sync_modes_from_window(self):
        """Synchronize toggle button checked states with main window flags."""
        mw = self.main_window
        if mw is None:
            return
        mapping = {
            "btn_snap": ("mode_snap", False),
            "btn_grid": ("mode_grid", True),
            "btn_ortho": ("mode_ortho", False),
            "btn_polar": ("mode_polar", False),
            "btn_osnap": ("mode_osnap", True),
            "btn_otrack": ("mode_otrack", False),
            "btn_dyn": ("mode_dyn", True),
            "btn_lwt": ("mode_lwt", True),
            "btn_isodraft": ("mode_isodraft", False),
        }
        for btn_attr, (flag_attr, default) in mapping.items():
            btn = getattr(self, btn_attr, None)
            if btn is not None:
                val = getattr(mw, flag_attr, default)
                btn.blockSignals(True)
                btn.setChecked(bool(val))
                btn.blockSignals(False)
        self._refresh_canvas_grid()

    def sync_scale(self, scale: float):
        """Reflect canvas scale in the single unified scale combo without re-emitting a zoom."""
        self._syncing_scale = True
        try:
            s = float(scale)
            if s > 0.0 and math.isfinite(s):
                if s >= 1000000:
                    label = f"1:{int(round(s / 1000.0))}k"
                elif s >= 1.0:
                    label = f"1:{int(round(s))}"
                else:
                    label = f"{int(round(1.0 / max(s, 1e-6)))}:1"
                self.combo_annotation_scale.setCurrentText(label)
        except Exception:
            pass
        finally:
            self._syncing_scale = False

    # ------------------------------------------------------------------
    # OSNAP <-> QGIS snapping configuration (all 10 AutoCAD modes)
    # ------------------------------------------------------------------
    _OSNAP_MODES = [
        ("Extrémité (Endpoint)", "LineEndpointFlag"),
        ("Sommet (Vertex)", "VertexFlag"),
        ("Milieu (Midpoint)", "MiddleOfSegmentFlag"),
        ("Centre / Centroïde (Center)", "CentroidFlag"),
        ("Intersection", "__intersection__"),
        ("Perpendiculaire (Perpendicular)", "__perpendicular__"),
        ("Tangente (Tangent)", "__tangent__"),
        ("Quadrant", "__quadrant__"),
        ("Proche (Nearest / Segment)", "SegmentFlag"),
        ("Nœud / Surface (Node / Area)", "AreaFlag"),
    ]

    def _setup_osnap_menu(self):
        menu = QMenu(self)
        self.osnap_actions = {}
        for label, flag_name in self._OSNAP_MODES:
            act = menu.addAction(tr(label))
            act.setCheckable(True)
            act.setData(flag_name)
            if flag_name in ("LineEndpointFlag", "VertexFlag", "MiddleOfSegmentFlag", "CentroidFlag", "__intersection__"):
                act.setChecked(True)
            act.triggered.connect(lambda chk, m=label, a=act: self._on_osnap_mode_toggled(m, a))
            self.osnap_actions[label] = act

        menu.addSeparator()
        act_settings = menu.addAction(tr("Options d'accrochage QGIS…"))
        act_settings.triggered.connect(self._open_snapping_settings)
        menu.aboutToShow.connect(self.sync_osnap_from_project)
        self.btn_osnap.setMenu(menu)
        self.btn_osnap.setContextMenuPolicy(qenum(Qt, "ContextMenuPolicy", "CustomContextMenu"))
        self.btn_osnap.customContextMenuRequested.connect(
            lambda pos: _popup_menu(menu, self.btn_osnap.mapToGlobal(pos))
        )
        self.sync_osnap_from_project()

    def _project(self):
        return getattr(self.main_window, "project", None)

    def sync_osnap_from_project(self):
        """Reflect the project snapping config in the OSNAP menu & button."""
        project = self._project()
        if project is None:
            return
        try:
            from qgis.core import Qgis
            cfg = project.snappingConfig()
            flags = cfg.typeFlag() if hasattr(cfg, "typeFlag") else None
            for act in self.osnap_actions.values():
                name = act.data()
                if name == "__intersection__":
                    act.setChecked(bool(cfg.intersectionSnapping()))
                elif name.startswith("__"):
                    # CAD-engine geometric OSNAP mode (kept enabled)
                    act.setEnabled(True)
                elif flags is not None and hasattr(Qgis, "SnappingTypeFlag") and hasattr(Qgis.SnappingTypeFlag, name):
                    act.setChecked(bool(flags & getattr(Qgis.SnappingTypeFlag, name)))
                else:
                    act.setEnabled(False)
        except Exception:
            pass

    def _on_osnap_mode_toggled(self, mode: str, action):
        is_chk = action.isChecked()
        project = self._project()
        if project is not None:
            try:
                from qgis.core import Qgis
                cfg = project.snappingConfig()
                name = action.data()
                if name == "__intersection__":
                    cfg.setIntersectionSnapping(is_chk)
                elif not name.startswith("__") and hasattr(cfg, "setTypeFlag") and hasattr(Qgis, "SnappingTypeFlag"):
                    flag = getattr(Qgis.SnappingTypeFlag, name)
                    flags = cfg.typeFlag()
                    flags = (flags | flag) if is_chk else (flags & ~flag)
                    cfg.setTypeFlag(flags)
                if is_chk:
                    cfg.setEnabled(True)
                project.setSnappingConfig(cfg)
            except Exception:
                pass
        if hasattr(self.main_window, "floating_cli"):
            self.main_window.floating_cli.append_log(
                tr("Accrochage '{0}' : {1}").format(tr(mode), tr("activé") if is_chk else tr("désactivé"))
            )

    def _open_snapping_settings(self):
        """Show QGIS' own snapping widget bound to the studio canvas."""
        project = self._project()
        canvas = getattr(self.main_window, "canvas", None)
        try:
            from qgis.gui import QgsSnappingWidget
            from ..compat import QDialog
            dlg = QDialog(self.window())
            dlg.setWindowTitle(tr("Options d'accrochage"))
            lay = QVBoxLayout(dlg)
            lay.setContentsMargins(6, 6, 6, 6)
            w = QgsSnappingWidget(project, canvas, dlg)
            lay.addWidget(w)
            dlg.resize(760, 60)
            self._snap_dlg = dlg
            dlg.show()
        except Exception as e:
            if hasattr(self.main_window, "floating_cli"):
                self.main_window.floating_cli.append_log(tr("Options d'accrochage indisponibles : {0}").format(e))

    def _choose_crs(self):
        project = self._project()
        if project is None:
            return
        try:
            from qgis.gui import QgsProjectionSelectionDialog
            from ..compat import exec_dialog
            dlg = QgsProjectionSelectionDialog(self.window())
            dlg.setCrs(project.crs())
            if exec_dialog(dlg):
                project.setCrs(dlg.crs())
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Public API used by the studio, the map tool and the commands
    # ------------------------------------------------------------------
    def set_units(self, abbreviation: str, decimals: int = 3):
        self._units = abbreviation or ""
        self._decimals = max(0, int(decimals))
        self._crs_geographic = None  # re-detect on next update

    def _is_geographic(self) -> bool:
        if self._crs_geographic is None:
            geo = False
            try:
                canvas = getattr(self.main_window, "canvas", None)
                crs = canvas.mapSettings().destinationCrs() if canvas is not None else None
                if crs is None or not crs.isValid():
                    project = self._project()
                    crs = project.crs() if project is not None else None
                geo = bool(crs is not None and crs.isValid() and crs.isGeographic())
            except Exception:
                geo = False
            self._crs_geographic = geo
        return self._crs_geographic

    @staticmethod
    def _dms(value: float, pos_hemi: str, neg_hemi: str) -> str:
        hemi = pos_hemi if value >= 0 else neg_hemi
        v = abs(float(value))
        d = int(v)
        m_f = (v - d) * 60.0
        m = int(m_f)
        s = (m_f - m) * 60.0
        if s >= 59.995:
            s = 0.0
            m += 1
        if m >= 60:
            m = 0
            d += 1
        return f"{d}°{m:02d}'{s:05.2f}\"{hemi}"

    def _loc_num(self, val: float, decimals: int) -> str:
        try:
            return QtCore.QLocale().toString(float(val), "f", decimals)
        except Exception:
            return f"{val:.{decimals}f}"

    def format_coordinates(self, x: float, y: float) -> str:
        """Cursor read-out in the project CRS: degrees (DD or DMS) or projected units."""
        geo = self._is_geographic()
        if geo:
            if self._coord_format == "dms":
                return f"{self._dms(y, 'N', 'S')} {self._dms(x, 'E', 'O')}"
            dec = max(6, self._decimals)
            sep = " ; " if QtCore.QLocale().decimalPoint() in (",", ord(",")) else ", "
            return f"{self._loc_num(x, dec)}°{sep}{self._loc_num(y, dec)}°"
        unit = f" {self._units}" if self._units else ""
        if self._coord_format == "relative" and self._ref_point is not None:
            dx = float(x) - self._ref_point[0]
            dy = float(y) - self._ref_point[1]
            dist = math.hypot(dx, dy)
            ang = math.degrees(math.atan2(dy, dx)) % 360.0
            return f"@{self._loc_num(dist, self._decimals)}{unit} < {self._loc_num(ang, 1)}°"
        sep = " ; " if QtCore.QLocale().decimalPoint() in (",", ord(",")) else ", "
        return f"{self._loc_num(x, self._decimals)}{sep}{self._loc_num(y, self._decimals)}{unit}"

    def _fit_coords_width(self, text: str):
        fm = self.lbl_coords.fontMetrics()
        need = (fm.horizontalAdvance(text) if hasattr(fm, "horizontalAdvance") else fm.width(text)) + 16
        if need > self.lbl_coords.width():
            self.lbl_coords.setFixedWidth(min(320, need + 12))

    def _set_coords_text(self, x: float, y: float):
        self._last_xy = (float(x), float(y))
        text = self.format_coordinates(x, y)
        if text != self.lbl_coords.text():
            self._fit_coords_width(text)
            self.lbl_coords.setText(text)

    def set_coordinate_reference(self, x=None, y=None):
        """Reference point (last picked point) for the relative coordinate format."""
        self._ref_point = (float(x), float(y)) if x is not None and y is not None else None

    def _on_coords_clicked(self, event=None):
        """Click: toggle DD <-> DMS (geographic CRS) or absolute <-> relative polar (projected)."""
        if self._is_geographic():
            self._coord_format = "dms" if self._coord_format != "dms" else "decimal"
        else:
            self._coord_format = "relative" if self._coord_format != "relative" else "decimal"
        names = {"decimal": tr("absolu"), "dms": tr("degrés-minutes-secondes"), "relative": tr("relatif polaire")}
        self.lbl_coords.setToolTip(
            tr("Coordonnées du curseur dans le SCR du projet ({0}) — cliquez pour changer le format").format(
                names.get(self._coord_format, ""))
        )
        if self._last_xy is not None:
            self._set_coords_text(*self._last_xy)

    def update_coords(self, x: float, y: float, z: float = 0.0):
        """Raw canvas coordinates (QgsMapCanvas.xyCoordinates); the CAD map tool's snapped value wins."""
        mw = self.main_window
        try:
            mt = getattr(mw, "cad_map_tool", None)
            canvas = getattr(mw, "canvas", None)
            if mt is not None and canvas is not None and canvas.mapTool() is mt:
                return
        except Exception:
            pass
        self._set_coords_text(x, y)

    def set_coordinates(self, x: float, y: float, z: float = 0.0):
        """Real-time (snapped) cursor coordinates from the CAD map tool."""
        self._set_coords_text(x, y)

    def update_status_tip(self, text: str):
        """Show a transient measurement / status text."""
        if text:
            self.lbl_cmd_prompt.setText(text)

    def set_command_prompt(self, text: str):
        """Mirror the prompt here only while the floating command line is hidden."""
        cli = getattr(self.main_window, "floating_cli", None)
        shown = text if (cli is None or not cli.isVisible()) else ""
        self.lbl_cmd_prompt.setText(shown or "")
        self.lbl_cmd_prompt.setToolTip(text or "")

    def update_crs(self, authid: str, description: str = ""):
        self._crs_geographic = None
        if self._coord_format == "dms" or self._coord_format == "relative":
            self._coord_format = "decimal"
        self.btn_crs.setText(authid or tr("Aucun SCR"))
        tip = tr("SCR du projet — cliquez pour le modifier")
        if description:
            tip = f"<b>{authid}</b> — {description}<br>{tip}"
        self.btn_crs.setToolTip(tip)

    def set_crs(self, authid: str):
        self.update_crs(authid)

    def set_target_layer(self, layer):
        """Show the drawing target (active layer), its geometry type and edit state."""
        self._last_layer_ref = layer
        warn = True
        t = self._tokens or theme_tokens(self._dark)
        name_col = tok(t, "text").name()
        dim_col = tok(t, "dim").name()
        if layer is None or is_deleted(layer):
            self._last_layer_ref = None
            text = f'<span style="color:{dim_col};">{tr("Aucune couche cible")}</span>'
            tip = tr("Sélectionnez une couche vectorielle dans le panneau Calques : elle reçoit les entités dessinées.")
        else:
            try:
                from qgis.core import QgsWkbTypes
                gtype = QgsWkbTypes.geometryDisplayString(layer.geometryType())
            except Exception:
                gtype = ""
            editable = bool(getattr(layer, "isEditable", lambda: False)())
            state = tr("édition") if editable else tr("lecture")
            layer_name = layer.name()
            disp_name = layer_name if len(layer_name) <= 26 else (layer_name[:23] + "…")
            ok_col = tok(t, "ok").name()
            dot_color = ok_col  # a valid drawing target is set; edit state is in the state text colour
            state_color = ok_col if editable else dim_col
            if gtype:
                text = (
                    f'<span style="color:{dot_color}; font-weight:bold;">● </span>'
                    f'<span style="color:{name_col}; font-weight:600;">{disp_name}</span>'
                    f'<span style="color:{dim_col};"> · {gtype} · </span>'
                    f'<span style="color:{state_color};">{state}</span>'
                )
            else:
                text = (
                    f'<span style="color:{dot_color}; font-weight:bold;">● </span>'
                    f'<span style="color:{name_col}; font-weight:600;">{disp_name}</span>'
                    f'<span style="color:{dim_col};"> · </span>'
                    f'<span style="color:{state_color};">{state}</span>'
                )
            tip = tr("<b>Couche cible</b> : {0}<br>Géométrie : {1}<br>{2}").format(
                layer_name,
                gtype or "—",
                tr("Mode édition actif") if editable else tr("La couche passera en édition au premier dessin"),
            )
            warn = False
        self.lbl_target.setText(text)
        self.lbl_target.setToolTip(tip)
        self.lbl_target.setProperty("warn", "true" if warn else "false")
        st = self.lbl_target.style()
        if st is not None:
            st.unpolish(self.lbl_target)
            st.polish(self.lbl_target)
