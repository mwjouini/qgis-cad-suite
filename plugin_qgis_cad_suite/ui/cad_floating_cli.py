# -*- coding: utf-8 -*-
"""
Floating command line for the QGIS CAD Suite studio (AutoCAD 2025 style).

- Translucent rounded bar overlaying the bottom of the map canvas, styled for
  both AutoCAD 2025 Dark and clean Light themes.
- Autocomplete of every registered command *and* alias with command icons,
  one-line descriptions, exact-match priority, and optional mid-string search.
- Persistent history (Up / Down), Enter on an empty line repeats the last
  command, Space submits like Enter when no free-text is expected, Tab accepts
  top autocomplete suggestion.
- Prompts are shown AutoCAD-style ("Specify next point or [Close/Undo]:") and
  bracketed options become clickable pills.
- Expandable inline history drawer (chevron) + dedicated F2 Text Window dialog.
- Right-click context menu with Recent Commands, active options, and clipboard.
"""

import html
import re
from typing import List, Optional, Tuple

from ..compat import (
    QApplication,
    QColor,
    QCompleter,
    QDialog,
    QFont,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPainter,
    QPlainTextEdit,
    QPoint,
    QPushButton,
    QSize,
    QStandardItem,
    QStandardItemModel,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
    Qt,
    QtCore,
    QtGui,
    QtWidgets,
    fixed_font,
    is_deleted,
    pyqtSignal,
    qenum,
    tr,
)
from .cad_icons import CadIconFactory

_HISTORY_KEY = "qgis_cad_suite/cli_history"
_HISTORY_MAX = 60
_LOG_MAX = 2000
_USER_ROLE = qenum(Qt, "ItemDataRole", "UserRole")
_TOOLTIP_ROLE = qenum(Qt, "ItemDataRole", "ToolTipRole")

# Extra keywords handled by the plugin itself (not registered commands)
_BUILTIN_KEYWORDS = [
    ("HELP", "Liste des commandes et alias", ["?"]),
    ("CLEAR", "Effacer l'historique de la ligne de commande", ["CLS"]),
    ("PROPERTIES", "Afficher / masquer la palette Propriétés", ["PR", "MO"]),
    ("STUDIO", "Ouvrir l'espace de travail CAD Studio", ["CAD", "WORKSPACE"]),
]

_registry_cache = None


def _registry():
    global _registry_cache
    if _registry_cache is None:
        try:
            from ..commands.registry import CommandRegistry
            _registry_cache = CommandRegistry()
        except Exception:
            _registry_cache = False
    return _registry_cache or None


def command_icon_name(cmd_name: str) -> str:
    """CadIconFactory icon key for a command name (single source of truth: cad_icons)."""
    fn = getattr(CadIconFactory, "icon_key_for_command", None)
    if callable(fn):
        try:
            return fn(cmd_name) or "cli"
        except Exception:
            pass
    return "cli"


def command_catalog() -> List[Tuple[str, str, List[str]]]:
    """[(NAME, description, [aliases...]), ...] for every known command."""
    out = []
    seen = set()
    reg = _registry()
    if reg is not None:
        commands = getattr(reg, "_commands", {}) or {}
        aliases = reg.get_all_aliases() if hasattr(reg, "get_all_aliases") else {}
        for name in sorted(commands):
            cls = commands[name]
            desc = getattr(cls, "DESCRIPTION", "") or ""
            al = sorted({a for a, target in aliases.items() if target == name and a != name}, key=len)
            out.append((name, desc, al))
            seen.add(name.upper())
    for name, desc, al in _BUILTIN_KEYWORDS:
        if name.upper() not in seen:
            out.append((name, tr(desc), al))
    return out


def command_help(name: str) -> Tuple[str, List[str]]:
    """(description, aliases) for a command name or alias ("" / [] if unknown)."""
    reg = _registry()
    if reg is None:
        return "", []
    key = (name or "").strip().upper()
    aliases = reg.get_all_aliases() if hasattr(reg, "get_all_aliases") else {}
    canonical = aliases.get(key, key)
    cls = getattr(reg, "_commands", {}).get(canonical)
    if cls is None:
        return "", []
    al = sorted({a for a, t in aliases.items() if t == canonical and a != canonical}, key=len)
    return getattr(cls, "DESCRIPTION", "") or "", al


def _theme_tokens(dark: bool) -> dict:
    """
    AutoCAD 2025 Dark / Light tokens for the CLI widgets, straight from
    ``cad_theme`` (the base token set fills any key a newer/older theme lacks).
    """
    from . import cad_theme
    merged = dict(cad_theme.CAD_DARK_TOKENS if dark else cad_theme.CAD_LIGHT_TOKENS)
    try:
        merged.update({k: v for k, v in cad_theme.tokens(cad_dark=bool(dark)).items() if v is not None})
    except Exception:
        pass
    return merged


def _popup_qss(t: dict) -> str:
    """Popup stylesheet (QCompleter list, F2 window) built from theme tokens."""
    from . import cad_theme
    try:
        return cad_theme.popup_stylesheet(t)
    except Exception:
        return (
            f"QAbstractItemView {{ background: {t['panel']}; color: {t['text']};"
            f" border: 1px solid {t['border_strong']}; selection-background-color: {t['accent']};"
            f" selection-color: {t['accent_text']}; outline: none; }}"
        )


_KW_ROLE = _USER_ROLE                  # bare keyword (completion role)
_TARGET_ROLE = _USER_ROLE + 1          # canonical command for an alias ("" for a command)
_DESC_ROLE = _USER_ROLE + 2            # one-line description
_DARK_ROLE = _USER_ROLE + 3            # theme flag used by the delegate


