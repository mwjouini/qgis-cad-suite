# -*- coding: utf-8 -*-
"""
Command line dock for the QGIS main window (AutoCAD 2025 style).

Shares autocomplete (with command icons & aliases), history, F2 expandable
history window, clickable [Option] pills, and Dark/Light theming with the
studio's floating command line.
"""

from typing import List, Optional

from ..compat import (
    QApplication,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPoint,
    QSize,
    QToolButton,
    QVBoxLayout,
    QWidget,
    Qt,
    fixed_font,
    pyqtSignal,
    qenum,
    safe_disconnect,
    tr,
)
from .cad_floating_cli import (
    CadCommandInput,
    CadHistoryWindow,
    _KW_ROLE,
    _OptionPillButton,
    _exec_menu,
    _popup_qss,
    _theme_tokens,
    build_command_completer,
    load_history,
    save_history,
    split_prompt,
    style_completer_popup,
)
from .cad_icons import CadIconFactory


class CadLineEdit(CadCommandInput):
    """Backward-compatible name: command input bound to a dock."""

    def __init__(self, parent_dock, parent=None):
        super().__init__(parent)
        self.parent_dock = parent_dock
        self.history_requested.connect(parent_dock.navigate_history)
        self.cancel_requested.connect(parent_dock.trigger_cancel)
        self.f2_requested.connect(parent_dock.toggle_f2_history)


