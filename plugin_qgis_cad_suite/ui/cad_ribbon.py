# -*- coding: utf-8 -*-
"""
Authentic AutoCAD 2025 Ribbon bar for the QGIS CAD Suite studio.

Features
--------
- Top bar: application menu button, Quick Access Toolbar (New/Open/Save/
  Plot/Undo/Redo), workspace selector, drawing title and command search box.
- Tab strip (DÉBUT, INSERTION, ANNOTER, VUE, SORTIE, OUTILS CAO) with a
  collapse / compact toggle (double-click any tab, or the right chevron).
- Responsive panels driven by the available width (MASTER_DESIGN_SYSTEM §2.2),
  AutoCAD style, never a horizontal scroll bar at 1280 / 1920 / 2560 px:
  every panel has four size levels and the lowest-priority panels shrink first,
  one level at a time::

      0  LARGE      large buttons (icon over text) + small buttons with text
      1  MEDIUM     large buttons become small "icon + text" rows (3 per column)
      2  SMALL      every button icon-only (tooltip keeps title/command/help)
      3  COLLAPSED  the whole panel is a single drop-down tile; clicking it
                    shows the real panel (all its tools) in a popup

  `CadRibbonPanel.set_compact(bool)` / `set_level(int)` drive a panel by hand.
  `minimumSizeHint().width()` stays well below 800px.
- Vertical geometry (§2.1): expanded height >= 190px, collapsed 60px,
  PanelTitle strip 16px.
- Split-buttons (`MenuButtonPopup`) on multi-option commands and clickable
  panel title chevrons (`PanelTitle`) exposing the extended commands.
- Colours, radii and fonts come from `cad_theme` (studio stylesheet + tokens);
  this module hard-codes no theme colour.
"""

import weakref
from typing import Callable, Dict, List, Optional, Tuple

from qgis.core import QgsProject, QgsVectorLayer

from ..compat import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QBoxLayout,
    QStackedWidget,
    QToolButton,
    QPushButton,
    QComboBox,
    QLabel,
    QFrame,
    QMenu,
    QIcon,
    QColor,
    QSize,
    QPoint,
    Qt,
    QSizePolicy,
    QScrollArea,
    QPixmap,
    QPainter,
    QPen,
    QApplication,
    QEvent,
    QObject,
    QTimer,
    qenum,
    tr,
)
from .cad_icons import CadIconFactory
from .cad_toolbar import command_tooltip

_SETTINGS_COLLAPSED = "qgis_cad_suite/ribbon_collapsed"

# Vertical geometry gates (MASTER_DESIGN_SYSTEM §2.1, test_ribbon_zero_clipping)
RIBBON_COLLAPSED_H = 60      # top application bar + tab strip
RIBBON_MIN_EXPANDED_H = 190
RIBBON_MIN_PAGES_H = 134
PANEL_TITLE_H = 16

# Panel size levels (progressive AutoCAD-like collapse)
LEVEL_LARGE = 0
LEVEL_MEDIUM = 1
LEVEL_SMALL = 2
LEVEL_COLLAPSED = 3

# Ordering weight of one size level against the panel compact_priority when
# deciding which panel shrinks next (lower cost shrinks first).
_LEVEL_COST = 15


def _policy(name: str):
    return qenum(QSizePolicy, "Policy", name)


def _align(name: str):
    return qenum(Qt, "AlignmentFlag", name)


def _tb_style(name: str):
    return qenum(Qt, "ToolButtonStyle", name)


def _spacing_token(key: str, default: int) -> int:
    try:
        from .cad_theme import CAD_SPACING
        return int(CAD_SPACING.get(key, default))
    except Exception:
        return default


def _theme_font(role: str):
    """Font for a typography role from cad_theme.ui_font (None if unavailable)."""
    try:
        from .cad_theme import ui_font
        return ui_font(role)
    except Exception:
        return None


def _theme_tokens(dark: bool) -> dict:
    try:
        from .cad_theme import tokens
        return tokens(cad_dark=dark)
    except Exception:
        # Fallback: derive from the application palette (no hard-coded colours)
        pal = QApplication.palette()
        role = getattr(type(pal), "ColorRole", type(pal))
        text = pal.color(getattr(role, "WindowText")).name()
        return {
            "text": text,
            "dim": pal.color(getattr(role, "PlaceholderText", getattr(role, "Mid"))).name(),
            "border": pal.color(getattr(role, "Mid")).name(),
            "panel": pal.color(getattr(role, "Base")).name(),
            "accent": pal.color(getattr(role, "Highlight")).name(),
        }


def _adv(fm, text: str) -> int:
    return fm.horizontalAdvance(text) if hasattr(fm, "horizontalAdvance") else fm.width(text)


class CadRibbonPageScrollArea(QScrollArea):
    """Container for one ribbon page.

    Panels are sized by the responsive engine so the page always fits; the
    horizontal bar only remains as a last-resort safety net for windows far
    narrower than 1280px (logical) once every panel is collapsed.
    """

    def __init__(self, page_widget: QWidget, parent=None):
        super().__init__(parent)
        self.setObjectName("CadThinScroll")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(qenum(Qt, "ScrollBarPolicy", "ScrollBarAsNeeded"))
        self.setVerticalScrollBarPolicy(qenum(Qt, "ScrollBarPolicy", "ScrollBarAlwaysOff"))
        self.setFrameShape(qenum(QFrame, "Shape", "NoFrame"))
        self.setWidget(page_widget)

    def sizeHint(self):
        hint = super().sizeHint()
        w = self.widget()
        if w is not None:
            hint.setHeight(w.sizeHint().height() + 6)
        return hint

    def minimumSizeHint(self):
        hint = self.sizeHint()
        hint.setWidth(40)
        return hint

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.angleDelta().x()
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta)


class _ElidingTitleLabel(QLabel):
    """Drawing title in the top bar: full text when it fits, middle-elided
    otherwise (§2.1). ``text()`` always returns the full title."""

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self):
        return QSize(0, super().sizeHint().height())

    def setText(self, text):
        super().setText(text)
        self.setToolTip(text)
        self.update()

    def is_elided(self) -> bool:
        return _adv(self.fontMetrics(), self.text()) > self.contentsRect().width()

    def paintEvent(self, event):
        if not self.is_elided():
            super().paintEvent(event)
            return
        p = QPainter(self)
        try:
            rect = self.contentsRect()
            elided = self.fontMetrics().elidedText(self.text(), qenum(Qt, "TextElideMode", "ElideMiddle"), rect.width())
            p.setPen(self.palette().color(self.foregroundRole()))
            al = self.alignment()
            p.drawText(rect, al.value if hasattr(al, "value") else int(al), elided)
        finally:
            p.end()


class _ComboElider(QObject):
    """Paints a combo's current text elided with "…" when it is too narrow
    (e.g. long layer names) instead of letting the style clip it mid-glyph."""

    def eventFilter(self, obj, event):
        try:
            if event.type() != qenum(QEvent, "Type", "Paint") or not isinstance(obj, QComboBox) or obj.isEditable():
                return False
            from ..compat import QtWidgets
            opt = QtWidgets.QStyleOptionComboBox()
            obj.initStyleOption(opt)
            style = obj.style()
            rect = style.subControlRect(
                qenum(QtWidgets.QStyle, "ComplexControl", "CC_ComboBox"),
                opt,
                qenum(QtWidgets.QStyle, "SubControl", "SC_ComboBoxEditField"),
                obj,
            )
            avail = rect.width() - 4
            if not opt.currentIcon.isNull():
                avail -= opt.iconSize.width() + 4
            fm = obj.fontMetrics()
            if _adv(fm, opt.currentText) <= avail:
                obj._ribbon_elided = False
                return False
            obj._ribbon_elided = True
            opt.currentText = fm.elidedText(opt.currentText, qenum(Qt, "TextElideMode", "ElideRight"), max(0, avail))
            painter = QtWidgets.QStylePainter(obj)
            painter.drawComplexControl(qenum(QtWidgets.QStyle, "ComplexControl", "CC_ComboBox"), opt)
            painter.drawControl(qenum(QtWidgets.QStyle, "ControlElement", "CE_ComboBoxLabel"), opt)
            painter.end()
            return True
        except Exception:
            return False