class _CompleterDelegate(QtWidgets.QStyledItemDelegate):
    """
    Popup row: ``[icon] ALIAS → COMMAND  description`` with the keyword in
    bold, the target in accent colour and the description muted (22 px rows).
    """

    ROW_H = 22

    def __init__(self, parent=None, dark: bool = True):
        super().__init__(parent)
        self.dark = bool(dark)

    def sizeHint(self, option, index):
        sz = super().sizeHint(option, index)
        return QSize(sz.width(), self.ROW_H)

    def paint(self, painter, option, index):
        t = _theme_tokens(self.dark)
        state = option.state
        selected = bool(state & qenum(QtWidgets.QStyle, "StateFlag", "State_Selected"))
        hovered = bool(state & qenum(QtWidgets.QStyle, "StateFlag", "State_MouseOver"))
        rect = option.rect
        painter.save()
        if selected:
            painter.fillRect(rect, QColor(t["accent"]))
        elif hovered:
            painter.fillRect(rect, QColor(t["hover"]))
        x = rect.x() + 6
        icon = index.data(qenum(Qt, "ItemDataRole", "DecorationRole"))
        if icon is not None and hasattr(icon, "paint") and not icon.isNull():
            icon.paint(painter, QtCore.QRect(x, rect.y() + (rect.height() - 14) // 2, 14, 14))
        x += 20
        kw = str(index.data(_KW_ROLE) or "")
        target = str(index.data(_TARGET_ROLE) or "")
        desc = str(index.data(_DESC_ROLE) or "")
        base_font = QFont(option.font)
        bold = QFont(base_font)
        bold.setBold(True)
        fg = QColor(t["accent_text"] if selected else t["text"])
        acc = QColor(t["accent_text"] if selected else t["cli_keyword"])
        dim = QColor(t["accent_text"] if selected else t["dim"])
        right = rect.right() - 6
        cy = rect.y()
        h = rect.height()
        align = qenum(Qt, "AlignmentFlag", "AlignVCenter") | qenum(Qt, "AlignmentFlag", "AlignLeft")

        def _draw(text, font, color, min_w=0):
            nonlocal x
            if not text or x >= right:
                return
            painter.setFont(font)
            painter.setPen(color)
            fm = QtGui.QFontMetrics(font)
            avail = right - x
            shown = fm.elidedText(text, qenum(Qt, "TextElideMode", "ElideRight"), avail)
            painter.drawText(QtCore.QRect(x, cy, avail, h), align, shown)
            x += max(min_w, fm.horizontalAdvance(shown))

        _draw(kw, bold, fg, min_w=QtGui.QFontMetrics(bold).horizontalAdvance("MMMMMM"))
        if target:
            _draw("  →  ", base_font, dim)
            _draw(target, bold, acc)
        if desc:
            _draw("   " + desc, base_font, dim)
        painter.restore()


def _refresh_completer_icons(completer: QCompleter, dark: bool):
    """Re-render the command icons of a completer model for the active theme."""
    model = completer.model()
    if not isinstance(model, QStandardItemModel):
        return
    if model.property("cad_dark") is not None and bool(model.property("cad_dark")) == bool(dark):
        return
    cache = {}
    for row in range(model.rowCount()):
        item = model.item(row)
        if item is None:
            continue
        name = str(item.data(_TARGET_ROLE) or item.data(_KW_ROLE) or "")
        iname = command_icon_name(name)
        if iname not in cache:
            try:
                cache[iname] = CadIconFactory.get_icon(iname, 16, dark=dark)
            except Exception:
                cache[iname] = None
        if cache[iname] is not None:
            item.setIcon(cache[iname])
    model.setProperty("cad_dark", bool(dark))


def style_completer_popup(completer: Optional[QCompleter], dark: bool = True):
    """Theme a QCompleter popup (AutoCAD 2025 Dark / Light) from cad_theme tokens."""
    if completer is None:
        return
    popup = completer.popup()
    if popup is None:
        return
    t = _theme_tokens(dark)
    popup.setObjectName("CliCompleterPopup")
    popup.setFont(fixed_font(-0.5))
    popup.setMinimumWidth(400)
    try:
        popup.setIconSize(QSize(14, 14))
        popup.setUniformItemSizes(True)
        popup.setMouseTracking(True)
    except Exception:
        pass
    # Keep a strong Python reference on the completer: a delegate only owned by
    # C++ loses its Python paint() override (sip wrapper gets collected).
    delegate = getattr(completer, "_cad_delegate", None)
    if isinstance(delegate, _CompleterDelegate) and not is_deleted(delegate):
        delegate.dark = bool(dark)
    else:
        delegate = _CompleterDelegate(popup, dark=dark)
        completer._cad_delegate = delegate
    if popup.itemDelegate() is not delegate:
        popup.setItemDelegate(delegate)
    popup.viewport().update()
    _refresh_completer_icons(completer, dark)
    try:
        from .cad_theme import completer_popup_qss
        popup.setStyleSheet(completer_popup_qss(t))
    except Exception:
        popup.setStyleSheet(_popup_qss(t))


def build_command_completer(parent, dark: bool = True, mid_string: bool = False) -> QCompleter:
    """
    QCompleter over commands and aliases. Matching / insertion use the bare
    keyword (UserRole) while the popup shows "[icon] KEYWORD -> TARGET · desc".
    """
    model = QStandardItemModel(parent)
    icon_cache = {}

    def _get_icon(cmd_name: str):
        iname = command_icon_name(cmd_name)
        if iname not in icon_cache:
            try:
                icon_cache[iname] = CadIconFactory.get_icon(iname, 16, dark=dark)
            except Exception:
                icon_cache[iname] = None
        return icon_cache[iname]

    for name, desc, aliases in command_catalog():
        ic = _get_icon(name)
        entries = [(name, None)] + [(a, name) for a in aliases]
        for kw, target in entries:
            if target:
                label = f"{kw:<6} → {target}"
            else:
                alias_hint = f" ({', '.join(aliases[:2])})" if aliases else ""
                label = f"{kw}{alias_hint}"
            if desc:
                label += f"  ·  {desc}"
            item = QStandardItem(label)
            if ic is not None and not ic.isNull():
                item.setIcon(ic)
            item.setData(kw, _KW_ROLE)
            item.setData(target or "", _TARGET_ROLE)
            item.setData(desc or "", _DESC_ROLE)
            tip = f"<b>{target or name}</b>"
            if aliases:
                tip += f" ({', '.join(aliases)})"
            if desc:
                tip += f"<br>{desc}"
            item.setData(tip, _TOOLTIP_ROLE)
            item.setEditable(False)
            model.appendRow(item)

    model.setProperty("cad_dark", bool(dark))
    completer = QCompleter(parent)
    completer.setModel(model)
    completer.setCompletionRole(_USER_ROLE)
    completer.setCaseSensitivity(qenum(Qt, "CaseSensitivity", "CaseInsensitive"))
    try:
        flag = "MatchContains" if mid_string else "MatchStartsWith"
        completer.setFilterMode(qenum(Qt, "MatchFlag", flag))
    except Exception:
        pass
    completer.setMaxVisibleItems(10)
    try:
        completer.setModelSorting(qenum(QCompleter, "ModelSorting", "UnsortedModel"))
    except Exception:
        pass
    style_completer_popup(completer, dark=dark)
    return completer


_OPT_RE = re.compile(r"\[([^\[\]]+)\]")


def split_prompt(text: str) -> Tuple[str, List[str]]:
    """
    Normalise a command prompt and extract its keyword options.
    "Specify next point or [Close/Undo]: [Close / Undo]" ->
        ("Specify next point or [Close/Undo]:", ["Close", "Undo"])
    """
    text = (text or "").strip()
    options: List[str] = []
    for grp in _OPT_RE.findall(text):
        for opt in re.split(r"\s*/\s*", grp):
            opt = opt.strip()
            if not opt or "=" in opt or len(opt) > 24:
                continue
            if opt.lower() not in [o.lower() for o in options]:
                options.append(opt)
    # Drop a trailing " [A / B]" duplicate appended to a prompt that already
    # contains those options earlier.
    m = re.search(r"\s*\[([^\[\]]+)\]\s*$", text)
    if m and _OPT_RE.findall(text[: m.start()]):
        text = text[: m.start()].rstrip()
    elif m and not text[: m.start()].rstrip().endswith(":"):
        pass
    elif m:
        # "Prompt: [A / B]" -> "Prompt [A/B]:"
        base = text[: m.start()].rstrip().rstrip(":").rstrip()
        text = f"{base} [{'/'.join(o.strip() for o in m.group(1).split('/'))}]:"
    return text, options


def load_history() -> List[str]:
    try:
        from qgis.core import QgsSettings
        val = QgsSettings().value(_HISTORY_KEY, [])
        if isinstance(val, str):
            val = [val] if val else []
        return [str(v) for v in (val or [])][-_HISTORY_MAX:]
    except Exception:
        return []


def save_history(history: List[str]):
    try:
        from qgis.core import QgsSettings
        QgsSettings().setValue(_HISTORY_KEY, list(history[-_HISTORY_MAX:]))
    except Exception:
        pass


def _exec_menu(menu: QMenu, global_pos: QPoint):
    if hasattr(menu, "exec"):
        return menu.exec(global_pos)
    return menu.exec_(global_pos)


class CadHistoryWindow(QDialog):
    """Authentic AutoCAD F2 expandable Text Window for full command history."""

    cleared = pyqtSignal()

    def __init__(self, parent=None, dark: bool = True):
        super().__init__(parent)
        self.setObjectName("CadF2HistoryWindow")
        self.setWindowTitle(tr("Fenêtre de texte AutoCAD (F2)"))
        self.resize(680, 420)
        self._all_lines: List[str] = []
        self._dark = dark

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.filter_edit = QLineEdit(self)
        self.filter_edit.setPlaceholderText(tr("Filtrer l'historique des commandes…"))
        self.filter_edit.textChanged.connect(self._apply_filter)
        top.addWidget(self.filter_edit, 1)

        self.btn_copy = QPushButton(tr("Copier tout"), self)
        self.btn_copy.clicked.connect(self._copy_all)
        top.addWidget(self.btn_copy)

        self.btn_clear = QPushButton(tr("Effacer"), self)
        self.btn_clear.clicked.connect(self._on_clear)
        top.addWidget(self.btn_clear)

        self.btn_close = QPushButton(tr("Fermer (F2)"), self)
        self.btn_close.clicked.connect(self.hide)
        top.addWidget(self.btn_close)
        layout.addLayout(top)

        self.text_view = QPlainTextEdit(self)
        self.text_view.setObjectName("CliF2History")
        self.text_view.setReadOnly(True)
        self.text_view.setFont(fixed_font())
        self.text_view.setMaximumBlockCount(_LOG_MAX)
        layout.addWidget(self.text_view, 1)

        self.apply_theme(dark)

    def apply_theme(self, dark: bool = True):
        self._dark = bool(dark)
        t = _theme_tokens(self._dark)
        self.setStyleSheet(
            _popup_qss(t)
            + f"QDialog#CadF2HistoryWindow {{ background: {t['window']}; color: {t['text']}; }}"
            f"QDialog#CadF2HistoryWindow QLineEdit {{ background: {t['input_bg']}; color: {t['text']};"
            f" border: 1px solid {t['border']}; border-radius: 2px; padding: 4px 6px; }}"
            f"QDialog#CadF2HistoryWindow QLineEdit:focus {{ border-color: {t['accent']}; }}"
            f"QDialog#CadF2HistoryWindow QPlainTextEdit {{ background: {t['input_bg']}; color: {t['text']};"
            f" border: 1px solid {t['border']}; padding: 6px; selection-background-color: {t['accent']};"
            f" selection-color: {t['accent_text']}; }}"
            f"QDialog#CadF2HistoryWindow QPushButton {{ background: {t['panel']}; color: {t['text']};"
            f" border: 1px solid {t['border']}; border-radius: 2px; padding: 4px 10px; }}"
            f"QDialog#CadF2HistoryWindow QPushButton:hover {{ background: {t['hover']}; border-color: {t['accent']}; }}"
        )

    def set_lines(self, lines: List[str]):
        self._all_lines = list(lines[-_LOG_MAX:])
        self._apply_filter(self.filter_edit.text())

    def append_line(self, line: str):
        self._all_lines.append(line)
        if len(self._all_lines) > _LOG_MAX:
            self._all_lines = self._all_lines[-_LOG_MAX:]
        q = self.filter_edit.text().strip().lower()
        if not q or q in line.lower():
            self.text_view.appendPlainText(line)
            sb = self.text_view.verticalScrollBar()
            if sb is not None:
                sb.setValue(sb.maximum())

    def _apply_filter(self, query: str):
        q = (query or "").strip().lower()
        if q:
            filtered = [ln for ln in self._all_lines if q in ln.lower()]
        else:
            filtered = self._all_lines
        self.text_view.setPlainText("\n".join(filtered))
        sb = self.text_view.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def _copy_all(self):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.text_view.toPlainText())

    def _on_clear(self):
        self._all_lines = []
        self.text_view.clear()
        self.cleared.emit()

    def keyPressEvent(self, event):
        key = event.key()
        if key in (qenum(Qt, "Key", "Key_F2"), qenum(Qt, "Key", "Key_Escape")):
            self.hide()
            event.accept()
            return
        super().keyPressEvent(event)


class CadCommandInput(QLineEdit):
    """
    Command input with AutoCAD key handling:
    Up/Down history, Esc cancel, F2 history window, Tab autocomplete accept,
    Space submits when the line holds a keyword.
    """

    history_requested = pyqtSignal(int)
    cancel_requested = pyqtSignal()
    f2_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.free_text_expected = False

    def _popup_visible(self) -> bool:
        comp = self.completer()
        return bool(comp and comp.popup() and comp.popup().isVisible())

    def keyPressEvent(self, event):
        key = event.key()
        K = lambda n: qenum(Qt, "Key", n)  # noqa: E731
        if key == K("Key_F2"):
            self.f2_requested.emit()
            event.accept()
            return
        if key == K("Key_Escape"):
            if self._popup_visible():
                self.completer().popup().hide()
            else:
                self.clear()
                self.cancel_requested.emit()
            event.accept()
            return
        if key == K("Key_Tab") and self._popup_visible():
            comp = self.completer()
            popup = comp.popup()
            idx = popup.currentIndex()
            if not idx.isValid() and comp.completionModel().rowCount() > 0:
                idx = comp.completionModel().index(0, 0)
            if idx.isValid():
                kw = str(idx.data(_KW_ROLE) or comp.currentCompletion() or "")
                if kw:
                    self.setText(kw)
            popup.hide()
            event.accept()
            return
        if key in (K("Key_Up"), K("Key_Down")) and not self._popup_visible():
            self.history_requested.emit(-1 if key == K("Key_Up") else 1)
            event.accept()
            return
        if key == K("Key_Space") and not self.free_text_expected and not self._popup_visible():
            # AutoCAD: space == Enter while typing keywords / coordinates
            if " " not in self.text():
                self.returnPressed.emit()
                event.accept()
                return
        super().keyPressEvent(event)


class _CliDragGrip(QLabel):
    """Draggable AutoCAD command-bar grip handle (double-click to re-center)."""

    recenter_requested = pyqtSignal()

    def __init__(self, owner: QWidget):
        super().__init__("⋮", owner)
        self._owner = owner
        self._drag_origin: Optional[QPoint] = None
        self._widget_origin: Optional[QPoint] = None
        self.setObjectName("CliGrip")
        self.setFixedWidth(12)
        self.setAlignment(qenum(Qt, "AlignmentFlag", "AlignCenter"))
        try:
            self.setCursor(qenum(Qt, "CursorShape", "SizeAllCursor"))
        except Exception:
            pass
        self.setToolTip(tr("Glisser pour déplacer la barre de commande · Double-clic pour recentrer (Ctrl+9)"))

    def mousePressEvent(self, event):
        if event.button() == qenum(Qt, "MouseButton", "LeftButton"):
            gpos = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
            self._drag_origin = gpos
            self._widget_origin = self._owner.pos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None and self._widget_origin is not None:
            gpos = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
            delta = gpos - self._drag_origin
            target = self._widget_origin + delta
            parent = self._owner.parentWidget()
            if parent is not None:
                max_x = max(8, parent.width() - self._owner.width() - 8)
                max_y = max(8, parent.height() - self._owner.height() - 8)
                target.setX(max(8, min(max_x, target.x())))
                target.setY(max(8, min(max_y, target.y())))
            self._owner.move(target)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_origin = None
        self._widget_origin = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.recenter_requested.emit()
        event.accept()


class _OptionPillButton(QToolButton):
    """AutoCAD 2025 clickable [Option] pill with underlined accent hotkey letter."""

    def __init__(self, option_text: str, dark: bool = True, parent=None):
        super().__init__(parent)
        self.setObjectName("CliOption")
        self._option_text = option_text
        self._dark = dark
        self._hovered = False
        self.setText(option_text)
        self.setFixedHeight(18)
        try:
            self.setCursor(qenum(Qt, "CursorShape", "PointingHandCursor"))
        except Exception:
            pass
        f = QFont("Segoe UI", 8)
        f.setBold(True)
        self.setFont(f)
        # Find uppercase hotkey index (default first letter)
        self._hotkey_idx = 0
        for i, ch in enumerate(option_text):
            if ch.isupper():
                self._hotkey_idx = i
                break
        self._apply_qss()
        self._update_width()

    def set_dark(self, dark: bool):
        self._dark = bool(dark)
        self._apply_qss()
        self.update()

    def _apply_qss(self):
        t = _theme_tokens(self._dark)
        try:
            from .cad_theme import pill_button_qss
            self.setStyleSheet(pill_button_qss(t, False, "QToolButton#CliOption"))
        except Exception:
            self.setStyleSheet("")

    def _update_width(self):
        fm = self.fontMetrics()
        w = fm.horizontalAdvance(f"[{self._option_text}]") + 10
        self.setFixedWidth(max(30, w))

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        t = _theme_tokens(self._dark)
        p = QPainter(self)
        try:
            p.setRenderHint(qenum(QPainter, "RenderHint", "Antialiasing"))
        except Exception:
            pass
        # Box (bg / border / hover) comes from cad_theme.pill_button_qss via the style.
        opt = QtWidgets.QStyleOptionToolButton()
        self.initStyleOption(opt)
        opt.text = ""
        opt.icon = QtGui.QIcon()
        self.style().drawComplexControl(qenum(QtWidgets.QStyle, "ComplexControl", "CC_ToolButton"), opt, p, self)

        txt = self._option_text
        hi = self._hotkey_idx
        pre = "[" + txt[:hi]
        hot = txt[hi : hi + 1]
        post = txt[hi + 1 :] + "]"

        base_font = self.font()
        under_font = QFont(base_font)
        under_font.setUnderline(True)

        p.setFont(base_font)
        fm = p.fontMetrics()
        total_w = fm.horizontalAdvance(pre + hot + post)
        x = (self.width() - total_w) // 2
        y = (self.height() + fm.ascent() - fm.descent()) // 2

        fg_main = QColor(t["accent_text"]) if self._hovered else QColor(t["cli_keyword"])
        fg_hot = QColor(t["accent_text"]) if self._hovered else QColor(t["cli_keyword"])

        p.setPen(fg_main)
        p.drawText(x, y, pre)
        x += fm.horizontalAdvance(pre)

        p.setFont(under_font)
        p.setPen(fg_hot)
        p.drawText(x, y, hot)
        x += fm.horizontalAdvance(hot)

        p.setFont(base_font)
        p.setPen(fg_main)
        p.drawText(x, y, post)
        p.end()


def _cli_font(role: str = "cli", bold: bool = False, delta: float = 0.0):
    """Theme monospace font (Consolas 9.5pt for the CLI), system mono fallback."""
    try:
        from .cad_theme import mono_font
        f = mono_font(role)
        if delta:
            f.setPointSizeF(max(6.0, f.pointSizeF() + delta))
    except Exception:
        f = fixed_font(delta)
    if bold:
        f.setBold(True)
    return f


def _log_kind(text: str) -> str:
    """Semantic kind of a log line: cancel | error | info."""
    if text.startswith("*") and text.endswith("*"):
        return "cancel"
    low = text.lower()
    if any(tok in low for tok in ("erreur", "error", "inconnue", "unknown", "invalide", "invalid")):
        return "error"
    return "info"


class CadFloatingCommandLine(QFrame):
    """Floating AutoCAD 2025 style command line with history, autocomplete, F2 window and options."""

    command_submitted = pyqtSignal(str)
    command_canceled = pyqtSignal()
    prompt_changed = pyqtSignal(str)
    history_toggled = pyqtSignal(bool)

    DEFAULT_PROMPT = "Commande :"
    PLACEHOLDER = "Tapez une commande (L, PL, C, O, TR...)"
    PLACEHOLDER_SHORT = "L, PL, C, O, TR..."
    DRAWER_HEIGHT = 220
    MIN_WIDTH = 520
    MAX_WIDTH = 760
    _BTN = 18
    _RENDER_MAX = 400

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("CadFloatingCommandLine")
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_StyledBackground"), True)
        self.history: List[str] = load_history()
        self.history_index: int = len(self.history)
        self.busy = False
        self._cad_dark = True
        self._mid_string = False
        self._collapsed_lines = 2
        self._history_expanded = False
        self._current_options: List[str] = []
        self._option_buttons: List[QToolButton] = []
        self._log_lines: List[str] = []
        self._log_entries: List[Tuple[str, str]] = []
        self._last_log: Optional[str] = None
        self._f2_window: Optional[CadHistoryWindow] = None
        self._prompt_full = tr(self.DEFAULT_PROMPT)
        self._prompt_display = self._prompt_full
        mono = _cli_font()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 3, 6, 4)
        layout.setSpacing(2)

        # 1. Translucent history log (2 lines by default, F2 / chevron expands a 220px drawer)
        self.history_view = QTextEdit(self)
        self.history_view.setObjectName("CliHistory")
        self.history_view.setReadOnly(True)
        self.history_view.setFont(_cli_font("base"))
        self.history_view.setVerticalScrollBarPolicy(qenum(Qt, "ScrollBarPolicy", "ScrollBarAsNeeded"))
        self.history_view.setHorizontalScrollBarPolicy(qenum(Qt, "ScrollBarPolicy", "ScrollBarAlwaysOff"))
        self.history_view.setContextMenuPolicy(qenum(Qt, "ContextMenuPolicy", "CustomContextMenu"))
        self.history_view.customContextMenuRequested.connect(self._show_context_menu)
        self._line_h = max(14, self.history_view.fontMetrics().lineSpacing())
        self.history_view.setFixedHeight(self._collapsed_height())
        layout.addWidget(self.history_view)

        # 2. Input row: grip · wrench · prompt · [option pills] · input · ▲ · ×
        input_row = QHBoxLayout()
        input_row.setContentsMargins(0, 0, 0, 0)
        input_row.setSpacing(4)
        self._input_row = input_row

        self.lbl_grip = _CliDragGrip(self)
        self.lbl_grip.recenter_requested.connect(self._recenter_in_parent)
        input_row.addWidget(self.lbl_grip)

        self.btn_wrench = QToolButton(self)
        self.btn_wrench.setObjectName("CliWrench")
        self.btn_wrench.setIconSize(QSize(14, 14))
        self.btn_wrench.setFixedSize(self._BTN, self._BTN)
        self.btn_wrench.setToolTip(tr("Personnaliser / Options de la ligne de commande"))
        self.btn_wrench.setPopupMode(qenum(QToolButton, "ToolButtonPopupMode", "InstantPopup"))
        menu_wrench = QMenu(self)
        self.act_autocomplete = menu_wrench.addAction(tr("Autocomplétion"))
        self.act_autocomplete.setCheckable(True)
        self.act_autocomplete.setChecked(True)
        self.act_autocomplete.toggled.connect(self._set_autocomplete)

        self.act_midstring = menu_wrench.addAction(tr("Recherche milieu de chaîne"))
        self.act_midstring.setCheckable(True)
        self.act_midstring.setChecked(False)
        self.act_midstring.toggled.connect(self._set_mid_string)

        lines_menu = menu_wrench.addMenu(tr("Lignes d'historique visibles"))
        for n_lines in (1, 2, 3, 5):
            act = lines_menu.addAction(tr("{0} ligne(s)").format(n_lines))
            act.triggered.connect(lambda chk=False, n=n_lines: self._set_history_lines(n))

        menu_wrench.addSeparator()
        menu_wrench.addAction(tr("Développer / réduire l'historique (F2)")).triggered.connect(self.toggle_f2_history)
        menu_wrench.addAction(tr("Fenêtre de texte détachée…")).triggered.connect(self.open_f2_window)
        menu_wrench.addSeparator()
        menu_wrench.addAction(tr("Effacer le journal")).triggered.connect(self.clear_log)
        menu_wrench.addAction(tr("Copier le journal")).triggered.connect(self._copy_log)
        menu_wrench.addAction(tr("Effacer l'historique des commandes")).triggered.connect(self._clear_history)
        self.btn_wrench.setMenu(menu_wrench)
        input_row.addWidget(self.btn_wrench)

        self.lbl_prompt = QLabel(self._prompt_full, self)
        self.lbl_prompt.setObjectName("CliPrompt")
        self.lbl_prompt.setFont(_cli_font(bold=True))
        self.lbl_prompt.setTextFormat(qenum(Qt, "TextFormat", "PlainText"))
        input_row.addWidget(self.lbl_prompt)

        # Clickable keyword option pills ([Clore] [Annuler] ...) right after the prompt
        self.options_host = QWidget(self)
        self.options_host.setObjectName("CliOptionsHost")
        self.options_layout = QHBoxLayout(self.options_host)
        self.options_layout.setContentsMargins(0, 0, 0, 0)
        self.options_layout.setSpacing(3)
        self.options_host.setVisible(False)
        input_row.addWidget(self.options_host)

        self.line_edit = CadCommandInput(self)
        self.line_edit.setObjectName("CliInput")
        self.line_edit.setFont(mono)
        self.line_edit.setPlaceholderText(tr(self.PLACEHOLDER))
        self.line_edit.setMinimumWidth(60)
        self.line_edit.setContextMenuPolicy(qenum(Qt, "ContextMenuPolicy", "CustomContextMenu"))
        self.line_edit.customContextMenuRequested.connect(self._show_context_menu)
        self.line_edit.returnPressed.connect(self._on_return)
        self.line_edit.history_requested.connect(self._navigate_history)
        self.line_edit.cancel_requested.connect(self._on_cancel)
        self.line_edit.f2_requested.connect(self.toggle_f2_history)
        self.line_edit.installEventFilter(self)
        self.completer = build_command_completer(self.line_edit, dark=self._cad_dark, mid_string=self._mid_string)
        self.line_edit.setCompleter(self.completer)
        input_row.addWidget(self.line_edit, 1)

        self.btn_expand = QToolButton(self)
        self.btn_expand.setObjectName("CliExpand")
        self.btn_expand.setText("▲")
        self.btn_expand.setFixedSize(self._BTN, self._BTN)
        self.btn_expand.setToolTip(tr("Développer / réduire l'historique (F2)"))
        self.btn_expand.clicked.connect(self._toggle_history_drawer)
        input_row.addWidget(self.btn_expand)

        self.btn_close = QToolButton(self)
        self.btn_close.setObjectName("CliClose")
        self.btn_close.setText("✕")
        self.btn_close.setFixedSize(self._BTN, self._BTN)
        self.btn_close.setToolTip(tr("Masquer la ligne de commande (Ctrl+9 pour la réafficher)"))
        self.btn_close.clicked.connect(self.hide)
        input_row.addWidget(self.btn_close)

        layout.addLayout(input_row)
        self.append_log(tr("QGIS CAD Suite prêt. Tapez une commande (L, PL, C, O, TR…) ou ? pour l'aide."))
        self.apply_theme(cad_dark=True)
        self.setFixedHeight(self.sizeHint().height())

    # ------------------------------------------------------------------
    # Geometry
    # ------------------------------------------------------------------
    @classmethod
    def recommended_width(cls, canvas_width: int) -> int:
        """Spec width: clamp(520, 0.62*canvas_w, 760), bounded cleanly inside narrow canvases."""
        if canvas_width <= 0:
            return 560
        max_fit = max(160, canvas_width - 16)
        desired = max(cls.MIN_WIDTH, min(cls.MAX_WIDTH, int(canvas_width * 0.62)))
        return max(100, min(max_fit, desired))

    def _collapsed_height(self) -> int:
        return self._line_h * self._collapsed_lines + 6

    def _drawer_height(self) -> int:
        """220px drawer, clamped so the whole bar always stays inside the canvas."""
        cap = self.DRAWER_HEIGHT
        parent = self.parentWidget()
        if parent is not None and parent.height() > 0:
            room = parent.height() - 24 - (self._BTN + 16)
            cap = min(cap, room)
        return max(self._collapsed_height(), cap)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout_prompt()

    def showEvent(self, event):
        super().showEvent(event)
        self._relayout_prompt()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "line_edit", None):
            et = event.type()
            if et == qenum(QtCore.QEvent, "Type", "FocusIn"):
                self._set_state_prop("focused", True)
            elif et == qenum(QtCore.QEvent, "Type", "FocusOut"):
                self._set_state_prop("focused", False)
        return super().eventFilter(obj, event)

    def _relayout_prompt(self):
        """
        Zero clipping: elide the prompt, drop overflowing pills and shorten the
        placeholder so nothing is ever cut at the right edge (defect D7).
        """
        if not hasattr(self, "line_edit"):
            return
        total = self.width() if self.width() > 0 else self.recommended_width(0)
        m = self.layout().contentsMargins()
        spacing = self._input_row.spacing()
        fixed = (
            self.lbl_grip.width() + 3 * self._BTN + m.left() + m.right() + 6 * spacing
        )
        room = max(0, total - fixed)
        min_input = 60

        # Pills may use at most ~45% of the bar; extra ones stay reachable by
        # typing / right-click menu.
        pills_w = 0
        limit = int(room * 0.45)
        for btn in self._option_buttons:
            w = btn.width() + self.options_layout.spacing()
            show = pills_w + w <= limit
            btn.setVisible(show)
            if show:
                pills_w += w
        self.options_host.setVisible(pills_w > 0)

        fm_p = QtGui.QFontMetrics(self.lbl_prompt.font())
        prompt_room = max(40, room - pills_w - min_input)
        full = self._prompt_display or ""
        shown = full
        if fm_p.horizontalAdvance(full) + 4 > prompt_room:
            shown = fm_p.elidedText(full, qenum(Qt, "TextElideMode", "ElideRight"), prompt_room - 4)
        if self.lbl_prompt.text() != shown:
            self.lbl_prompt.setText(shown)
        self.lbl_prompt.setFixedWidth(fm_p.horizontalAdvance(shown) + 6)
        self.lbl_prompt.setToolTip(self._prompt_full if shown != self._prompt_full else "")

        input_room = room - (fm_p.horizontalAdvance(shown) + 6) - pills_w
        fm_i = QtGui.QFontMetrics(self.line_edit.font())
        if self.busy:
            ph = ""
        elif fm_i.horizontalAdvance(tr(self.PLACEHOLDER)) + 14 <= input_room:
            ph = tr(self.PLACEHOLDER)
        elif fm_i.horizontalAdvance(tr(self.PLACEHOLDER_SHORT)) + 14 <= input_room:
            ph = tr(self.PLACEHOLDER_SHORT)
        else:
            ph = ""
        if self.line_edit.placeholderText() != ph:
            self.line_edit.setPlaceholderText(ph)

    # ------------------------------------------------------------------
    # Theme (AutoCAD 2025 Dark + clean Light, tokens from cad_theme)
    # ------------------------------------------------------------------
    def apply_theme(self, cad_dark: bool = True):
        """Synchronize floating CLI, option pills, popup completer, and F2 window with theme."""
        self._cad_dark = bool(cad_dark)
        t = _theme_tokens(self._cad_dark)
        self.setStyleSheet(
            f"QFrame#CadFloatingCommandLine {{"
            f" background: {t['overlay_bg']}; border: 1px solid {t['overlay_border']}; border-radius: 4px;"
            f"}}"
            f"QFrame#CadFloatingCommandLine[active='true'], QFrame#CadFloatingCommandLine[focused='true'] {{"
            f" border: 1.5px solid {t['accent']};"
            f"}}"
            f"QLabel#CliGrip {{ color: {t['dim']}; font-size: 13px; padding: 0px 1px; background: transparent; }}"
            f"QTextEdit#CliHistory {{"
            f" background: {t['cli_history_bg']}; color: {t['dim']}; border: none;"
            f" border-bottom: 1px solid {t['border']}; border-radius: 2px; padding: 1px 4px;"
            f"}}"
            f"QLabel#CliPrompt {{ color: {t['text']}; font-weight: bold; padding-left: 2px; background: transparent; }}"
            f"QWidget#CliOptionsHost {{ background: transparent; }}"
            f"QLineEdit#CliInput {{"
            f" background: transparent; color: {t['text']}; border: none; padding: 1px 4px;"
            f" selection-background-color: {t['accent']}; selection-color: {t['accent_text']};"
            f"}}"
            f"QFrame#CadFloatingCommandLine QToolButton {{"
            f" color: {t['dim']}; background: transparent; border: 1px solid transparent; border-radius: 2px; padding: 0px;"
            f"}}"
            f"QFrame#CadFloatingCommandLine QToolButton:hover {{"
            f" color: {t['text']}; background: {t['hover']}; border-color: {t['border']};"
            f"}}"
            f"QFrame#CadFloatingCommandLine QToolButton::menu-indicator {{ image: none; width: 0px; }}"
            f"QFrame#CadFloatingCommandLine QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0px; }}"
            f"QFrame#CadFloatingCommandLine QScrollBar::handle:vertical {{ background: {t['border_strong']}; border-radius: 3px; min-height: 16px; }}"
            f"QFrame#CadFloatingCommandLine QScrollBar::add-line:vertical, QFrame#CadFloatingCommandLine QScrollBar::sub-line:vertical {{ height: 0px; }}"
        )
        try:
            menu = self.btn_wrench.menu()
            if menu is not None:
                menu.setStyleSheet(_popup_qss(t))
        except Exception:
            pass
        for btn in self._option_buttons:
            if hasattr(btn, "set_dark"):
                btn.set_dark(self._cad_dark)
        try:
            self.btn_wrench.setIcon(CadIconFactory.get_icon("cli", 16, dark=self._cad_dark))
        except Exception:
            pass
        style_completer_popup(self.completer, dark=self._cad_dark)
        if self._f2_window is not None:
            self._f2_window.apply_theme(self._cad_dark)
        self._render_log()
        self._relayout_prompt()

    def _entry_html(self, text: str, kind: str, t: dict) -> str:
        color = {
            "cancel": t["warn"],
            "error": t["error"],
            "echo": t["cli_keyword"],
            "prompt": t["text"],
        }.get(kind, t["dim"])
        return f"<span style='color:{color};'>{html.escape(text)}</span>"

    def _render_log(self):
        """Re-render the drawer with the active theme colours (no stale tints after a theme switch)."""
        t = _theme_tokens(self._cad_dark)
        self.history_view.clear()
        for text, kind in self._log_entries[-self._RENDER_MAX:]:
            self.history_view.append(self._entry_html(text, kind, t))
        sb = self.history_view.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    # ------------------------------------------------------------------
    # History Drawer & F2 Text Window
    # ------------------------------------------------------------------
    def _recenter_in_parent(self):
        win = self.window()
        if win is not None and hasattr(win, "_reposition_overlays"):
            win._reposition_overlays()

    def _set_history_lines(self, lines: int):
        self._collapsed_lines = max(1, min(12, int(lines)))
        self.set_history_expanded(False)

    def is_history_expanded(self) -> bool:
        return self._history_expanded

    def set_history_expanded(self, expanded: bool):
        """Expand (220px, clamped to the canvas) or collapse the inline history drawer."""
        self._history_expanded = bool(expanded)
        self.history_view.setFixedHeight(self._drawer_height() if self._history_expanded else self._collapsed_height())
        self.btn_expand.setText("▼" if self._history_expanded else "▲")
        self.setFixedHeight(self.sizeHint().height())
        sb = self.history_view.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())
        self.history_toggled.emit(self._history_expanded)
        self._recenter_in_parent()

    def reclamp_drawer(self):
        """Re-fit the open drawer to the canvas height (no re-positioning; safe from resize handlers)."""
        h = self._drawer_height() if self._history_expanded else self._collapsed_height()
        if self.history_view.height() != h:
            self.history_view.setFixedHeight(h)
            self.setFixedHeight(self.sizeHint().height())

    def _toggle_history_drawer(self):
        """Toggle AutoCAD F2 220px expandable history drawer inline over canvas."""
        self.set_history_expanded(not self._history_expanded)

    def toggle_f2_history(self):
        """AutoCAD F2 toggle: expand/collapse the inline translucent history drawer."""
        if not self.isVisible():
            self.show()
        self._toggle_history_drawer()
        self.focus_input()

    def open_f2_window(self):
        """Open/toggle the detached searchable AutoCAD F2 Text Window dialog."""
        if self._f2_window is None:
            self._f2_window = CadHistoryWindow(self.window() or self, dark=self._cad_dark)
            self._f2_window.cleared.connect(self.clear_log)
        if self._f2_window.isVisible():
            self._f2_window.hide()
            self.focus_input()
        else:
            self._f2_window.apply_theme(self._cad_dark)
            self._f2_window.set_lines(self._log_lines)
            self._f2_window.show()
            self._f2_window.raise_()
            self._f2_window.activateWindow()

    def open_f2_history(self):
        """Ensure the F2 history drawer is expanded."""
        if not self._history_expanded:
            self.toggle_f2_history()

    # ------------------------------------------------------------------
    # Settings & Context Menu
    # ------------------------------------------------------------------
    def _set_autocomplete(self, enabled: bool):
        self.line_edit.setCompleter(self.completer if enabled else None)

    def _set_mid_string(self, enabled: bool):
        self._mid_string = bool(enabled)
        if self.completer is not None:
            try:
                flag = "MatchContains" if self._mid_string else "MatchStartsWith"
                self.completer.setFilterMode(qenum(Qt, "MatchFlag", flag))
            except Exception:
                pass

    def clear_log(self):
        self._log_lines = []
        self._log_entries = []
        self._last_log = None
        self.history_view.clear()
        if self._f2_window is not None:
            self._f2_window.set_lines([])

    def _copy_log(self):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(self._log_lines) if self._log_lines else self.history_view.toPlainText())

    def _clear_history(self):
        self.history = []
        self.history_index = 0
        save_history(self.history)

    def _show_context_menu(self, pos: QPoint):
        sender = self.sender()
        gpos = sender.mapToGlobal(pos) if isinstance(sender, QWidget) else self.mapToGlobal(pos)
        menu = QMenu(self)
        menu.setStyleSheet(_popup_qss(_theme_tokens(self._cad_dark)))

        # Active prompt options
        if self._current_options:
            for opt in self._current_options[:6]:
                menu.addAction(tr("Option : [{0}]").format(opt)).triggered.connect(
                    lambda chk=False, o=opt: self._submit(o, echo=True)
                )
            menu.addSeparator()

        # Recent commands (unique, newest first)
        recent = []
        for cmd in reversed(self.history):
            if cmd and cmd not in recent:
                recent.append(cmd)
            if len(recent) >= 8:
                break
        if recent:
            sub = menu.addMenu(tr("Commandes récentes"))
            for cmd in recent:
                sub.addAction(cmd).triggered.connect(lambda chk=False, c=cmd: self._submit(c, echo=True))
            menu.addSeparator()

        menu.addAction(tr("Historique (F2)")).triggered.connect(self.toggle_f2_history)
        menu.addAction(tr("Fenêtre de texte détachée…")).triggered.connect(self.open_f2_window)
        menu.addSeparator()
        if sender is self.line_edit:
            menu.addAction(tr("Copier")).triggered.connect(self.line_edit.copy)
            menu.addAction(tr("Coller")).triggered.connect(self.line_edit.paste)
            menu.addSeparator()
        menu.addAction(tr("Copier le journal")).triggered.connect(self._copy_log)
        menu.addAction(tr("Effacer le journal")).triggered.connect(self.clear_log)
        _exec_menu(menu, gpos)

    def _set_state_prop(self, name: str, on: bool):
        val = "true" if on else "false"
        if self.property(name) == val:
            return
        self.setProperty(name, val)
        st = self.style()
        if st is not None:
            st.unpolish(self)
            st.polish(self)
        self.update()

    def _set_active_style(self, active: bool):
        self._set_state_prop("active", active)

    def _set_options(self, options: List[str]):
        self._current_options = list(options[:6])
        for btn in self._option_buttons:
            btn.setParent(None)
            btn.deleteLater()
        self._option_buttons = []
        for opt in self._current_options:
            btn = _OptionPillButton(opt, dark=self._cad_dark, parent=self.options_host)
            hotkey = next((ch for ch in opt if ch.isupper()), opt[:1].upper())
            btn.setToolTip(tr("Option « {0} » (cliquez ou tapez {1} puis Entrée)").format(opt, hotkey))
            btn.clicked.connect(lambda chk=False, o=opt: self._submit(o, echo=True))
            self.options_layout.addWidget(btn)
            self._option_buttons.append(btn)
        self.options_host.setVisible(bool(self._current_options))

    # ------------------------------------------------------------------
    # Public API (used by commands through CadCommand.set_prompt & plugin)
    # ------------------------------------------------------------------
    def prompt_text(self) -> str:
        """Full (non-elided) active prompt."""
        return self._prompt_full

    def set_prompt(self, text: str):
        """Update the active prompt (AutoCAD style) and its clickable option pills."""
        clean, options = split_prompt(text)
        self._prompt_full = clean or tr(self.DEFAULT_PROMPT)
        if options:
            # Options are rendered as pills right after the prompt text.
            base = _OPT_RE.sub("", self._prompt_full).strip().rstrip(":").rstrip()
            self._prompt_display = base or self._prompt_full
        else:
            self._prompt_display = self._prompt_full
        self.busy = True
        prompt_l = clean.lower()
        self.line_edit.free_text_expected = any(
            k in prompt_l for k in ("text", "texte", "note", "nom", "name", "string")
        )
        self._set_options(options)
        self._set_active_style(True)
        self.append_log(clean, kind="prompt")
        self._relayout_prompt()
        self.prompt_changed.emit(clean)

    def reset_prompt(self):
        """Back to the idle "Commande :" prompt."""
        self._prompt_full = tr(self.DEFAULT_PROMPT)
        self._prompt_display = self._prompt_full
        self.busy = False
        self.line_edit.free_text_expected = False
        self._set_options([])
        self._set_active_style(False)
        self._relayout_prompt()
        self.prompt_changed.emit("")

    def append_log(self, text: str, kind: Optional[str] = None):
        """Add a line to the history log (semantic tinting from theme tokens) and F2 window."""
        if text is None:
            return
        text = str(text)
        # Commands often print and prompt the same line: log it only once.
        if text and text == self._last_log:
            return
        self._last_log = text
        kind = kind or _log_kind(text)
        self._log_lines.append(text)
        self._log_entries.append((text, kind))
        if len(self._log_lines) > _LOG_MAX:
            self._log_lines = self._log_lines[-_LOG_MAX:]
            self._log_entries = self._log_entries[-_LOG_MAX:]
        self.history_view.append(self._entry_html(text, kind, _theme_tokens(self._cad_dark)))
        sb = self.history_view.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())
        if self._f2_window is not None and self._f2_window.isVisible():
            self._f2_window.append_line(text)

    def focus_input(self):
        self.line_edit.setFocus()

    def insert_text(self, text: str):
        """Type-ahead: receive characters typed while the canvas had focus."""
        self.line_edit.setFocus()
        self.line_edit.insert(text)

    # ------------------------------------------------------------------
    def _submit(self, cmd: str, echo: bool = True):
        if echo:
            self.append_log(f"{self._prompt_full} {cmd}".rstrip(), kind="echo")
        self.command_submitted.emit(cmd)

    def _on_return(self):
        comp = self.line_edit.completer()
        if comp and comp.popup() and comp.popup().isVisible():
            idx = comp.popup().currentIndex()
            if idx.isValid():
                self.line_edit.setText(str(idx.data(_KW_ROLE) or self.line_edit.text()))
            comp.popup().hide()
        cmd = self.line_edit.text().strip()
        self.line_edit.clear()

        if not cmd:
            if not self.busy and self.history:
                # AutoCAD: Enter on an empty prompt repeats the last command
                last = self.history[-1]
                self.append_log(tr("{0} {1}  (répétition)").format(self._prompt_full, last), kind="echo")
                self.command_submitted.emit(last)
                return
            # Empty Enter = "accept / finish" for the running command (LINE,
            # PLINE ... test for an empty string, not "ENTER").
            self.command_submitted.emit("")
            return

        if not self.history or self.history[-1] != cmd:
            self.history.append(cmd)
            self.history = self.history[-_HISTORY_MAX:]
            save_history(self.history)
        self.history_index = len(self.history)
        self._submit(cmd, echo=True)

    def _on_cancel(self):
        self.append_log("*" + tr("Annuler") + "*", kind="cancel")
        self.reset_prompt()
        self.command_canceled.emit()

    def keyPressEvent(self, event):
        key = event.key()
        if key == qenum(Qt, "Key", "Key_Escape"):
            self._on_cancel()
            event.accept()
            return
        if key == qenum(Qt, "Key", "Key_F2"):
            self.toggle_f2_history()
            event.accept()
            return
        super().keyPressEvent(event)

    def _navigate_history(self, delta: int):
        if not self.history:
            return
        self.history_index = max(0, min(len(self.history), self.history_index + delta))
        if 0 <= self.history_index < len(self.history):
            self.line_edit.setText(self.history[self.history_index])
        else:
            self.line_edit.clear()