class CadCommandLineDock(QDockWidget):
    """Main AutoCAD 2025 style command line dock widget."""

    command_submitted = pyqtSignal(str)
    command_canceled = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(tr("Ligne de commande CAO"), parent)
        self.setObjectName("CadCommandLineDock")
        self._history_list: List[str] = load_history()
        self._history_index = len(self._history_list)
        self._log_lines: List[str] = []
        self._option_buttons: List[QToolButton] = []
        self._current_options: List[str] = []
        self._f2_window: Optional[CadHistoryWindow] = None
        self._busy = False
        self._cad_dark = self._detect_dark()
        self._setup_ui()
        self.apply_theme(self._cad_dark)
        # Live restyle when the Auto/Sombre/Clair theme (or the QGIS palette) changes.
        try:
            from .cad_theme import connect_theme_changed
            connect_theme_changed(self._on_theme_changed)
        except Exception:
            pass

    @staticmethod
    def _detect_dark() -> bool:
        try:
            from .cad_theme import is_dark_theme
            return is_dark_theme()
        except Exception:
            try:
                from .cad_theme import palette_is_dark
                return palette_is_dark()
            except Exception:
                return True

    def _on_theme_changed(self, *_args):
        try:
            self.apply_theme(self._detect_dark())
        except RuntimeError:
            pass

    def disconnect_theme(self, *_args):
        """Release the theme observer (call on plugin unload)."""
        try:
            from .cad_theme import theme_manager
            tm = theme_manager()
            safe_disconnect(tm.themeChanged, self._on_theme_changed, owner=tm)
        except Exception:
            pass

    def _apply_theme(self):
        self.apply_theme(self._detect_dark())

    def apply_theme(self, cad_dark: bool = True):
        """Apply AutoCAD 2025 Dark or Light styling to the dock, popup, pills and F2 window."""
        self._cad_dark = bool(cad_dark)
        t = _theme_tokens(self._cad_dark)
        self.main_widget.setStyleSheet(
            f"QWidget#CadCliDockMain {{ background: {t['window']}; color: {t['text']}; }}"
            f"QPlainTextEdit#CliDockHistory {{"
            f" background: {t['input_bg']}; color: {t['dim']}; border: 1px solid {t['border']};"
            f" border-radius: 2px; padding: 3px 5px;"
            f"}}"
            f"QLabel#CliDockPrompt {{ color: {t['text']}; font-weight: bold; padding: 0px 2px; }}"
            f"QLineEdit#CliDockInput {{"
            f" background: {t['input_bg']}; color: {t['text']}; border: 1px solid {t['border']};"
            f" border-radius: 2px; padding: 2px 6px;"
            f" selection-background-color: {t['accent']}; selection-color: {t['accent_text']};"
            f"}}"
            f"QLineEdit#CliDockInput:focus {{ border-color: {t['accent']}; }}"
            f"QWidget#CadCliDockMain QToolButton {{"
            f" color: {t['dim']}; background: transparent; border: 1px solid transparent;"
            f" border-radius: 2px; padding: 1px 4px;"
            f"}}"
            f"QWidget#CadCliDockMain QToolButton:hover {{"
            f" color: {t['text']}; background: {t['hover']}; border-color: {t['border']};"
            f"}}"
            f"QWidget#CadCliDockMain QToolButton::menu-indicator {{ image: none; width: 0px; }}"
        )
        menu = self.btn_wrench.menu()
        if menu is not None:
            menu.setStyleSheet(_popup_qss(t))
        try:
            self.btn_wrench.setIcon(CadIconFactory.get_icon("cli", 16, dark=self._cad_dark))
        except Exception:
            pass
        for btn in self._option_buttons:
            if hasattr(btn, "set_dark"):
                btn.set_dark(self._cad_dark)
        style_completer_popup(self.completer, dark=self._cad_dark)
        if self._f2_window is not None:
            self._f2_window.apply_theme(self._cad_dark)

    def _setup_ui(self):
        self.main_widget = QWidget()
        self.main_widget.setObjectName("CadCliDockMain")
        self.main_layout = QVBoxLayout(self.main_widget)
        self.main_layout.setContentsMargins(4, 3, 4, 4)
        self.main_layout.setSpacing(3)
        mono = fixed_font()

        self.txt_history = QPlainTextEdit()
        self.txt_history.setObjectName("CliDockHistory")
        self.txt_history.setReadOnly(True)
        self.txt_history.setFont(fixed_font(-0.5))
        self.txt_history.setMaximumBlockCount(2000)
        self.txt_history.setContextMenuPolicy(qenum(Qt, "ContextMenuPolicy", "CustomContextMenu"))
        self.txt_history.customContextMenuRequested.connect(self._show_context_menu)
        line_h = max(14, self.txt_history.fontMetrics().lineSpacing())
        self.txt_history.setMinimumHeight(line_h * 3 + 10)
        self.main_layout.addWidget(self.txt_history, 1)

        self.input_layout = QHBoxLayout()
        self.input_layout.setContentsMargins(0, 0, 0, 0)
        self.input_layout.setSpacing(4)

        self.btn_wrench = QToolButton(self.main_widget)
        self.btn_wrench.setIcon(CadIconFactory.get_icon("cli", 16, dark=self._cad_dark))
        self.btn_wrench.setIconSize(QSize(15, 15))
        self.btn_wrench.setFixedSize(22, 22)
        self.btn_wrench.setToolTip(tr("Options de la ligne de commande"))
        self.btn_wrench.setPopupMode(qenum(QToolButton, "ToolButtonPopupMode", "InstantPopup"))
        menu_wrench = QMenu(self.btn_wrench)
        self.act_autocomplete = menu_wrench.addAction(tr("Autocomplétion"))
        self.act_autocomplete.setCheckable(True)
        self.act_autocomplete.setChecked(True)
        self.act_autocomplete.toggled.connect(
            lambda on: self.input_line.setCompleter(self.completer if on else None)
        )
        self.act_midstring = menu_wrench.addAction(tr("Recherche milieu de chaîne"))
        self.act_midstring.setCheckable(True)
        self.act_midstring.setChecked(False)
        self.act_midstring.toggled.connect(self._set_mid_string)
        menu_wrench.addSeparator()
        menu_wrench.addAction(tr("Fenêtre de texte (F2)")).triggered.connect(self.toggle_f2_history)
        menu_wrench.addAction(tr("Copier le journal")).triggered.connect(self._copy_log)
        menu_wrench.addAction(tr("Effacer le journal")).triggered.connect(self.clear_log)
        self.btn_wrench.setMenu(menu_wrench)
        self.input_layout.addWidget(self.btn_wrench)

        self.lbl_prompt = QLabel(tr("Commande :"))
        self.lbl_prompt.setObjectName("CliDockPrompt")
        f_prompt = fixed_font()
        f_prompt.setBold(True)
        self.lbl_prompt.setFont(f_prompt)
        self.input_layout.addWidget(self.lbl_prompt)

        self.input_line = CadLineEdit(self)
        self.input_line.setObjectName("CliDockInput")
        self.input_line.setFont(mono)
        self.input_line.setPlaceholderText(tr("Tapez une commande (L, PL, C, O, TR...)"))
        self.input_line.setContextMenuPolicy(qenum(Qt, "ContextMenuPolicy", "CustomContextMenu"))
        self.input_line.customContextMenuRequested.connect(self._show_context_menu)
        self.input_line.returnPressed.connect(self._on_return_pressed)
        self.completer = build_command_completer(self.input_line, dark=self._cad_dark)
        self.input_line.setCompleter(self.completer)
        self.input_layout.addWidget(self.input_line, 1)

        # Clickable keyword option pills appear right of the input
        self.options_layout = QHBoxLayout()
        self.options_layout.setContentsMargins(0, 0, 0, 0)
        self.options_layout.setSpacing(3)
        self.input_layout.addLayout(self.options_layout)

        self.btn_f2 = QToolButton(self.main_widget)
        self.btn_f2.setText("F2")
        self.btn_f2.setFixedHeight(22)
        self.btn_f2.setToolTip(tr("Ouvrir la fenêtre de texte / historique complet (F2)"))
        self.btn_f2.clicked.connect(self.toggle_f2_history)
        self.input_layout.addWidget(self.btn_f2)

        self.main_layout.addLayout(self.input_layout)
        self.setWidget(self.main_widget)

    def _set_mid_string(self, enabled: bool):
        if self.completer is not None:
            try:
                flag = "MatchContains" if enabled else "MatchStartsWith"
                self.completer.setFilterMode(qenum(Qt, "MatchFlag", flag))
            except Exception:
                pass

    def toggle_f2_history(self):
        """Toggle the full AutoCAD F2 text history window."""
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

    def clear_log(self):
        self._log_lines = []
        self._last_line = None
        self.txt_history.clear()
        if self._f2_window is not None:
            self._f2_window.set_lines([])

    def _copy_log(self):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(self._log_lines) if self._log_lines else self.txt_history.toPlainText())

    def _show_context_menu(self, pos: QPoint):
        sender = self.sender()
        gpos = sender.mapToGlobal(pos) if isinstance(sender, QWidget) else self.mapToGlobal(pos)
        menu = QMenu(self)
        menu.setStyleSheet(_popup_qss(_theme_tokens(self._cad_dark)))
        if self._current_options:
            for opt in self._current_options[:6]:
                menu.addAction(tr("Option : [{0}]").format(opt)).triggered.connect(
                    lambda chk=False, o=opt: self._on_option_clicked(o)
                )
            menu.addSeparator()
        recent = []
        for cmd in reversed(self._history_list):
            if cmd and cmd not in recent:
                recent.append(cmd)
            if len(recent) >= 8:
                break
        if recent:
            sub = menu.addMenu(tr("Commandes récentes"))
            for cmd in recent:
                sub.addAction(cmd).triggered.connect(lambda chk=False, c=cmd: self._on_option_clicked(c))
            menu.addSeparator()
        menu.addAction(tr("Fenêtre de texte (F2)")).triggered.connect(self.toggle_f2_history)
        menu.addAction(tr("Copier le journal")).triggered.connect(self._copy_log)
        menu.addAction(tr("Effacer le journal")).triggered.connect(self.clear_log)
        _exec_menu(menu, gpos)

    def _on_return_pressed(self):
        comp = self.input_line.completer()
        if comp and comp.popup() and comp.popup().isVisible():
            idx = comp.popup().currentIndex()
            if idx.isValid():
                self.input_line.setText(str(idx.data(_KW_ROLE) or self.input_line.text()))
            comp.popup().hide()
        text = self.input_line.text().strip()
        self.input_line.clear()
        if not text:
            if not self._busy and self._history_list:
                last = self._history_list[-1]
                self.append_history(tr("{0} {1}  (répétition)").format(self.lbl_prompt.text(), last))
                self.command_submitted.emit(last)
                return
            self.command_submitted.emit("")
            return
        if not self._history_list or self._history_list[-1] != text:
            self._history_list.append(text)
            save_history(self._history_list)
        self._history_index = len(self._history_list)
        self.append_history(f"{self.lbl_prompt.text()} {text}")
        self.command_submitted.emit(text)

    def trigger_cancel(self):
        """Called on Esc key press."""
        self.input_line.clear()
        self._busy = False
        self.append_history("*" + tr("Annuler") + "*")
        self.command_canceled.emit()

    def navigate_history(self, delta: int):
        """Navigate through entered commands using Up/Down arrow keys."""
        if not self._history_list:
            return
        new_idx = self._history_index + delta
        if 0 <= new_idx < len(self._history_list):
            self._history_index = new_idx
            self.input_line.setText(self._history_list[self._history_index])
        elif new_idx >= len(self._history_list):
            self._history_index = len(self._history_list)
            self.input_line.clear()

    def append_history(self, text: str):
        """Append log or feedback to console history window."""
        if text is None:
            return
        text = str(text)
        if text and text == getattr(self, "_last_line", None):
            return
        self._last_line = text
        self._log_lines.append(text)
        if len(self._log_lines) > 2000:
            self._log_lines = self._log_lines[-2000:]
        self.txt_history.appendPlainText(text)
        sb = self.txt_history.verticalScrollBar()
        if sb:
            sb.setValue(sb.maximum())
        if self._f2_window is not None and self._f2_window.isVisible():
            self._f2_window.append_line(text)

    def set_prompt(self, prompt_text: str, options: Optional[List[str]] = None):
        """Update prompt text and clickable option keyword pills."""
        clean, parsed = split_prompt(prompt_text)
        opts = list(options or []) or parsed
        self._current_options = list(opts[:6])
        self.lbl_prompt.setText(clean or tr("Commande :"))
        self._busy = bool(clean and clean not in (tr("Commande :"), "Command:", "Commande:"))
        lower = (clean or "").lower()
        self.input_line.free_text_expected = any(
            k in lower for k in ("text", "texte", "note", "nom", "name", "string")
        )
        if clean and clean != tr("Commande :") and clean != "Command:":
            self.append_history(clean)

        while self.options_layout.count():
            item = self.options_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._option_buttons = []

        for opt in self._current_options:
            btn = _OptionPillButton(opt, dark=self._cad_dark, parent=self.main_widget)
            btn.setToolTip(tr("Option « {0} »").format(opt))
            btn.clicked.connect(lambda checked=False, o=opt: self._on_option_clicked(o))
            self.options_layout.addWidget(btn)
            self._option_buttons.append(btn)

    def _on_option_clicked(self, option_text: str):
        self.append_history(f"{self.lbl_prompt.text()} {option_text}")
        self.command_submitted.emit(option_text)

    def focus_input(self):
        """Set focus to the input line."""
        self.input_line.setFocus()