class _ClickablePanelTitle(QLabel):
    """16px bottom panel title strip with AutoCAD flyout chevron."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self._click_callback: Optional[Callable] = None

    def set_click_callback(self, callback: Optional[Callable]):
        self._click_callback = callback
        try:
            cursor = qenum(Qt, "CursorShape", "PointingHandCursor" if callback else "ArrowCursor")
            self.setCursor(cursor)
        except Exception:
            pass

    def mouseReleaseEvent(self, event):
        try:
            left_btn = qenum(Qt, "MouseButton", "LeftButton")
            if event.button() == left_btn and self._click_callback is not None:
                self._click_callback()
                event.accept()
                return
        except Exception:
            pass
        super().mouseReleaseEvent(event)


class _PanelPopup(QFrame):
    """Drop-down showing the real (fully expanded) content of a collapsed panel."""

    def __init__(self, panel: "CadRibbonPanel"):
        super().__init__(panel, qenum(Qt, "WindowType", "Popup"))
        # Same objectName as panels: styled by the studio stylesheet tokens
        self.setObjectName("CadRibbonPanel")
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_StyledBackground"), True)
        self._panel = panel
        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)

    def hideEvent(self, event):
        super().hideEvent(event)
        self._panel._restore_from_popup()


class CadRibbonPanel(QFrame):
    """
    A titled AutoCAD ribbon panel (e.g. 'Dessin').

    The panel content is built by the ribbon into ``content_layout``; once
    built, ``finalize(metrics)`` records its structure so the panel can be
    re-laid out at any size level (see module docstring):
    ``set_level(LEVEL_*)``, ``set_compact(bool)``, ``width_for_level(level)``.
    The 16px ``PanelTitle`` strip stays visible at every level.
    """

    def __init__(
        self,
        title: str,
        parent=None,
        category_icon: str = "line",
        compact_priority: int = 50,
    ):
        super().__init__(parent)
        self.setObjectName("CadRibbonPanel")
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_StyledBackground"), True)
        self.title = title
        self.category_icon = category_icon
        self.compact_priority = compact_priority
        self._compact = False
        self._level = LEVEL_LARGE
        self._built_level: Optional[int] = None
        self._spec: Optional[list] = None
        self._metrics: Dict[str, int] = {}
        self._width_cache: Dict[int, int] = {}
        self._compact_menu: Optional[QMenu] = None
        self._flyout_menu: Optional[QMenu] = None
        self._popup: Optional[_PanelPopup] = None
        self._in_popup = False
        self._expanded_hint_w: Optional[int] = None
        self.setSizePolicy(_policy("Fixed"), _policy("Preferred"))

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        # Expanded content container
        self.content_widget = QWidget(self)
        self.content_widget.setObjectName("CadRibbonPanelBody")
        self.content_layout = QHBoxLayout(self.content_widget)
        pad = _spacing_token("sm", 4)
        self.content_layout.setContentsMargins(pad, pad, pad, _spacing_token("xs", 2))
        self.content_layout.setSpacing(_spacing_token("xs", 2))
        self.main_layout.addWidget(self.content_widget, 1)

        # Collapsed drop-down tile (hidden unless LEVEL_COLLAPSED)
        self.compact_container = QWidget(self)
        self.compact_container.setObjectName("CadRibbonPanelBody")
        c_lay = QVBoxLayout(self.compact_container)
        c_lay.setContentsMargins(pad, pad, pad, _spacing_token("xs", 2))
        c_lay.setSpacing(0)
        self.compact_btn = QToolButton(self.compact_container)
        self.compact_btn.setObjectName("RibbonCompactTile")
        self.compact_btn.setToolButtonStyle(_tb_style("ToolButtonTextUnderIcon"))
        self.compact_btn.setText(self._tile_text(title))
        self.compact_btn.setAutoRaise(True)
        self.compact_btn.setIconSize(QSize(28, 28))
        self.compact_btn.setSizePolicy(_policy("Preferred"), _policy("Expanding"))
        self.compact_btn.setToolTip(
            tr("<b>{0}</b><br>Panneau réduit faute de place — cliquez pour afficher tous ses outils").format(title)
        )
        self.compact_btn.clicked.connect(self._open_compact_menu)
        c_lay.addWidget(self.compact_btn, 1, _align("AlignHCenter"))
        self.compact_container.hide()
        self.main_layout.addWidget(self.compact_container, 1)

        # Bottom 16px PanelTitle strip (ALWAYS visible at every level)
        lbl_title = _ClickablePanelTitle(f"{title} ▾", self)
        lbl_title.setObjectName("PanelTitle")
        lbl_title.setAlignment(_align("AlignCenter"))
        f = _theme_font("panel_title")
        if f is None:
            f = lbl_title.font()
            if f.pointSizeF() > 0:
                f.setPointSizeF(max(7.0, min(8.0, f.pointSizeF() - 1.0)))
        lbl_title.setFont(f)
        lbl_title.setFixedHeight(PANEL_TITLE_H)
        lbl_title.set_click_callback(self._open_flyout_menu)
        self.lbl_title = lbl_title
        self.main_layout.addWidget(lbl_title, 0)

        # Legacy attribute (kept for compatibility): rough title-based minimum
        self._compact_min_w = max(64, _adv(lbl_title.fontMetrics(), lbl_title.text()) + 14)

    @staticmethod
    def _tile_text(title: str) -> str:
        """Collapsed-tile label: title on up to two balanced lines + chevron."""
        words = title.split()
        if len(words) < 2:
            return f"{title}\n▾"
        best = min(
            range(1, len(words)),
            key=lambda i: abs(len(" ".join(words[:i])) - len(" ".join(words[i:]))),
        )
        return f"{' '.join(words[:best])}\n{' '.join(words[best:])} ▾"

    # ----------------------------------------------------------------- menus
    def set_compact_menu(self, menu: QMenu):
        self._compact_menu = menu

    def set_flyout_menu(self, menu: QMenu):
        self._flyout_menu = menu

    def _open_compact_menu(self):
        """Collapsed tile click: show the real panel in a drop-down popup."""
        if self._spec is not None and self._open_popup():
            return
        menu = self._compact_menu or self._flyout_menu
        if menu is not None and not menu.isEmpty():
            menu.popup(self.mapToGlobal(QPoint(0, self.height())))

    def _open_flyout_menu(self):
        menu = self._flyout_menu or self._compact_menu
        if menu is not None and not menu.isEmpty():
            pos = self.lbl_title.mapToGlobal(QPoint(0, self.lbl_title.height()))
            menu.popup(pos)

    def _open_popup(self) -> bool:
        if self._in_popup:
            return True
        try:
            if self._popup is None:
                self._popup = _PanelPopup(self)
            self._build(LEVEL_LARGE)
            self.main_layout.removeWidget(self.content_widget)
            self._popup.layout().addWidget(self.content_widget)
            self.content_widget.show()
            self._in_popup = True
            self._popup.adjustSize()
            pos = self.mapToGlobal(QPoint(0, self.height()))
            screen = QApplication.screenAt(pos) if hasattr(QApplication, "screenAt") else None
            if screen is not None:
                geo = screen.availableGeometry()
                pos.setX(max(geo.left(), min(pos.x(), geo.right() - self._popup.width())))
            self._popup.move(pos)
            self._popup.show()
            return True
        except Exception:
            self._restore_from_popup()
            return False

    def close_popup(self):
        if self._popup is not None and self._popup.isVisible():
            self._popup.hide()

    def _restore_from_popup(self):
        if not self._in_popup:
            return
        self._in_popup = False
        try:
            if self._popup is not None:
                self._popup.layout().removeWidget(self.content_widget)
            self.content_widget.setParent(self)
            self.main_layout.insertWidget(0, self.content_widget, 1)
        except RuntimeError:
            return
        self._apply_level(self._level, force=True)

    def _on_content_clicked(self, *args):
        if self._in_popup:
            # Defer so the command callback runs first
            QTimer.singleShot(0, self.close_popup)

    # ---------------------------------------------------------- structure
    def finalize(self, metrics: Dict[str, int]):
        """Record the built content structure (must be called once after building)."""
        self._metrics = dict(metrics)
        self._spec = [self._capture(self.content_layout.itemAt(i)) for i in range(self.content_layout.count())]
        for btn in self.content_widget.findChildren(QToolButton):
            btn.clicked.connect(self._on_content_clicked)
        self._width_cache.clear()
        self._built_level = None
        self._apply_level(self._level, force=True)

    def _capture(self, item):
        w = item.widget()
        if w is not None:
            return ("w", w)
        lay = item.layout()
        if lay is not None:
            kind = "h" if isinstance(lay, QHBoxLayout) else "v"
            return (kind, [self._capture(lay.itemAt(i)) for i in range(lay.count())])
        return ("stretch",)

    @staticmethod
    def _clear(layout):
        while layout.count():
            item = layout.takeAt(0)
            sub = item.layout() if item is not None else None
            if sub is not None:
                CadRibbonPanel._clear(sub)
                sub.setParent(None)

    def _style_button(self, btn, level: int):
        m = self._metrics
        role = getattr(btn, "_ribbon_role", "small")
        text = getattr(btn, "_ribbon_text", btn.text())
        if role == "large" and level == LEVEL_LARGE:
            btn.setText(text)
            btn.setToolButtonStyle(_tb_style("ToolButtonTextUnderIcon"))
            btn.setIconSize(QSize(m["large_icon"], m["large_icon"]))
            btn.setFixedHeight(m["large_h"])
            btn.setMinimumWidth(getattr(btn, "_ribbon_min_w", m["large_w"]))
            btn.setSizePolicy(_policy("Minimum"), _policy("Fixed"))
            return
        btn.setText(text.replace("\n", " "))
        btn.setIconSize(QSize(m["small_icon"], m["small_icon"]))
        btn.setFixedHeight(m["small_h"])
        btn.setMinimumWidth(0)
        btn.setSizePolicy(_policy("Minimum"), _policy("Fixed"))
        if level >= LEVEL_SMALL:
            btn.setToolButtonStyle(_tb_style("ToolButtonIconOnly"))
        else:
            btn.setToolButtonStyle(_tb_style("ToolButtonTextBesideIcon"))

    def _add_entry(self, layout, entry, level: int):
        kind = entry[0]
        if kind == "w":
            w = entry[1]
            if isinstance(w, QToolButton):
                self._style_button(w, level)
                if isinstance(layout, QVBoxLayout):
                    layout.addWidget(w, 0, _align("AlignLeft"))
                    return
            layout.addWidget(w)
        elif kind == "stretch":
            layout.addStretch(1)
        else:
            sub = self._new_box(kind)
            for child in entry[1]:
                self._add_entry(sub, child, level)
            if kind == "v" and not any(c[0] == "stretch" for c in entry[1]):
                sub.addStretch(1)
            layout.addLayout(sub)

    def _new_box(self, kind: str) -> QBoxLayout:
        m = self._metrics
        if kind == "h":
            box = QHBoxLayout()
            box.setSpacing(m.get("h_gap", 2))
        else:
            box = QVBoxLayout()
            box.setSpacing(m.get("row_gap", 2))
        box.setContentsMargins(0, 0, 0, 0)
        return box

    def _build(self, level: int):
        """(Re)lay out the content widgets for ``level`` (0..2)."""
        if self._spec is None or self._built_level == level:
            return
        lay = self.content_layout
        self._clear(lay)
        lay.addStretch(1)
        pending: List[QToolButton] = []

        def flush():
            for i in range(0, len(pending), 3):
                col = self._new_box("v")
                for b in pending[i:i + 3]:
                    col.addWidget(b, 0, _align("AlignLeft"))
                col.addStretch(1)
                lay.addLayout(col)
            pending.clear()

        for entry in self._spec:
            w = entry[1] if entry[0] == "w" else None
            if level >= LEVEL_MEDIUM and isinstance(w, QToolButton) and getattr(w, "_ribbon_role", "") == "large":
                self._style_button(w, level)
                pending.append(w)
                continue
            flush()
            self._add_entry(lay, entry, level)
        flush()
        lay.addStretch(1)
        self._built_level = level

    def _apply_level(self, level: int, force: bool = False):
        if self._in_popup:
            return
        if level == LEVEL_COLLAPSED:
            self.content_widget.hide()
            self.compact_container.show()
        else:
            self._build(level)
            self.compact_container.hide()
            self.content_widget.show()
        # Propagate the new size hints synchronously (hidden pages included):
        # stale layout-item caches would otherwise squeeze buttons.
        self.content_layout.invalidate()
        self.content_widget.updateGeometry()
        self.compact_container.updateGeometry()
        self.main_layout.invalidate()
        self.updateGeometry()

    # ------------------------------------------------------------ levels
    def level(self) -> int:
        return self._level

    def set_level(self, level: int):
        level = max(LEVEL_LARGE, min(LEVEL_COLLAPSED, int(level)))
        if level == self._level and self._built_level is not None:
            return
        self._level = level
        self._compact = level == LEVEL_COLLAPSED
        if self._compact is False:
            self.close_popup()
        self._apply_level(level)

    def width_for_level(self, level: int) -> int:
        """Exact panel width (sizeHint) at ``level`` — measured, then cached."""
        if level in self._width_cache:
            return self._width_cache[level]
        if self._in_popup:
            return self.width()
        self.ensurePolished()
        current = self._level
        self._apply_level(level)
        w = max(self.sizeHint().width(), self.minimumSizeHint().width(), self.minimumWidth())
        self._width_cache[level] = w
        if current != level:
            self._apply_level(current)
        return w

    def expanded_width(self) -> int:
        return self.width_for_level(LEVEL_LARGE)

    def compact_width(self) -> int:
        return self.width_for_level(LEVEL_COLLAPSED)

    def invalidate_width_cache(self):
        self._expanded_hint_w = None
        self._width_cache.clear()

    def is_compact(self) -> bool:
        return self._compact

    def set_compact(self, compact: bool):
        self.set_level(LEVEL_COLLAPSED if compact else LEVEL_LARGE)


class CadRibbonWidget(QWidget):
    """Authentic AutoCAD 2025 Ribbon widget for the CAD Studio window."""

    def __init__(self, main_window, parent=None):
        super().__init__(parent)
        self.main_window = main_window
        # Weak reference: the ribbon must not keep the plugin alive after unload
        self._plugin_ref = weakref.ref(main_window.plugin) if getattr(main_window, "plugin", None) is not None else None
        self.setObjectName("CadRibbonWidget")
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_StyledBackground"), True)
        self._icon_buttons: List[Tuple[object, str, int]] = []
        self._icon_actions: List[Tuple[object, str, int]] = []
        self._page_panels: List[List[CadRibbonPanel]] = []
        self._collapsed = False

        self._compute_metrics()
        self._responsive_busy = False
        self._responsive_timer = QTimer(self)
        self._responsive_timer.setSingleShot(True)
        self._responsive_timer.setInterval(0)
        self._responsive_timer.timeout.connect(self._update_responsive_panels)

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)
        self.setMinimumWidth(150)
        self.setSizePolicy(_policy("Ignored"), _policy("Fixed"))

        self._setup_top_application_bar()
        self._setup_ribbon_tab_bar()
        self._setup_ribbon_pages()
        self._restore_collapsed_state()
        try:
            from .cad_theme import connect_theme_changed
            connect_theme_changed(lambda *a: self._invalidate_panel_widths())
        except Exception:
            pass

    def _compute_metrics(self):
        """Button metrics from the ribbon font so the ribbon scales with DPI
        (§2.1: large 84px / small 24px rows at 100%, >=190px expanded)."""
        f = _theme_font("ribbon_button")
        if f is not None:
            from ..compat import QtGui
            fm = QtGui.QFontMetrics(f)
            line = max(fm.lineSpacing(), self.fontMetrics().lineSpacing() - 2)
        else:
            line = self.fontMetrics().lineSpacing()
        icon_lg = _spacing_token("icon_lg", 32)
        icon_sm = _spacing_token("icon_sm", 16)
        self.large_icon = max(28, min(icon_lg + 4, int(round(line * 1.9))))
        self.small_icon = icon_sm if line < 20 else icon_sm + 4
        self.small_h = max(self.small_icon + 9, line + 10, 24)
        self.large_h = max(84, self.small_h * 3 + 2 * 4, self.large_icon + 2 * line + 18)
        self.large_w = max(self.large_icon + 14, 46)
        self.row_gap = max(1, (self.large_h - 3 * self.small_h) // 2)

    def panel_metrics(self) -> Dict[str, int]:
        return {
            "large_icon": self.large_icon,
            "small_icon": self.small_icon,
            "small_h": self.small_h,
            "large_h": self.large_h,
            "large_w": self.large_w,
            "row_gap": self.row_gap,
            "h_gap": _spacing_token("xs", 2),
        }

    def all_panels(self) -> List[CadRibbonPanel]:
        return [p for panels in self._page_panels for p in panels]

    def _invalidate_panel_widths(self):
        for p in self.all_panels():
            try:
                p.invalidate_width_cache()
            except RuntimeError:
                pass
        self._schedule_responsive()

    def _schedule_responsive(self):
        if hasattr(self, "_responsive_timer"):
            self._responsive_timer.start()

    def changeEvent(self, event):
        super().changeEvent(event)
        try:
            if event.type() in (
                qenum(QEvent, "Type", "StyleChange"),
                qenum(QEvent, "Type", "FontChange"),
            ):
                self._invalidate_panel_widths()
                if self.isVisible():
                    self._refit_top_bar()
                    self._update_height()
        except Exception:
            pass

    @property
    def plugin(self):
        """The owning plugin (weakly held; None once it has been unloaded)."""
        ref = getattr(self, "_plugin_ref", None)
        return ref() if ref is not None else None

    def minimumSizeHint(self):
        return QSize(240, max(64, self.height()))

    # -------------------------------------------------------------
    # 1. Top application bar & quick access toolbar
    # -------------------------------------------------------------
    def _setup_top_application_bar(self):
        top_bar_container = QFrame(self)
        top_bar_container.setObjectName("CadRibbonTopBar")
        self.top_bar_container = top_bar_container
        c_layout = QHBoxLayout(top_bar_container)
        c_layout.setContentsMargins(0, 0, 0, 0)
        c_layout.setSpacing(0)

        top_scroll = CadRibbonPageScrollArea(QWidget(), top_bar_container)
        top_scroll.setHorizontalScrollBarPolicy(qenum(Qt, "ScrollBarPolicy", "ScrollBarAlwaysOff"))
        top_bar = top_scroll.widget()
        self.top_scroll = top_scroll
        self.top_bar = top_bar
        layout = QHBoxLayout(top_bar)
        layout.setContentsMargins(6, 2, 8, 2)
        layout.setSpacing(2)

        self.btn_app = QToolButton(top_bar)
        # Plugin emblem on the neutral ribbon button style (no Autodesk red "A")
        self.btn_app.setObjectName("CadAppMenuButton")
        self.btn_app.setText("▾")
        self._set_icon(self.btn_app, "app_a", 18)
        self.btn_app.setIconSize(QSize(18, 18))
        self.btn_app.setMinimumSize(38, 26)
        self.btn_app.setSizePolicy(_policy("Fixed"), _policy("Fixed"))
        self.btn_app.setToolButtonStyle(qenum(Qt, "ToolButtonStyle", "ToolButtonTextBesideIcon"))
        self.btn_app.setToolTip(tr("Menu de l'application QGIS CAD Suite"))
        self.btn_app.setPopupMode(qenum(QToolButton, "ToolButtonPopupMode", "InstantPopup"))
        self._setup_application_menu()
        layout.addWidget(self.btn_app)
        layout.addSpacing(5)

        mw = self.main_window
        self._add_quick_tool(layout, tr("Nouveau Dessin CAO"), "Ctrl+N", "new", mw._action_new)
        self._add_quick_tool(layout, tr("Ouvrir DWG / DXF"), "Ctrl+O", "dwg", mw._action_import_cad)
        self._add_quick_tool(layout, tr("Enregistrer le Projet"), "Ctrl+S", "save", mw._action_save)
        self._add_quick_tool(layout, tr("Tracer / Impression PDF"), "Ctrl+P", "plot", mw._action_export_pdf)
        layout.addWidget(self._separator(top_bar))
        self._add_quick_tool(
            layout,
            tr("Annuler"),
            "Ctrl+Z",
            "undo",
            mw._action_undo,
            help_text=tr("Annule la dernière modification (pile d'annulation QGIS de la couche)"),
        )
        self._add_quick_tool(layout, tr("Rétablir"), "Ctrl+Y", "redo", mw._action_redo)
        layout.addWidget(self._separator(top_bar))

        self.combo_workspace = QComboBox(top_bar)
        self.combo_workspace.setObjectName("combo_workspace")
        self.combo_workspace.addItems([
            tr("Dessin 2D et annotation"),
            tr("Données CAO / SIG"),
            tr("Cadastre & Topographie"),
        ])
        self.combo_workspace.setToolTip(tr("Espace de travail : choisit l'onglet du ruban adapté"))
        self._fit_combo_width(
            self.combo_workspace, [self.combo_workspace.itemText(i) for i in range(self.combo_workspace.count())], 110, icon_w=0
        )
        self.combo_workspace.setSizePolicy(_policy("Preferred"), _policy("Fixed"))
        self.combo_workspace.currentIndexChanged.connect(self._on_workspace_changed)
        layout.addWidget(self.combo_workspace)

        layout.addStretch(1)
        self.lbl_title = _ElidingTitleLabel(top_bar)
        self.lbl_title.setText("QGIS CAD Suite 2025 — [Dessin1.dwg]")
        self.lbl_title.setObjectName("RibbonTitle")
        self.lbl_title.setMinimumWidth(0)
        self.lbl_title.setAlignment(qenum(Qt, "AlignmentFlag", "AlignCenter"))
        self.lbl_title.setSizePolicy(_policy("Ignored"), _policy("Preferred"))
        layout.addWidget(self.lbl_title, 2)
        layout.addStretch(1)

        self.combo_search = QComboBox(top_bar)
        self.combo_search.setObjectName("combo_search")
        self.combo_search.setEditable(True)
        self.combo_search.setInsertPolicy(qenum(QComboBox, "InsertPolicy", "NoInsert"))
        self.combo_search.setMinimumWidth(145)
        self.combo_search.setMaximumWidth(230)
        self.combo_search.setSizePolicy(_policy("Preferred"), _policy("Fixed"))
        self.combo_search.lineEdit().setPlaceholderText(tr("Rechercher une commande..."))
        self.combo_search.setToolTip(tr("Rechercher et lancer une commande (nom, alias ou description)"))
        self._populate_search()
        self.combo_search.activated.connect(self._on_search_activated)
        layout.addWidget(self.combo_search)

        c_layout.addWidget(top_scroll)
        top_bar_h = max(self._top_bar_h(), top_bar.sizeHint().height())
        top_bar_container.setFixedHeight(top_bar_h)
        self.main_layout.addWidget(top_bar_container)

    def _populate_search(self):
        try:
            from .cad_floating_cli import command_catalog
            items = []
            for name, desc, aliases in command_catalog():
                label = name
                if aliases:
                    label += f" ({', '.join(aliases[:3])})"
                if desc:
                    label += f" — {desc}"
                items.append((label, name))
        except Exception:
            items = [(n, n) for n in ("LINE", "PLINE", "CIRCLE", "OFFSET", "FILLET")]
        for label, name in items:
            self.combo_search.addItem(label, name)
        self.combo_search.setCurrentIndex(-1)
        comp = self.combo_search.completer()
        if comp is not None:
            comp.setCaseSensitivity(qenum(Qt, "CaseSensitivity", "CaseInsensitive"))
            try:
                comp.setFilterMode(qenum(Qt, "MatchFlag", "MatchContains"))
                comp.setCompletionMode(qenum(type(comp), "CompletionMode", "PopupCompletion"))
            except Exception:
                pass

    def _separator(self, parent=None):
        sep = QFrame(parent or self)
        sep.setObjectName("RibbonSeparator")
        sep.setFrameShape(qenum(QFrame, "Shape", "VLine"))
        sep.setFixedWidth(1)
        return sep

    def _set_icon(self, btn, name: str, size: int):
        btn.setIcon(CadIconFactory.get_icon(name, size, dark=self._icons_dark()))
        self._icon_buttons.append((btn, name, size))

    def _add_menu_action(self, menu: QMenu, icon_name: str, text: str, callback: Callable, size: int = 16):
        act = menu.addAction(CadIconFactory.get_icon(icon_name, size, dark=self._icons_dark()), text)
        act.triggered.connect(lambda checked=False: callback())
        self._icon_actions.append((act, icon_name, size))
        return act

    def _icons_dark(self) -> Optional[bool]:
        return True if getattr(self.main_window, "cad_dark", False) else False

    def refresh_icons(self):
        """Re-render every icon and swatch for the active Dark / Light theme."""
        dark = self._icons_dark()
        alive_btns = []
        for btn, name, size in self._icon_buttons:
            try:
                cur = btn.iconSize().width()
                btn.setIcon(CadIconFactory.get_icon(name, cur if 0 < cur < size else size, dark=dark))
                alive_btns.append((btn, name, size))
            except RuntimeError:
                pass
        self._icon_buttons = alive_btns

        alive_acts = []
        for act, name, size in self._icon_actions:
            try:
                act.setIcon(CadIconFactory.get_icon(name, size, dark=dark))
                alive_acts.append((act, name, size))
            except RuntimeError:
                pass
        self._icon_actions = alive_acts

        self._refresh_layer_placeholder_icon()
        self._refresh_property_icons()
        self._invalidate_panel_widths()

    def apply_theme(self, dark: Optional[bool] = None):
        """Theme hook called by CadStudioMainWindow on Dark/Light toggle."""
        self.refresh_icons()

    def _add_quick_tool(
        self,
        layout,
        title: str,
        shortcut: str,
        icon_name: str,
        callback: Callable,
        help_text: str = "",
    ):
        btn = QToolButton(self)
        btn.setAutoRaise(True)
        self._set_icon(btn, icon_name, 16)
        btn.setIconSize(QSize(16, 16))
        btn.setMinimumSize(24, 24)
        btn.setSizePolicy(_policy("Fixed"), _policy("Fixed"))
        btn.setToolTip(
            command_tooltip(f"{title} ({shortcut})" if shortcut else title, shortcut="", help_text=help_text)
        )
        btn.clicked.connect(callback)
        layout.addWidget(btn)
        return btn

    def _setup_application_menu(self):
        menu = QMenu(self)
        mw = self.main_window
        self._add_menu_action(menu, "new", tr("Nouveau Dessin CAO"), mw._action_new)
        def new_win_cb():
            plugin = self.plugin
            if plugin is not None and hasattr(plugin, "open_cad_studio_window"):
                plugin.open_cad_studio_window()
            else:
                mw._action_new()

        self._add_menu_action(menu, "new_window", tr("Nouvelle Fenêtre Studio (Détachée)"), new_win_cb)
        self._add_menu_action(menu, "dwg", tr("Importer DWG / DXF…"), mw._action_import_cad)
        self._add_menu_action(menu, "save", tr("Enregistrer le Projet"), mw._action_save)
        menu.addSeparator()
        self._add_menu_action(menu, "dxf", tr("Exporter vers DXF…"), mw._action_export_dxf)
        self._add_menu_action(menu, "plot", tr("Tracer / Exporter Plan PDF…"), mw._action_export_pdf)
        menu.addSeparator()
        self.act_compact = menu.addAction(tr("Ruban compact (onglets seulement)"))
        self.act_compact.setCheckable(True)
        self.act_compact.toggled.connect(self.set_collapsed)
        if hasattr(mw, "reset_workspace"):
            menu.addAction(tr("Réinitialiser l'espace de travail")).triggered.connect(mw.reset_workspace)
        menu.addSeparator()
        self._add_menu_action(menu, "docs", tr("Documentation & Rapport de Conception…"), mw._action_show_docs)
        self._add_menu_action(menu, "about", tr("À Propos de QGIS CAD Suite…"), mw._action_show_about)
        menu.addSeparator()
        menu.addAction(tr("Fermer l'Espace de Travail")).triggered.connect(mw.close)
        self.btn_app.setMenu(menu)

    # -------------------------------------------------------------
    # 2. Ribbon tab strip
    # -------------------------------------------------------------
    def _setup_ribbon_tab_bar(self):
        tab_container = QFrame(self)
        tab_container.setObjectName("CadRibbonTabBar")
        self.tab_container = tab_container
        c_layout = QHBoxLayout(tab_container)
        c_layout.setContentsMargins(0, 0, 4, 0)
        c_layout.setSpacing(0)

        tab_scroll = CadRibbonPageScrollArea(QWidget(), tab_container)
        tab_scroll.setHorizontalScrollBarPolicy(qenum(Qt, "ScrollBarPolicy", "ScrollBarAlwaysOff"))
        tab_bar = tab_scroll.widget()
        self.tab_scroll = tab_scroll
        self.tab_bar = tab_bar
        layout = QHBoxLayout(tab_bar)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(0)

        self.tab_buttons = []
        tabs = [
            (tr("DÉBUT"), tr("Outils principaux de dessin, modification, calques et propriétés")),
            (tr("INSERTION"), tr("Insertion de blocs, références externes DWG/DXF et données SIG")),
            (tr("ANNOTER"), tr("Cotations, textes, repères et tableaux attributaires")),
            (tr("VUE"), tr("Navigation, affichage, styles visuels et palettes")),
            (tr("SORTIE"), tr("Traçage PDF, gestionnaire de mises en page et export vectoriel")),
            (tr("OUTILS CAO"), tr("Gérer, audit, nettoyage, interopérabilité SIG et modules complémentaires")),
        ]
        for idx, (name, tip) in enumerate(tabs):
            btn = QPushButton(name, tab_bar)
            btn.setObjectName("RibbonTab")
            btn.setCheckable(True)
            btn.setFlat(True)
            btn.setChecked(idx == 0)
            btn.setToolTip(f"{name} — {tip}\n({tr('Double-cliquez pour réduire / déplier le ruban')})")
            btn.clicked.connect(lambda chk=False, index=idx: self._switch_tab(index))
            btn.installEventFilter(self)
            layout.addWidget(btn)
            self.tab_buttons.append(btn)
        layout.addStretch(1)
        c_layout.addWidget(tab_scroll, 1)

        self.btn_collapse = QToolButton(tab_container)
        self.btn_collapse.setAutoRaise(True)
        self.btn_collapse.setCheckable(True)
        self.btn_collapse.setFixedSize(24, 22)
        self.btn_collapse.setArrowType(qenum(Qt, "ArrowType", "UpArrow"))
        self.btn_collapse.setToolTip(tr("Réduire le ruban (mode compact)"))
        self.btn_collapse.toggled.connect(self.set_collapsed)
        c_layout.addWidget(self.btn_collapse)

        tab_bar_h = max(RIBBON_COLLAPSED_H - self._top_bar_h(), tab_bar.sizeHint().height())
        tab_container.setFixedHeight(tab_bar_h)
        self.main_layout.addWidget(tab_container)

    def eventFilter(self, obj, event):
        try:
            from ..compat import QEvent
            if obj in self.tab_buttons and event.type() == qenum(QEvent, "Type", "MouseButtonDblClick"):
                self.set_collapsed(not self._collapsed)
                return True
        except Exception:
            pass
        return super().eventFilter(obj, event)

    def _switch_tab(self, index: int):
        for i, btn in enumerate(self.tab_buttons):
            btn.setChecked(i == index)
        self.stacked_pages.setCurrentIndex(index)
        if self._collapsed:
            self.set_collapsed(False)
        self._update_responsive_panels()

    def set_collapsed(self, collapsed: bool):
        """Compact mode: only the tab strip stays visible."""
        collapsed = bool(collapsed)
        self._collapsed = collapsed
        self.stacked_pages.setVisible(not collapsed)
        for w, val in ((self.btn_collapse, collapsed), (getattr(self, "act_compact", None), collapsed)):
            if w is not None and w.isChecked() != val:
                w.blockSignals(True)
                w.setChecked(val)
                w.blockSignals(False)
        self.btn_collapse.setArrowType(qenum(Qt, "ArrowType", "DownArrow" if collapsed else "UpArrow"))
        self.btn_collapse.setToolTip(tr("Déplier le ruban") if collapsed else tr("Réduire le ruban (mode compact)"))
        self._update_height()
        try:
            from qgis.core import QgsSettings
            QgsSettings().setValue(_SETTINGS_COLLAPSED, collapsed)
        except Exception:
            pass

    def is_collapsed(self) -> bool:
        return self._collapsed

    def _restore_collapsed_state(self):
        collapsed = False
        try:
            from qgis.core import QgsSettings
            collapsed = QgsSettings().value(_SETTINGS_COLLAPSED, False, type=bool)
        except Exception:
            pass
        if collapsed:
            self.set_collapsed(True)
        else:
            self._update_height()

    def _update_height(self):
        if hasattr(self, "top_bar_container") and hasattr(self, "top_bar"):
            m = self.top_bar.layout().contentsMargins()
            kids = [c for c in (self.btn_app, self.combo_workspace, self.combo_search) if c is not None]
            tb_h = max(
                self._top_bar_h(),
                self.top_bar.sizeHint().height(),
                max(c.sizeHint().height() for c in kids) + m.top() + m.bottom(),
            )
            self.top_bar_container.setFixedHeight(tb_h)
        if hasattr(self, "tab_container") and hasattr(self, "tab_bar"):
            tab_h = max(RIBBON_COLLAPSED_H - self._top_bar_h(), self.tab_bar.sizeHint().height())
            self.tab_container.setFixedHeight(tab_h)
        h = 0
        for i in range(self.main_layout.count()):
            w = self.main_layout.itemAt(i).widget()
            if w is not None and not w.isHidden():
                if w.minimumHeight() > 0 and w.minimumHeight() == w.maximumHeight():
                    h += w.minimumHeight()  # fixed-height strips (top bar, tabs, pages)
                else:
                    h += max(w.minimumHeight(), w.sizeHint().height())
        if not self._collapsed:
            h = max(h, RIBBON_MIN_EXPANDED_H)
        self.setFixedHeight(h)

    @staticmethod
    def _top_bar_h() -> int:
        return _spacing_token("ribbon_top_h", 32)

    # -------------------------------------------------------------
    # Responsive zero-clipping engine
    # -------------------------------------------------------------
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._update_responsive_panels()

    def showEvent(self, event):
        super().showEvent(event)
        # Widths measured before the first show (unpolished, hidden widgets)
        # are unreliable: re-measure now that the stylesheet is applied.
        for p in self.all_panels():
            p.invalidate_width_cache()
        self._refit_top_bar()
        self._update_height()
        self._update_responsive_panels()

    def _refit_top_bar(self):
        """Re-fit top bar widths once the stylesheet font is known."""
        for name, minimum in (("combo_workspace", 110), ("combo_color", 122), ("combo_weight", 122), ("combo_ltype", 122)):
            cb = getattr(self, name, None)
            if cb is None:
                continue
            cb.ensurePolished()
            self._fit_combo_width(cb, [cb.itemText(i) for i in range(cb.count())], minimum, use_hint=True)
        if hasattr(self, "combo_layers"):
            self.combo_layers.ensurePolished()
            self._fit_combo_width(self.combo_layers, [tr("0 (Calque défaut)")], 134, icon_w=16)

    def _update_responsive_panels(self):
        """
        Zero-clipping responsive engine (MASTER_DESIGN_SYSTEM §2.2).

        For every page, panels start LARGE and shrink one level at a time
        (LARGE -> MEDIUM -> SMALL -> COLLAPSED) until the page fits the
        available width.  The next panel to shrink is the one with the lowest
        ``level * _LEVEL_COST - compact_priority`` (low-priority right-hand
        panels such as Utilitaires / Propriétés first); a step that would not
        save width is skipped.  Widths are measured on the real widgets
        (cached per panel and level), and the final result is verified against
        the page layout's own size hint.
        """
        if self._responsive_busy or not hasattr(self, "stacked_pages") or not self._page_panels:
            return
        avail_w = self.stacked_pages.width() if self.stacked_pages.width() > 0 else self.width()
        if avail_w <= 80:
            return
        self._responsive_busy = True
        try:
            if hasattr(self, "combo_search"):
                # Narrow windows: 140px (§2.1) but never clip the placeholder
                le = self.combo_search.lineEdit()
                need = _adv(le.fontMetrics(), le.placeholderText()) + 72 if le is not None else 140
                narrow = max(140, min(need, 300))
                self.combo_search.setMinimumWidth(narrow)
                self.combo_search.setMaximumWidth(narrow if self.width() < 1360 else max(230, narrow))
            for tab_idx, panels in enumerate(self._page_panels):
                if panels:
                    self._fit_page(tab_idx, panels, avail_w)
        finally:
            self._responsive_busy = False

    def _page_widget(self, tab_idx: int) -> Optional[QWidget]:
        area = self.stacked_pages.widget(tab_idx)
        return area.widget() if area is not None else None

    def _page_hint_w(self, page: QWidget) -> int:
        lay = page.layout()
        lay.invalidate()
        return lay.sizeHint().width()

    def _fit_page(self, tab_idx: int, panels: List[CadRibbonPanel], avail_w: int):
        page = self._page_widget(tab_idx)
        if page is None:
            return
        try:
            widths = {(p, lv): p.width_for_level(lv) for p in panels for lv in range(4)}
        except RuntimeError:
            return
        overhead = self._page_hint_w(page) - sum(widths[(p, p.level())] for p in panels)

        steps = sorted(
            ((lv * _LEVEL_COST - p.compact_priority, -i, lv, p) for i, p in enumerate(panels) for lv in (1, 2, 3)),
            key=lambda s: (s[0], s[1], s[2]),
        )
        levels = {p: LEVEL_LARGE for p in panels}
        total = overhead + sum(widths[(p, LEVEL_LARGE)] for p in panels)
        pos = 0
        while total > avail_w and pos < len(steps):
            _cost, _i, lv, p = steps[pos]
            pos += 1
            if levels[p] >= lv:
                continue
            old_w, new_w = widths[(p, levels[p])], widths[(p, lv)]
            if new_w < old_w:
                total -= old_w - new_w
                levels[p] = lv

        for p in panels:
            p.set_level(levels[p])

        # Verify with the real layout; keep shrinking if a hint was optimistic
        while pos < len(steps) and self._page_hint_w(page) > avail_w:
            _cost, _i, lv, p = steps[pos]
            pos += 1
            if levels[p] < lv and widths[(p, lv)] < widths[(p, levels[p])]:
                levels[p] = lv
                p.set_level(lv)
        page.updateGeometry()

    # -------------------------------------------------------------
    # 3. Ribbon pages
    # -------------------------------------------------------------
    def _setup_ribbon_pages(self):
        self.stacked_pages = QStackedWidget(self)
        builders = [
            ("page_home", self._create_page_home),
            ("page_insert", self._create_page_insert),
            ("page_annotate", self._create_page_annotate),
            ("page_view", self._create_page_view),
            ("page_output", self._create_page_output),
            ("page_cad_tools", self._create_page_cad_tools),
        ]
        # Panel: frame (2) + body padding (sm + xs) + large_h + PanelTitle; page margins sm*2
        pad = _spacing_token("sm", 4)
        base_h = 2 + pad + _spacing_token("xs", 2) + self.large_h + PANEL_TITLE_H + 2 * pad
        max_h = base_h
        self._page_panels = []
        metrics = self.panel_metrics()
        for attr, build in builders:
            page, panels = build()
            page.setObjectName("CadRibbonPage")
            setattr(self, attr, page)
            for p in panels:
                p.finalize(metrics)
            self._page_panels.append(panels)
            area = CadRibbonPageScrollArea(page, self.stacked_pages)
            self.stacked_pages.addWidget(area)
            max_h = max(max_h, page.sizeHint().height())
        # >= 134px (§2.1) and room for the last-resort thin scroll bar (no title clipping)
        page_headroom = max(max_h + 18, RIBBON_MIN_PAGES_H)
        self.stacked_pages.setFixedHeight(page_headroom)
        self.main_layout.addWidget(self.stacked_pages)

    def _new_page(self):
        page = QWidget()
        page.setAttribute(qenum(Qt, "WidgetAttribute", "WA_StyledBackground"), True)
        layout = QHBoxLayout(page)
        pad = _spacing_token("sm", 4)
        layout.setContentsMargins(pad + 1, pad, pad + 1, pad)
        layout.setSpacing(pad)
        return page, layout

    def _make_panel(
        self,
        title: str,
        page: QWidget,
        category_icon: str,
        compact_priority: int = 50,
    ) -> CadRibbonPanel:
        panel = CadRibbonPanel(title, page, category_icon=category_icon, compact_priority=compact_priority)
        self._set_icon(panel.compact_btn, category_icon, 28)
        return panel

    def _build_menu(self, parent: QWidget, entries: List[Tuple[str, str, Callable]]) -> QMenu:
        menu = QMenu(parent)
        for item in entries:
            if item is None:
                menu.addSeparator()
                continue
            label, icon_name, cb = item
            self._add_menu_action(menu, icon_name, label, cb)
        return menu

    def _run(self, command: str) -> Callable:
        return lambda checked=False: self.main_window._execute_cad_command(command)

    @staticmethod
    def _column(spacing: int = 2) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(spacing)
        return col

    @staticmethod
    def _row(spacing: int = 2) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(spacing)
        return row

    # ----- Début (Home)
    def _create_page_home(self) -> Tuple[QWidget, List[CadRibbonPanel]]:
        page, layout = self._new_page()
        mw = self.main_window
        panels: List[CadRibbonPanel] = []

        # 1. Dessin (Draw) — 4 large buttons (with split menus on Cercle/Arc) + 1 stacked split column
        p_draw = self._make_panel(tr("Dessin"), page, category_icon="line", compact_priority=20)
        self._add_large_button(p_draw.content_layout, tr("Ligne"), "line", self._run("LINE"), command="LINE")
        self._add_large_button(p_draw.content_layout, tr("Polyligne"), "polyline", self._run("PLINE"), command="PLINE")
        self._add_large_button(
            p_draw.content_layout,
            tr("Cercle"),
            "circle",
            self._run("CIRCLE"),
            command="CIRCLE",
            menu_items=[
                (tr("Centre, Rayon (C)"), "circle", self._run("CIRCLE")),
                (tr("Centre, Diamètre (C)"), "diameter", self._run("CIRCLE")),
                None,
                (tr("Ellipse (EL)"), "ellipse", self._run("ELLIPSE")),
                (tr("Point (PO)"), "osnap", self._run("POINT")),
            ],
        )
        self._add_large_button(
            p_draw.content_layout,
            tr("Arc"),
            "arc",
            self._run("ARC"),
            command="ARC",
            menu_items=[
                (tr("Arc 3 points (A)"), "arc", self._run("ARC")),
                (tr("Spline (SPL)"), "spline", self._run("SPLINE")),
                (tr("Nuage de révision (REVCLOUD)"), "revcloud", self._run("REVCLOUD")),
            ],
        )
        col_d = self._column()
        self._add_small_button(
            col_d,
            tr("Rectangle"),
            "rectangle",
            self._run("RECTANGLE"),
            command="RECTANGLE",
            menu_items=[
                (tr("Rectangle (REC)"), "rectangle", self._run("RECTANGLE")),
                (tr("Polygone (POL)"), "polygon", self._run("POLYGON")),
            ],
        )
        self._add_small_button(
            col_d,
            tr("Ellipse"),
            "ellipse",
            self._run("ELLIPSE"),
            command="ELLIPSE",
            menu_items=[
                (tr("Ellipse (EL)"), "ellipse", self._run("ELLIPSE")),
                (tr("Spline (SPL)"), "spline", self._run("SPLINE")),
                (tr("Polygone (POL)"), "polygon", self._run("POLYGON")),
            ],
        )
        self._add_small_button(
            col_d,
            tr("Hachures"),
            "hatch",
            self._run("HATCH"),
            command="HATCH",
            menu_items=[
                (tr("Hachures (H)"), "hatch", self._run("HATCH")),
                (tr("Nuage de révision (REVCLOUD)"), "revcloud", self._run("REVCLOUD")),
                (tr("Point (PO)"), "osnap", self._run("POINT")),
            ],
        )
        p_draw.content_layout.addLayout(col_d)
        draw_menu = self._build_menu(
            p_draw,
            [
                (tr("Ligne (L)"), "line", self._run("LINE")),
                (tr("Polyligne (PL)"), "polyline", self._run("PLINE")),
                (tr("Cercle (C)"), "circle", self._run("CIRCLE")),
                (tr("Arc (A)"), "arc", self._run("ARC")),
                None,
                (tr("Rectangle (REC)"), "rectangle", self._run("RECTANGLE")),
                (tr("Polygone (POL)"), "polygon", self._run("POLYGON")),
                (tr("Ellipse (EL)"), "ellipse", self._run("ELLIPSE")),
                (tr("Spline (SPL)"), "spline", self._run("SPLINE")),
                (tr("Hachures (H)"), "hatch", self._run("HATCH")),
                (tr("Nuage de révision (REVCLOUD)"), "revcloud", self._run("REVCLOUD")),
                (tr("Point (PO)"), "osnap", self._run("POINT")),
            ],
        )
        p_draw.set_compact_menu(draw_menu)
        p_draw.set_flyout_menu(draw_menu)
        layout.addWidget(p_draw)
        panels.append(p_draw)
        layout.addWidget(self._separator(page))

        # 2. Modification (Modify) — crisp 4-column AutoCAD layout with split-buttons
        p_mod = self._make_panel(tr("Modification"), page, category_icon="move", compact_priority=30)
        mod_cols = [self._column() for _ in range(4)]

        # Col 1: Déplacer / Copier / Étirer
        self._add_small_button(mod_cols[0], tr("Déplacer"), "move", self._run("MOVE"), command="MOVE")
        self._add_small_button(mod_cols[0], tr("Copier"), "copy", self._run("COPY"), command="COPY")
        self._add_small_button(mod_cols[0], tr("Étirer"), "stretch", self._run("STRETCH"), command="STRETCH")

        # Col 2: Rotation / Miroir / Échelle
        self._add_small_button(mod_cols[1], tr("Rotation"), "rotate", self._run("ROTATE"), command="ROTATE")
        self._add_small_button(mod_cols[1], tr("Miroir"), "mirror", self._run("MIRROR"), command="MIRROR")
        self._add_small_button(mod_cols[1], tr("Échelle"), "scale", self._run("SCALE"), command="SCALE")

        # Col 3: Ajuster ▾ (Ajuster/Prolonger) / Raccord ▾ (Raccord/Chanfrein) / Réseau ▾ (Réseau/Joindre/Coupure)
        self._add_small_button(
            mod_cols[2],
            tr("Ajuster"),
            "trim",
            self._run("TRIM"),
            command="TRIM",
            menu_items=[
                (tr("Ajuster (TR)"), "trim", self._run("TRIM")),
                (tr("Prolonger (EX)"), "extend", self._run("EXTEND")),
            ],
        )
        self._add_small_button(
            mod_cols[2],
            tr("Raccord"),
            "fillet",
            self._run("FILLET"),
            command="FILLET",
            menu_items=[
                (tr("Raccord (F)"), "fillet", self._run("FILLET")),
                (tr("Chanfrein (CHA)"), "chamfer", self._run("CHAMFER")),
            ],
        )
        self._add_small_button(
            mod_cols[2],
            tr("Réseau"),
            "array",
            self._run("ARRAY"),
            command="ARRAY",
            menu_items=[
                (tr("Réseau rectangulaire (AR)"), "array", self._run("ARRAY")),
                (tr("Réseau polaire (AR)"), "array_polar", self._run("ARRAY")),
                None,
                (tr("Joindre (J)"), "join", self._run("JOIN")),
                (tr("Coupure (BR)"), "break", self._run("BREAK")),
            ],
        )

        # Col 4: Effacer / Décomposer / Décaler
        self._add_small_button(mod_cols[3], tr("Effacer"), "erase", self._run("ERASE"), command="ERASE")
        self._add_small_button(mod_cols[3], tr("Décomposer"), "explode", self._run("EXPLODE"), command="EXPLODE")
        self._add_small_button(mod_cols[3], tr("Décaler"), "offset", self._run("OFFSET"), command="OFFSET")

        for c in mod_cols:
            p_mod.content_layout.addLayout(c)

        mod_menu = self._build_menu(
            p_mod,
            [
                (tr("Déplacer (M)"), "move", self._run("MOVE")),
                (tr("Copier (CO)"), "copy", self._run("COPY")),
                (tr("Étirer (S)"), "stretch", self._run("STRETCH")),
                (tr("Rotation (RO)"), "rotate", self._run("ROTATE")),
                (tr("Miroir (MI)"), "mirror", self._run("MIRROR")),
                (tr("Échelle (SC)"), "scale", self._run("SCALE")),
                None,
                (tr("Ajuster (TR)"), "trim", self._run("TRIM")),
                (tr("Prolonger (EX)"), "extend", self._run("EXTEND")),
                (tr("Raccord (F)"), "fillet", self._run("FILLET")),
                (tr("Chanfrein (CHA)"), "chamfer", self._run("CHAMFER")),
                (tr("Décaler (O)"), "offset", self._run("OFFSET")),
                (tr("Réseau (AR)"), "array", self._run("ARRAY")),
                None,
                (tr("Effacer (E)"), "erase", self._run("ERASE")),
                (tr("Décomposer (X)"), "explode", self._run("EXPLODE")),
                (tr("Joindre (J)"), "join", self._run("JOIN")),
                (tr("Coupure (BR)"), "break", self._run("BREAK")),
                (tr("Supprimer doublons (OVERKILL)"), "overkill", self._run("OVERKILL")),
            ],
        )
        p_mod.set_compact_menu(mod_menu)
        p_mod.set_flyout_menu(mod_menu)
        layout.addWidget(p_mod)
        panels.append(p_mod)
        layout.addWidget(self._separator(page))

        # 3. Annotation rapide (Annotation)
        p_ann = self._make_panel(tr("Annotation rapide"), page, category_icon="dimension", compact_priority=50)
        self._add_large_button(
            p_ann.content_layout,
            tr("Texte"),
            "text",
            self._run("TEXT"),
            command="TEXT",
            menu_items=[
                (tr("Texte simple (DT)"), "text", self._run("TEXT")),
                (tr("Texte multiligne (MT)"), "mtext", self._run("MTEXT")),
            ],
        )
        self._add_large_button(
            p_ann.content_layout,
            tr("Cote"),
            "dimension",
            self._run("DIMENSION"),
            command="DIMENSION",
            menu_items=[
                (tr("Cote rapide (DIM)"), "dimension", self._run("DIMENSION")),
                (tr("Cote linéaire (DLI)"), "dim_linear", self._run("DIMLINEAR")),
                (tr("Cote alignée (DAL)"), "dim_aligned", self._run("DIMALIGNED")),
                (tr("Cote angulaire (DAN)"), "dim_angular", self._run("DIMANGULAR")),
                (tr("Cote rayon (DRA)"), "dim_radius", self._run("DIMRADIUS")),
                (tr("Cote diamètre (DDI)"), "dim_diameter", self._run("DIMDIAMETER")),
            ],
        )
        col_a = self._column()
        self._add_small_button(col_a, tr("Repère"), "leader", self._run("MLEADER"), command="MLEADER")
        self._add_small_button(
            col_a,
            tr("Tableau"),
            "table",
            mw._action_show_attribute_table,
            help_text=tr("Ouvre la table attributaire de la couche active"),
        )
        self._add_small_button(
            col_a,
            tr("Note SIG"),
            "gis_leader",
            mw._action_annotate_gis_feature,
            command="GISLEADER",
            help_text=tr("Cliquez sur une entité SIG pour lui attacher une flèche avec note"),
        )
        p_ann.content_layout.addLayout(col_a)
        ann_menu = self._build_menu(
            p_ann,
            [
                (tr("Texte simple (DT)"), "text", self._run("TEXT")),
                (tr("Texte multiligne (MT)"), "mtext", self._run("MTEXT")),
                None,
                (tr("Cote rapide (DIM)"), "dimension", self._run("DIMENSION")),
                (tr("Cote linéaire (DLI)"), "dim_linear", self._run("DIMLINEAR")),
                (tr("Cote alignée (DAL)"), "dim_aligned", self._run("DIMALIGNED")),
                (tr("Cote angulaire (DAN)"), "dim_angular", self._run("DIMANGULAR")),
                (tr("Cote rayon (DRA)"), "dim_radius", self._run("DIMRADIUS")),
                (tr("Cote diamètre (DDI)"), "dim_diameter", self._run("DIMDIAMETER")),
                None,
                (tr("Ligne de repère (MLEADER)"), "leader", self._run("MLEADER")),
                (tr("Tableau attributaire (TABLE)"), "table", mw._action_show_attribute_table),
            ],
        )
        p_ann.set_compact_menu(ann_menu)
        p_ann.set_flyout_menu(ann_menu)
        layout.addWidget(p_ann)
        panels.append(p_ann)
        layout.addWidget(self._separator(page))

        # 4. Calques (Layers)
        p_layers = self._make_panel(tr("Calques"), page, category_icon="layer_properties", compact_priority=60)
        self._add_large_button(
            p_layers.content_layout,
            tr("Propriétés\nCalques"),
            "layer_properties",
            mw._toggle_layers_dock,
            shortcut="Ctrl+L",
            help_text=tr("Affiche / masque le panneau Calques (arbre des couches QGIS)"),
        )
        col_l = self._column()
        self.combo_layers = self._make_layer_combo(p_layers)
        col_l.addWidget(self.combo_layers)
        row1 = self._row()
        self._add_small_button(
            row1,
            tr("Courant"),
            "layer_current",
            self._make_layer_current,
            help_text=tr("Définit la couche choisie comme cible de dessin"),
        )
        self._add_small_button(
            row1,
            tr("Nouveau"),
            "layer_new",
            mw._action_new_cad_layer,
            help_text=tr("Crée une couche de dessin CAO (mémoire) dans le SCR du projet"),
        )
        col_l.addLayout(row1)
        row2 = self._row()
        self._add_small_button(
            row2,
            tr("Geler"),
            "layer_freeze",
            self._run("LAYFRZ"),
            command="LAYFRZ",
            help_text=tr("Gèle le calque sélectionné"),
        )
        self._add_small_button(
            row2,
            tr("Verrouiller"),
            "layer_lock",
            self._run("LAYLCK"),
            command="LAYLCK",
            help_text=tr("Verrouille le calque sélectionné"),
        )
        col_l.addLayout(row2)
        p_layers.content_layout.addLayout(col_l)
        layers_menu = self._build_menu(
            p_layers,
            [
                (tr("Propriétés des calques (Ctrl+L)"), "layer_properties", mw._toggle_layers_dock),
                (tr("Définir courant"), "layer_current", self._make_layer_current),
                (tr("Nouveau calque CAO"), "layer_new", mw._action_new_cad_layer),
                None,
                (tr("Geler le calque (LAYFRZ)"), "layer_freeze", self._run("LAYFRZ")),
                (tr("Libérer tous les calques (LAYTHW)"), "layer_properties", self._run("LAYTHW")),
                (tr("Verrouiller le calque (LAYLCK)"), "layer_lock", self._run("LAYLCK")),
                (tr("Déverrouiller (LAYULK)"), "layer_lock", self._run("LAYULK")),
                (tr("Isoler (LAYISO)"), "groups", self._run("LAYISO")),
                (tr("Annuler isolation (LAYUNISO)"), "groups", self._run("LAYUNISO")),
            ],
        )
        p_layers.set_compact_menu(layers_menu)
        p_layers.set_flyout_menu(layers_menu)
        layout.addWidget(p_layers)
        panels.append(p_layers)
        layout.addWidget(self._separator(page))

        # 5. Propriétés ByLayer (Properties) — compact priority 80 (auto-compacts at 1280px)
        p_props = self._make_panel(tr("Propriétés ByLayer"), page, category_icon="properties", compact_priority=80)
        self._add_large_button(
            p_props.content_layout,
            tr("Palette\nPropriétés"),
            "properties",
            mw._toggle_properties_dock,
            shortcut="Ctrl+1",
            help_text=tr("Affiche la palette complète des propriétés CAO"),
        )
        col_p = self._column(spacing=2)
        self.combo_color = QComboBox(p_props)
        self.combo_weight = QComboBox(p_props)
        self.combo_ltype = QComboBox(p_props)
        self._fill_property_combos()
        for cb, tip in (
            (self.combo_color, tr("Couleur des entités sélectionnées (champ Color)")),
            (self.combo_weight, tr("Épaisseur de ligne des entités sélectionnées (champ Lineweight)")),
            (self.combo_ltype, tr("Type de ligne des entités sélectionnées (champ Linetype)")),
        ):
            cb.setToolTip(tip)
            self._fit_combo_width(cb, [cb.itemText(i) for i in range(cb.count())], 122)
            cb.setFixedHeight(self.small_h)
            cb.setSizePolicy(_policy("Preferred"), _policy("Fixed"))
            col_p.addWidget(cb)

        self.combo_color.currentIndexChanged.connect(self._on_bylayer_color_changed)
        self.combo_weight.currentIndexChanged.connect(self._on_bylayer_weight_changed)
        self.combo_ltype.currentIndexChanged.connect(self._on_bylayer_ltype_changed)
        p_props.content_layout.addLayout(col_p)
        props_menu = self._build_menu(
            p_props,
            [
                (tr("Palette Propriétés (Ctrl+1)"), "properties", mw._toggle_properties_dock),
                (tr("Liste d'entités (LIST)"), "docs", self._run("LIST")),
                None,
                (tr("Couleur DuCalque"), "matchprop", lambda: self.combo_color.setCurrentIndex(0)),
                (tr("Épaisseur DuCalque"), "lwt", lambda: self.combo_weight.setCurrentIndex(0)),
                (tr("Type de ligne DuCalque"), "line", lambda: self.combo_ltype.setCurrentIndex(0)),
                None,
                (tr("Options CAO (OPTIONS)"), "workspace_gear", self._run("OPTIONS")),
            ],
        )
        p_props.set_compact_menu(props_menu)
        p_props.set_flyout_menu(props_menu)
        layout.addWidget(p_props)
        panels.append(p_props)
        layout.addWidget(self._separator(page))

        # 6. Utilitaires (Utilities) — compact priority 90 (auto-compacts at 1280px)
        p_utils = self._make_panel(tr("Utilitaires"), page, category_icon="measure", compact_priority=90)
        self._add_large_button(
            p_utils.content_layout,
            tr("Mesurer"),
            "measure",
            self._run("MEASURE"),
            command="MEASURE",
            menu_items=[
                (tr("Distance (DI)"), "measure", self._run("MEASURE")),
                (tr("Aire / Périmètre (AA)"), "metrics", self._run("AREA")),
                (tr("Coordonnées Point (ID)"), "osnap", self._run("ID")),
                (tr("Liste d'entité (LI)"), "docs", self._run("LIST")),
            ],
        )
        col_u = self._column()
        self._add_small_button(
            col_u,
            tr("Sélect. rapide"),
            "qselect",
            mw._action_quick_select,
            help_text=tr("Sélection par expression (QSELECT)"),
        )
        self._add_small_button(
            col_u,
            tr("Calculatrice"),
            "calc",
            mw._action_calc,
            help_text=tr("Calculatrice d'expressions QGIS"),
        )
        paste_cb = getattr(mw, "_action_paste_clip", self._run("COPYBASE"))
        copy_cb = getattr(mw, "_action_copy_clip", self._run("COPYBASE"))
        cut_cb = getattr(mw, "_action_cut", self._run("ERASE"))
        self._add_small_button(
            col_u,
            tr("Presse-papiers"),
            "clipboard_paste",
            paste_cb,
            help_text=tr("Coller / Copier / Couper / Copier avec point de base"),
            menu_items=[
                (tr("Coller (Ctrl+V)"), "clipboard_paste", paste_cb),
                (tr("Copier (Ctrl+C)"), "copy", copy_cb),
                (tr("Copier avec point de base (COPYBASE)"), "matchprop", self._run("COPYBASE")),
                (tr("Couper (Ctrl+X)"), "erase", cut_cb),
            ],
        )
        p_utils.content_layout.addLayout(col_u)
        utils_menu = self._build_menu(
            p_utils,
            [
                (tr("Mesurer Distance (DI)"), "measure", self._run("MEASURE")),
                (tr("Aire / Périmètre (AA)"), "metrics", self._run("AREA")),
                (tr("Coordonnées Point (ID)"), "osnap", self._run("ID")),
                (tr("Liste (LI)"), "docs", self._run("LIST")),
                None,
                (tr("Sélection rapide (QSELECT)"), "qselect", mw._action_quick_select),
                (tr("Calculatrice (CALC)"), "calc", mw._action_calc),
                None,
                (tr("Coller (Ctrl+V)"), "clipboard_paste", paste_cb),
                (tr("Copier (Ctrl+C)"), "copy", copy_cb),
                (tr("Copier avec point de base (COPYBASE)"), "matchprop", self._run("COPYBASE")),
                (tr("Couper (Ctrl+X)"), "erase", cut_cb),
            ],
        )
        p_utils.set_compact_menu(utils_menu)
        p_utils.set_flyout_menu(utils_menu)
        layout.addWidget(p_utils)
        panels.append(p_utils)

        layout.addStretch(1)
        return page, panels

    # ----- Insertion
    def _create_page_insert(self) -> Tuple[QWidget, List[CadRibbonPanel]]:
        page, layout = self._new_page()
        mw = self.main_window
        panels: List[CadRibbonPanel] = []

        p_blocks = self._make_panel(tr("Blocs"), page, category_icon="insert_block", compact_priority=40)
        self._add_large_button(
            p_blocks.content_layout, tr("Insérer\nBloc"), "insert", self._run("INSERT"), command="INSERT"
        )
        self._add_large_button(
            p_blocks.content_layout, tr("Créer\nBloc"), "block", self._run("BLOCK"), command="BLOCK"
        )
        blocks_menu = self._build_menu(
            p_blocks,
            [
                (tr("Insérer Bloc (I)"), "insert", self._run("INSERT")),
                (tr("Créer Bloc (B)"), "block", self._run("BLOCK")),
            ],
        )
        p_blocks.set_compact_menu(blocks_menu)
        p_blocks.set_flyout_menu(blocks_menu)
        layout.addWidget(p_blocks)
        panels.append(p_blocks)
        layout.addWidget(self._separator(page))

        p_ref = self._make_panel(tr("Références & Fichiers"), page, category_icon="dwg", compact_priority=60)
        self._add_large_button(
            p_ref.content_layout,
            tr("Attacher\nDWG / DXF"),
            "dwg",
            mw._action_import_cad,
            shortcut="Ctrl+O",
            help_text=tr("Importe un dessin DWG/DXF avec choix du SCR"),
        )
        self._add_large_button(
            p_ref.content_layout,
            tr("Attacher\nRaster"),
            "raster",
            mw._action_import_raster,
            help_text=tr("Ajoute une image géoréférencée / orthophoto"),
        )
        ref_menu = self._build_menu(
            p_ref,
            [
                (tr("Importer DWG / DXF (Ctrl+O)"), "dwg", mw._action_import_cad),
                (tr("Attacher Raster / Orthophoto"), "raster", mw._action_import_raster),
            ],
        )
        p_ref.set_compact_menu(ref_menu)
        p_ref.set_flyout_menu(ref_menu)
        layout.addWidget(p_ref)
        panels.append(p_ref)
        layout.addWidget(self._separator(page))

        p_gis = self._make_panel(tr("Données SIG"), page, category_icon="gpkg", compact_priority=80)
        self._add_large_button(
            p_gis.content_layout,
            tr("Couche\nGeoPackage"),
            "gpkg",
            mw._action_add_geopackage,
            help_text=tr("Charge les tables vectorielles d'un GeoPackage"),
        )
        self._add_large_button(
            p_gis.content_layout,
            tr("PostGIS"),
            "postgis",
            mw._action_add_postgis,
            help_text=tr("Ouvre le gestionnaire de sources QGIS sur PostgreSQL"),
        )
        self._add_large_button(
            p_gis.content_layout,
            tr("Couche\nVecteur"),
            "vector",
            mw._action_add_vector,
            help_text=tr("Ajoute un Shapefile, GeoJSON, KML…"),
        )
        gis_menu = self._build_menu(
            p_gis,
            [
                (tr("Couche GeoPackage"), "gpkg", mw._action_add_geopackage),
                (tr("Base PostGIS"), "postgis", mw._action_add_postgis),
                (tr("Couche Vecteur (SHP/GeoJSON)"), "vector", mw._action_add_vector),
            ],
        )
        p_gis.set_compact_menu(gis_menu)
        p_gis.set_flyout_menu(gis_menu)
        layout.addWidget(p_gis)
        panels.append(p_gis)

        layout.addStretch(1)
        return page, panels

    # ----- Annoter
    def _create_page_annotate(self) -> Tuple[QWidget, List[CadRibbonPanel]]:
        page, layout = self._new_page()
        mw = self.main_window
        panels: List[CadRibbonPanel] = []

        p_txt = self._make_panel(tr("Texte"), page, category_icon="mtext", compact_priority=40)
        self._add_large_button(
            p_txt.content_layout, tr("Texte\nmultiligne"), "mtext", self._run("MTEXT"), command="MTEXT"
        )
        self._add_large_button(
            p_txt.content_layout, tr("Texte\nsimple"), "text", self._run("TEXT"), command="TEXT"
        )
        txt_menu = self._build_menu(
            p_txt,
            [
                (tr("Texte multiligne (MT)"), "mtext", self._run("MTEXT")),
                (tr("Texte simple (DT)"), "text", self._run("TEXT")),
            ],
        )
        p_txt.set_compact_menu(txt_menu)
        p_txt.set_flyout_menu(txt_menu)
        layout.addWidget(p_txt)
        panels.append(p_txt)
        layout.addWidget(self._separator(page))

        p_dim = self._make_panel(tr("Cotation"), page, category_icon="dim_linear", compact_priority=50)
        self._add_large_button(
            p_dim.content_layout, tr("Cote\nlinéaire"), "dim_linear", self._run("DIMLINEAR"), command="DIMLINEAR"
        )
        self._add_large_button(
            p_dim.content_layout, tr("Cote\nalignée"), "dim_aligned", self._run("DIMALIGNED"), command="DIMALIGNED"
        )
        col = self._column()
        self._add_small_button(col, tr("Cote angulaire"), "dim_angular", self._run("DIMANGULAR"), command="DIMANGULAR")
        self._add_small_button(col, tr("Cote rayon"), "dim_radius", self._run("DIMRADIUS"), command="DIMRADIUS")
        self._add_small_button(
            col, tr("Cote diamètre"), "dim_diameter", self._run("DIMDIAMETER"), command="DIMDIAMETER"
        )
        p_dim.content_layout.addLayout(col)
        dim_menu = self._build_menu(
            p_dim,
            [
                (tr("Cote linéaire (DLI)"), "dim_linear", self._run("DIMLINEAR")),
                (tr("Cote alignée (DAL)"), "dim_aligned", self._run("DIMALIGNED")),
                (tr("Cote angulaire (DAN)"), "dim_angular", self._run("DIMANGULAR")),
                (tr("Cote rayon (DRA)"), "dim_radius", self._run("DIMRADIUS")),
                (tr("Cote diamètre (DDI)"), "dim_diameter", self._run("DIMDIAMETER")),
            ],
        )
        p_dim.set_compact_menu(dim_menu)
        p_dim.set_flyout_menu(dim_menu)
        layout.addWidget(p_dim)
        panels.append(p_dim)
        layout.addWidget(self._separator(page))

        p_lead = self._make_panel(tr("Repères"), page, category_icon="leader", compact_priority=70)
        self._add_large_button(
            p_lead.content_layout, tr("Ligne de\nrepère"), "leader", self._run("MLEADER"), command="MLEADER"
        )
        col = self._column()
        self._add_small_button(
            col,
            tr("Auto-Repères SIG"),
            "gis_leader",
            mw._action_generate_feature_leaders,
            help_text=tr("Génère automatiquement des repères fléchés avec notes pour toutes les entités SIG"),
        )
        self._add_small_button(
            col,
            tr("Annoter entité"),
            "mleader_add",
            mw._action_annotate_gis_feature,
            command="GISLEADER",
            help_text=tr("Cliquez sur une entité SIG pour lui attacher une flèche avec note"),
        )
        col.addStretch(1)
        p_lead.content_layout.addLayout(col)
        lead_menu = self._build_menu(
            p_lead,
            [
                (tr("Ligne de repère (MLEADER)"), "leader", self._run("MLEADER")),
                (tr("Auto-Repères SIG"), "gis_leader", mw._action_generate_feature_leaders),
                (tr("Annoter une entité SIG (GISLEADER)"), "mleader_add", mw._action_annotate_gis_feature),
            ],
        )
        p_lead.set_compact_menu(lead_menu)
        p_lead.set_flyout_menu(lead_menu)
        layout.addWidget(p_lead)
        panels.append(p_lead)
        layout.addWidget(self._separator(page))

        p_tbl = self._make_panel(tr("Tableaux"), page, category_icon="table", compact_priority=85)
        self._add_large_button(
            p_tbl.content_layout,
            tr("Table\nattributaire"),
            "table",
            mw._action_show_attribute_table,
            help_text=tr("Ouvre la table attributaire QGIS de la couche active"),
        )
        tbl_menu = self._build_menu(
            p_tbl,
            [(tr("Table attributaire (TABLE)"), "table", mw._action_show_attribute_table)],
        )
        p_tbl.set_compact_menu(tbl_menu)
        p_tbl.set_flyout_menu(tbl_menu)
        layout.addWidget(p_tbl)
        panels.append(p_tbl)

        layout.addStretch(1)
        return page, panels

    # ----- Vue
    def _create_page_view(self) -> Tuple[QWidget, List[CadRibbonPanel]]:
        page, layout = self._new_page()
        mw = self.main_window
        panels: List[CadRibbonPanel] = []

        p_nav = self._make_panel(tr("Navigation"), page, category_icon="pan", compact_priority=40)
        self._add_large_button(p_nav.content_layout, tr("Panoramique"), "pan", mw._action_set_pan, command="PAN")
        self._add_large_button(
            p_nav.content_layout,
            tr("Zoom\nétendue"),
            "zoom_extents",
            lambda checked=False: mw.canvas.zoomToFullExtent(),
            help_text=tr("Zoom sur l'emprise de toutes les couches"),
        )
        col = self._column()
        self._add_small_button(col, tr("Zoom fenêtre"), "zoom_window", mw._action_zoom_window)
        self._add_small_button(col, tr("Zoom avant"), "zoom_in", mw._action_zoom_in)
        self._add_small_button(col, tr("Zoom arrière"), "zoom_out", mw._action_zoom_out)
        col2 = self._column()
        self._add_small_button(
            col2,
            tr("Vue préc."),
            "view_previous",
            getattr(mw, "_action_zoom_previous", mw._action_zoom_out),
            shortcut="Alt+←",
        )
        self._add_small_button(
            col2,
            tr("Vue suiv."),
            "view_next",
            getattr(mw, "_action_zoom_next", mw._action_zoom_in),
            shortcut="Alt+→",
        )
        self._add_small_button(col2, tr("Régénérer"), "redo", self._run("REGEN"), command="REGEN")
        p_nav.content_layout.addLayout(col)
        p_nav.content_layout.addLayout(col2)
        nav_menu = self._build_menu(
            p_nav,
            [
                (tr("Panoramique (P)"), "pan", mw._action_set_pan),
                (tr("Zoom étendue (Z)"), "zoom_extents", lambda: mw.canvas.zoomToFullExtent()),
                (tr("Zoom fenêtre"), "zoom_window", mw._action_zoom_window),
                (tr("Zoom avant"), "zoom_in", mw._action_zoom_in),
                (tr("Zoom arrière"), "zoom_out", mw._action_zoom_out),
                (tr("Régénérer (RE)"), "redo", self._run("REGEN")),
            ],
        )
        p_nav.set_compact_menu(nav_menu)
        p_nav.set_flyout_menu(nav_menu)
        layout.addWidget(p_nav)
        panels.append(p_nav)
        layout.addWidget(self._separator(page))

        p_disp = self._make_panel(tr("Affichage"), page, category_icon="grid", compact_priority=60)
        self._add_large_button(p_disp.content_layout, tr("Nord\nen haut"), "north", mw._action_north)
        self._add_large_button(p_disp.content_layout, tr("Grille"), "grid", mw._toggle_grid, shortcut="F7")
        self._add_large_button(
            p_disp.content_layout,
            tr("Thème\nClair/Sombre"),
            "theme",
            mw._toggle_theme,
            help_text=tr("Bascule entre le thème AutoCAD 2025 Sombre et Clair"),
        )
        self._add_large_button(
            p_disp.content_layout, tr("Écran\npropre"), "clean_screen", mw._toggle_clean_screen, shortcut="Ctrl+0"
        )
        disp_menu = self._build_menu(
            p_disp,
            [
                (tr("Nord en haut"), "north", mw._action_north),
                (tr("Grille (F7)"), "grid", mw._toggle_grid),
                (tr("Thème Sombre / Clair"), "theme", mw._toggle_theme),
                (tr("Écran propre (Ctrl+0)"), "clean_screen", mw._toggle_clean_screen),
            ],
        )
        p_disp.set_compact_menu(disp_menu)
        p_disp.set_flyout_menu(disp_menu)
        layout.addWidget(p_disp)
        panels.append(p_disp)
        layout.addWidget(self._separator(page))

        p_docks = self._make_panel(tr("Palettes"), page, category_icon="properties", compact_priority=80)
        self._add_large_button(
            p_docks.content_layout, tr("Calques"), "layer_properties", mw._toggle_layers_dock, shortcut="Ctrl+L"
        )
        self._add_large_button(
            p_docks.content_layout, tr("Propriétés"), "properties", mw._toggle_properties_dock, shortcut="Ctrl+1"
        )
        self._add_large_button(
            p_docks.content_layout, tr("Ligne de\ncommande"), "cli", mw._toggle_cli_dock, shortcut="Ctrl+9"
        )
        docks_menu = self._build_menu(
            p_docks,
            [
                (tr("Palette Calques (Ctrl+L)"), "layer_properties", mw._toggle_layers_dock),
                (tr("Palette Propriétés (Ctrl+1)"), "properties", mw._toggle_properties_dock),
                (tr("Ligne de commande (Ctrl+9)"), "cli", mw._toggle_cli_dock),
            ],
        )
        p_docks.set_compact_menu(docks_menu)
        p_docks.set_flyout_menu(docks_menu)
        layout.addWidget(p_docks)
        panels.append(p_docks)

        layout.addStretch(1)
        return page, panels

    # ----- Sortie
    def _create_page_output(self) -> Tuple[QWidget, List[CadRibbonPanel]]:
        page, layout = self._new_page()
        mw = self.main_window
        panels: List[CadRibbonPanel] = []

        p_plot = self._make_panel(tr("Traçage & Impression"), page, category_icon="plot", compact_priority=50)
        self._add_large_button(
            p_plot.content_layout,
            tr("Tracer\nPDF"),
            "plot",
            mw._action_export_pdf,
            shortcut="Ctrl+P",
            help_text=tr("Exporte un plan PDF avec cartouche"),
        )
        self._add_large_button(
            p_plot.content_layout,
            tr("Mises en\npage"),
            "layout_manager",
            mw._action_layout_manager,
            help_text=tr("Gestionnaire de mises en page QGIS"),
        )
        col = self._column()
        self._add_small_button(col, tr("Cartouche ISO A3"), "layout_a3", mw._action_create_layout_a3)
        self._add_small_button(col, tr("Cartouche ISO A4"), "layout_a4", mw._action_create_layout_a4)
        col.addStretch(1)
        p_plot.content_layout.addLayout(col)
        plot_menu = self._build_menu(
            p_plot,
            [
                (tr("Tracer / Export PDF (Ctrl+P)"), "plot", mw._action_export_pdf),
                (tr("Mises en page"), "layout_manager", mw._action_layout_manager),
                (tr("Cartouche ISO A3"), "layout_a3", mw._action_create_layout_a3),
                (tr("Cartouche ISO A4"), "layout_a4", mw._action_create_layout_a4),
            ],
        )
        p_plot.set_compact_menu(plot_menu)
        p_plot.set_flyout_menu(plot_menu)
        layout.addWidget(p_plot)
        panels.append(p_plot)
        layout.addWidget(self._separator(page))

        p_exp = self._make_panel(tr("Exportation Vectorielle"), page, category_icon="dxf", compact_priority=75)
        self._add_large_button(p_exp.content_layout, tr("Export\nDXF"), "dxf", mw._action_export_dxf)
        self._add_large_button(p_exp.content_layout, tr("Export\nGeoPackage"), "gpkg", mw._action_export_cad_gpkg)
        exp_menu = self._build_menu(
            p_exp,
            [
                (tr("Export DXF"), "dxf", mw._action_export_dxf),
                (tr("Export GeoPackage"), "gpkg", mw._action_export_cad_gpkg),
            ],
        )
        p_exp.set_compact_menu(exp_menu)
        p_exp.set_flyout_menu(exp_menu)
        layout.addWidget(p_exp)
        panels.append(p_exp)

        layout.addStretch(1)
        return page, panels

    # ----- Outils CAO
    def _create_page_cad_tools(self) -> Tuple[QWidget, List[CadRibbonPanel]]:
        page, layout = self._new_page()
        mw = self.main_window
        panels: List[CadRibbonPanel] = []

        p_interop = self._make_panel(tr("Interopérabilité & SIG"), page, category_icon="gis_to_cad", compact_priority=40)
        self._add_large_button(
            p_interop.content_layout,
            tr("SIG\nvers CAO"),
            "gis_to_cad",
            mw._action_convert_gis_to_cad,
            help_text=tr("Ajoute schéma et symbologie CAO à la couche active"),
        )
        self._add_large_button(
            p_interop.content_layout,
            tr("Auto-Repères\nSIG"),
            "gis_leader",
            mw._action_generate_feature_leaders,
            help_text=tr("Génère des repères fléchés pour toutes les entités de la couche SIG"),
        )
        self._add_large_button(
            p_interop.content_layout,
            tr("Synchro\nCAO → SIG"),
            "sync_cad_gis",
            mw._action_sync_cad_gis,
            help_text=tr("Reporte les notes de repère CAO dans les couches SIG sources"),
        )
        col = self._column()
        self._add_small_button(col, tr("Vérification SCR"), "crs_check", mw._action_check_crs_heuristics)
        self._add_small_button(col, tr("Unités CAO / SCR"), "units", mw._action_units, command="UNITS")
        col.addStretch(1)
        p_interop.content_layout.addLayout(col)
        interop_menu = self._build_menu(
            p_interop,
            [
                (tr("Convertir SIG vers CAO"), "gis_to_cad", mw._action_convert_gis_to_cad),
                (tr("Auto-Repères SIG"), "gis_leader", mw._action_generate_feature_leaders),
                (tr("Synchroniser CAO → SIG"), "sync_cad_gis", mw._action_sync_cad_gis),
                (tr("Vérification SCR"), "crs_check", mw._action_check_crs_heuristics),
                (tr("Unités CAO / SCR (UNITS)"), "units", mw._action_units),
            ],
        )
        p_interop.set_compact_menu(interop_menu)
        p_interop.set_flyout_menu(interop_menu)
        layout.addWidget(p_interop)
        panels.append(p_interop)
        layout.addWidget(self._separator(page))

        p_clean = self._make_panel(tr("Nettoyage & Audit"), page, category_icon="overkill", compact_priority=65)
        self._add_large_button(
            p_clean.content_layout, tr("Supprimer\ndoublons"), "overkill", self._run("OVERKILL"), command="OVERKILL"
        )
        self._add_large_button(p_clean.content_layout, tr("Purger"), "purge", self._run("PURGE"), command="PURGE")
        col_c = self._column()
        self._add_small_button(col_c, tr("Options CAO"), "workspace_gear", self._run("OPTIONS"), command="OPTIONS")
        self._add_small_button(col_c, tr("Régénérer"), "redo", self._run("REGEN"), command="REGEN")
        col_c.addStretch(1)
        p_clean.content_layout.addLayout(col_c)
        clean_menu = self._build_menu(
            p_clean,
            [
                (tr("Supprimer doublons (OVERKILL)"), "overkill", self._run("OVERKILL")),
                (tr("Purger (PURGE)"), "purge", self._run("PURGE")),
                (tr("Options CAO (OPTIONS)"), "workspace_gear", self._run("OPTIONS")),
                (tr("Régénérer (REGEN)"), "redo", self._run("REGEN")),
            ],
        )
        p_clean.set_compact_menu(clean_menu)
        p_clean.set_flyout_menu(clean_menu)
        layout.addWidget(p_clean)
        panels.append(p_clean)
        layout.addWidget(self._separator(page))

        p_info = self._make_panel(tr("Aide & Conception"), page, category_icon="docs", compact_priority=85)
        self._add_large_button(p_info.content_layout, tr("Rapport de\nconception"), "docs", mw._action_show_docs)
        self._add_large_button(p_info.content_layout, tr("À propos"), "about", mw._action_show_about)
        info_menu = self._build_menu(
            p_info,
            [
                (tr("Rapport de conception"), "docs", mw._action_show_docs),
                (tr("À propos de QGIS CAD Suite"), "about", mw._action_show_about),
            ],
        )
        p_info.set_compact_menu(info_menu)
        p_info.set_flyout_menu(info_menu)
        layout.addWidget(p_info)
        panels.append(p_info)

        layout.addStretch(1)
        return page, panels

    # -------------------------------------------------------------
    # Button builders (with AutoCAD split-button chevron support)
    # -------------------------------------------------------------
    def _tooltip(self, text: str, command: str, shortcut: str, help_text: str) -> str:
        clean = text.replace("\n", " ").replace(" ▾", "").strip()
        return command_tooltip(clean, command=command, shortcut=shortcut, help_text=help_text)

    def _attach_split_menu(self, btn: QToolButton, menu_items: List[Tuple[str, str, Callable]]):
        menu = self._build_menu(btn, menu_items)
        btn.setMenu(menu)
        btn.setPopupMode(qenum(QToolButton, "ToolButtonPopupMode", "MenuButtonPopup"))

    def _add_large_button(
        self,
        layout,
        text: str,
        icon_name: str,
        callback: Callable,
        command: str = "",
        shortcut: str = "",
        help_text: str = "",
        menu_items: Optional[List] = None,
    ):
        btn = QToolButton(self)
        display_text = f"{text} ▾" if menu_items else text
        btn.setText(display_text)
        self._set_icon(btn, icon_name, self.large_icon)
        btn.setIconSize(QSize(self.large_icon, self.large_icon))
        btn.setToolButtonStyle(qenum(Qt, "ToolButtonStyle", "ToolButtonTextUnderIcon"))
        btn.setAutoRaise(True)
        btn.setFixedHeight(self.large_h)
        fm = btn.fontMetrics()
        text_w = max(_adv(fm, line) for line in display_text.split("\n")) + 14
        btn._ribbon_role = "large"
        btn._ribbon_text = display_text
        btn._ribbon_min_w = max(self.large_w, text_w, 48)
        btn.setMinimumWidth(btn._ribbon_min_w)
        btn.setSizePolicy(_policy("Minimum"), _policy("Fixed"))
        btn.setToolTip(self._tooltip(text, command, shortcut, help_text))
        btn.clicked.connect(callback)
        if menu_items:
            self._attach_split_menu(btn, menu_items)
        layout.addWidget(btn)
        return btn

    def _add_small_button(
        self,
        layout,
        text: str,
        icon_name: str,
        callback: Callable,
        command: str = "",
        shortcut: str = "",
        help_text: str = "",
        menu_items: Optional[List] = None,
    ):
        btn = QToolButton(self)
        display_text = f"{text} ▾" if menu_items else text
        btn.setText(display_text)
        self._set_icon(btn, icon_name, self.small_icon)
        btn.setIconSize(QSize(self.small_icon, self.small_icon))
        btn.setToolButtonStyle(qenum(Qt, "ToolButtonStyle", "ToolButtonTextBesideIcon"))
        btn.setAutoRaise(True)
        btn.setFixedHeight(self.small_h)
        btn.setSizePolicy(_policy("Minimum"), _policy("Fixed"))
        btn._ribbon_role = "small"
        btn._ribbon_text = display_text
        btn.setToolTip(self._tooltip(text, command, shortcut, help_text))
        btn.clicked.connect(callback)
        if menu_items:
            self._attach_split_menu(btn, menu_items)
        layout.addWidget(btn)
        return btn

    # -------------------------------------------------------------
    # Layer selector (native QGIS widget with default Layer 0 cue)
    # -------------------------------------------------------------
    def _make_layer_combo(self, parent):
        layer0_icon = self._layer0_icon()
        try:
            from qgis.gui import QgsMapLayerComboBox
            combo = QgsMapLayerComboBox(parent)
            try:
                from qgis.core import Qgis
                combo.setFilters(Qgis.LayerFilter.VectorLayer)
            except Exception:
                from qgis.core import QgsMapLayerProxyModel
                combo.setFilters(QgsMapLayerProxyModel.VectorLayer)
            try:
                combo.setAllowEmptyLayer(True, tr("0 (Calque défaut)"), layer0_icon)
            except Exception:
                combo.setAllowEmptyLayer(True)
            combo.setToolTip(tr("Couche cible du dessin (couche active du Studio)"))
            self._fit_combo_width(combo, [tr("0 (Calque défaut)")], 134, icon_w=16)
            combo.setFixedHeight(self.small_h)
            combo.setSizePolicy(_policy("Preferred"), _policy("Fixed"))
            combo.layerChanged.connect(self._on_layer_combo_changed)
            self._native_layer_combo = True
            return combo
        except Exception:
            combo = QComboBox(parent)
            self._fit_combo_width(combo, [tr("0 (Calque défaut)")], 134, icon_w=16)
            combo.setFixedHeight(self.small_h)
            combo.addItem(layer0_icon, tr("0 (Calque défaut)"), None)
            combo.currentIndexChanged.connect(self._on_layer_selection_changed)
            self._native_layer_combo = False
            return combo

    @staticmethod
    def _fit_combo_width(combo, texts, minimum: int, icon_w: Optional[int] = None, use_hint: bool = False):
        """Wide enough for its longest item (icon + text + arrow): never elided."""
        fm = combo.fontMetrics()
        if icon_w is None:
            icon_w = combo.iconSize().width()
        text_w = max([_adv(fm, t) for t in texts if t] or [0])
        need = text_w + icon_w + 56
        if use_hint:
            # Style-aware (QSS padding + arrow) width of the longest item
            need = max(need, combo.sizeHint().width())
        combo.setMinimumWidth(max(minimum, need))
        combo.setMaximumWidth(max(minimum, need) + 32)
        if not combo.isEditable() and not getattr(combo, "_ribbon_elider", None):
            combo._ribbon_elider = _ComboElider(combo)
            combo.installEventFilter(combo._ribbon_elider)

    def _layer0_icon(self) -> QIcon:
        """Colour swatch of layer "0" (ACI 7: white on Dark, black on Light)."""
        t = _theme_tokens(bool(self._icons_dark()))
        pm = QPixmap(16, 16)
        pm.fill(QColor(0, 0, 0, 0))
        p = QPainter(pm)
        p.setPen(QPen(QColor(t["border"]), 1))
        p.setBrush(QColor(t["text"]))
        p.drawRect(2, 2, 11, 11)
        p.end()
        return QIcon(pm)

    def _refresh_layer_placeholder_icon(self):
        if not hasattr(self, "combo_layers"):
            return
        try:
            ic = self._layer0_icon()
            if getattr(self, "_native_layer_combo", False):
                self.combo_layers.setAllowEmptyLayer(True, tr("0 (Calque défaut)"), ic)
            elif self.combo_layers.count() > 0 and self.combo_layers.itemData(0) is None:
                self.combo_layers.setItemIcon(0, ic)
        except Exception:
            pass

    def update_layers_list(self):
        """Refresh the layer selector (native combo follows the project itself)."""
        if getattr(self, "_native_layer_combo", False):
            return
        self.combo_layers.blockSignals(True)
        self.combo_layers.clear()
        added = 0
        for layer in QgsProject.instance().mapLayers().values():
            if isinstance(layer, QgsVectorLayer):
                self.combo_layers.addItem(layer.name(), layer.id())
                added += 1
        if added == 0:
            ic = self._layer0_icon()
            self.combo_layers.addItem(ic, tr("0 (Calque défaut)"), None)
        self.combo_layers.blockSignals(False)

    def set_current_layer(self, layer):
        """Reflect the studio's active layer without re-emitting."""
        if not getattr(self, "_native_layer_combo", False):
            return
        self.combo_layers.blockSignals(True)
        try:
            self.combo_layers.setLayer(layer if isinstance(layer, QgsVectorLayer) else None)
        finally:
            self.combo_layers.blockSignals(False)

    def _activate_layer(self, layer):
        mw = self.main_window
        if layer is None:
            return
        if hasattr(mw, "set_active_layer"):
            mw.set_active_layer(layer)
        elif getattr(mw, "iface", None):
            mw.iface.setActiveLayer(layer)

    def _on_layer_combo_changed(self, layer):
        self._activate_layer(layer)

    def _on_layer_selection_changed(self, index: int):
        if getattr(self, "_native_layer_combo", False):
            self._activate_layer(self.combo_layers.currentLayer())
            return
        layer_id = self.combo_layers.itemData(index)
        if layer_id:
            self._activate_layer(QgsProject.instance().mapLayer(layer_id))

    def _make_layer_current(self):
        self._on_layer_selection_changed(self.combo_layers.currentIndex())

    def _on_search_activated(self, index: int):
        name = self.combo_search.itemData(index) if index >= 0 else None
        text = name or self.combo_search.currentText()
        cmd = str(text).split("(")[0].split("—")[0].strip().split(" ")[0].upper()
        if cmd:
            self.main_window._execute_cad_command(cmd)
        self.combo_search.setCurrentIndex(-1)
        self.combo_search.clearEditText()

    def _on_workspace_changed(self, index: int):
        if index in (0, 1, 2):
            self._switch_tab(index)

    # -------------------------------------------------------------
    # ByLayer property combos (theme-adaptive swatches)
    # -------------------------------------------------------------
    _COLORS = [
        ("ByLayer", tr("DuCalque"), None),
        ("#ff0000", tr("Rouge (1)"), "#ff0000"),
        ("#ffff00", tr("Jaune (2)"), "#ffff00"),
        ("#00ff00", tr("Vert (3)"), "#00ff00"),
        ("#00ffff", tr("Cyan (4)"), "#00ffff"),
        ("#0000ff", tr("Bleu (5)"), "#0000ff"),
        ("#ff00ff", tr("Magenta (6)"), "#ff00ff"),
        ("#ffffff", tr("Blanc / Noir (7)"), "#ffffff"),
    ]
    _WEIGHTS = [0.0, 0.05, 0.15, 0.25, 0.35, 0.50, 0.70]
    _LTYPES = [
        ("ByLayer", tr("DuCalque"), None),
        ("Continuous", tr("Continu"), []),
        ("Dashed", tr("Interrompu"), [6, 3]),
        ("Center", tr("Axe (Center)"), [8, 2, 2, 2]),
        ("Hidden", tr("Caché (Hidden)"), [3, 3]),
    ]

    def _swatch(self, kind: str, value) -> QIcon:
        pm = QPixmap(26, 13)
        pm.fill(QColor(0, 0, 0, 0))
        p = QPainter(pm)
        p.setRenderHint(
            QPainter.RenderHint.Antialiasing if hasattr(QPainter, "RenderHint") else QPainter.Antialiasing
        )
        t = _theme_tokens(bool(self._icons_dark()))
        fg = QColor(t["text"])
        border_col = QColor(t["border"])
        if kind == "color":
            if value is None:
                p.setPen(QPen(fg, 1))
                p.drawRect(1, 1, 23, 10)
                p.drawLine(1, 11, 24, 1)
            else:
                p.setPen(QPen(border_col, 1))
                p.setBrush(QColor(value))
                p.drawRect(1, 1, 23, 10)
        elif kind == "weight":
            pen = QPen(fg, max(1.0, float(value) * 7.5 if value else 1.0))
            if not value:
                pen.setStyle(qenum(Qt, "PenStyle", "DotLine"))
            p.setPen(pen)
            p.drawLine(2, 6, 24, 6)
        elif kind == "ltype":
            pen = QPen(fg, 1.5)
            if value is None:
                pen.setStyle(qenum(Qt, "PenStyle", "DotLine"))
            elif value:
                pen.setDashPattern([float(v) for v in value])
            p.setPen(pen)
            p.drawLine(2, 6, 24, 6)
        p.end()
        return QIcon(pm)

    def _fill_property_combos(self):
        for cb in (self.combo_color, self.combo_weight, self.combo_ltype):
            cb.blockSignals(True)
            cb.clear()
        for _val, label, col in self._COLORS:
            self.combo_color.addItem(self._swatch("color", col), label)
        for w in self._WEIGHTS:
            self.combo_weight.addItem(
                self._swatch("weight", w), tr("DuCalque") if w == 0 else f"{w:.2f} mm"
            )
        for _val, label, dash in self._LTYPES:
            self.combo_ltype.addItem(self._swatch("ltype", dash), label)
        for cb in (self.combo_color, self.combo_weight, self.combo_ltype):
            cb.setIconSize(QSize(26, 13))
            cb.blockSignals(False)

    def _refresh_property_icons(self):
        for i, (_val, _label, col) in enumerate(self._COLORS):
            if i < self.combo_color.count():
                self.combo_color.setItemIcon(i, self._swatch("color", col))
        for i, w in enumerate(self._WEIGHTS):
            if i < self.combo_weight.count():
                self.combo_weight.setItemIcon(i, self._swatch("weight", w))
        for i, (_val, _label, dash) in enumerate(self._LTYPES):
            if i < self.combo_ltype.count():
                self.combo_ltype.setItemIcon(i, self._swatch("ltype", dash))

    def _apply_to_selection(self, field: str, value, label: str):
        layer = self.main_window.canvas.currentLayer()
        changed = 0
        if isinstance(layer, QgsVectorLayer) and layer.isEditable():
            f_idx = layer.fields().indexFromName(field)
            if f_idx >= 0 and layer.selectedFeatureCount():
                layer.beginEditCommand(tr("Propriété {0}").format(field))
                for fid in layer.selectedFeatureIds():
                    if layer.changeAttributeValue(fid, f_idx, value):
                        changed += 1
                layer.endEditCommand()
                layer.triggerRepaint()
        if hasattr(self.main_window, "floating_cli"):
            msg = tr("{0} : {1}").format(label, value)
            if changed:
                msg += tr(" ({0} entité(s) modifiée(s))").format(changed)
            self.main_window.floating_cli.append_log(msg)

    def _on_bylayer_color_changed(self, index: int):
        col = self._COLORS[index][0] if 0 <= index < len(self._COLORS) else "ByLayer"
        self._apply_to_selection("Color", col, tr("Couleur courante / sélection"))

    def _on_bylayer_weight_changed(self, index: int):
        w = self._WEIGHTS[index] if 0 <= index < len(self._WEIGHTS) else 0.25
        self._apply_to_selection("Lineweight", w, tr("Épaisseur de ligne (mm)"))

    def _on_bylayer_ltype_changed(self, index: int):
        lt = self._LTYPES[index][0] if 0 <= index < len(self._LTYPES) else "Continuous"
        self._apply_to_selection("Linetype", lt, tr("Type de ligne"))
