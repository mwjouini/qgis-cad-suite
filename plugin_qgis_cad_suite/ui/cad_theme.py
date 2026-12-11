# -*- coding: utf-8 -*-
"""
Theme engine for the QGIS CAD Suite UI — Authentic AutoCAD 2025 Dark & Light Themes.

Design rules
------------
* **AutoCAD 2025 Dark Theme** (default for CAD Studio):
  - Chrome / ribbon: ``#222933``
  - Deep chrome / top bar / tab strip / status bar / dock headers: ``#1B2028``
  - Ribbon panels / elevated controls: ``#2B333E``
  - Panel title strip: ``#232A34``
  - Modelspace canvas: ``#212830``
  - Borders: ``#3B4453`` (1px), strong ``#4E5B6E``
  - Accent (AutoCAD cyan-blue): ``#0696D7`` (soft checked fill ``#163B52``)
  - Text: ``#E6ECF2`` primary, ``#9AA5B1`` secondary, ``#6B7785`` faint
  - Typography: Segoe UI 8–9 pt (Consolas 8.5 pt for CLI / coords / Dynamic Input)
* **AutoCAD 2025 Clean Light Theme** (``cad_dark=False``):
  - Crisp silver-slate chrome (``#EAEEF2`` / ``#DCE2E8``), elevated panels
    (``#F5F7FA``), crisp ``#C5CFD9`` borders, ``#0078C8`` AutoCAD blue accent,
    high-contrast ``#1B232D`` text — zero default Qt grey and zero white-on-light text.
* Scoped strictly to ``CadStudioMainWindow`` and plugin widget object names so
  it never leaks into the rest of QGIS. Nothing here ever calls
  ``QApplication.setStyleSheet`` / ``setPalette``.

Single source of design tokens (MASTER_DESIGN_SYSTEM.md §1) - helper API
------------------------------------------------------------------------
Tokens:   ``tokens(cad_dark)`` (True/False/None=current mode), ``current_tokens()``,
          ``qcolor(name, cad_dark=None, alpha=None)``, ``CAD_DARK_TOKENS``,
          ``CAD_LIGHT_TOKENS``, ``CAD_TYPOGRAPHY``, ``CAD_SPACING``.
Modes:    ``theme_manager()`` (QObject: ``themeChanged(str)``, ``modeChanged(str)``),
          ``theme_mode()`` / ``set_theme_mode('auto'|'dark'|'light'|'Sombre'|'Clair'|bool)``,
          ``resolved_theme()``, ``is_dark_theme()``, ``connect_theme_changed(slot)``.
          Mode is persisted in QgsSettings key ``qgis_cad_suite/theme_mode``
          (default ``auto``: dark when the QGIS palette is dark).
Fonts:    ``ui_font(role)`` roles tab|ribbon_button|panel_title|panel|status|base;
          ``mono_font(role)`` roles coords|cli|dyn|base.
Stylesheets: ``studio_stylesheet(t)``, ``dock_stylesheet(t)``, ``popup_stylesheet(t)``,
          ``build_cad_stylesheet(dark)``.
Snippets (return full QSS rules for ``setStyleSheet``; re-apply on themeChanged):
          ``status_toggle_qss(t, checked, selector)``, ``mode_button_qss(...)``,
          ``pill_button_qss(t, checked, selector)``, ``option_button_qss(t, selector)``,
          ``badge_qss(t, kind, selector)``, ``coords_label_qss(t, selector)``,
          ``overlay_qss(t, selector, radius)``, ``combo_qss(t, selector)``,
          ``completer_popup_qss(t)``.
"""

from typing import Dict, Optional, Union

from ..compat import Qt, QApplication, QColor, QFont, QObject, QPalette, pyqtSignal, qenum


# ---------------------------------------------------------------------------
# Public stable theme constants (imported across ui/*.py)
# ---------------------------------------------------------------------------

THEME_DARK = "dark"
THEME_LIGHT = "light"

CAD_TYPOGRAPHY: Dict[str, object] = {
    "ui_family": '"Segoe UI", "Inter", sans-serif',
    "mono_family": '"Consolas", "Cascadia Mono", "Courier New", monospace',
    "size_base_pt": 8.5,
    "size_compact_pt": 8.0,
    "size_header_pt": 9.0,
    "size_panel_title_px": 10,
    "size_app_btn_pt": 11.0,
    "size_mono_pt": 8.5,
}

CAD_SPACING: Dict[str, int] = {
    "unit": 4,
    "xs": 2,
    "sm": 4,
    "md": 6,
    "lg": 8,
    "xl": 12,
    "border_width": 1,
    "radius_sm": 2,
    "radius_md": 3,
    "radius_lg": 4,
    "ribbon_top_h": 32,
    "ribbon_tab_h": 26,
    "ribbon_panel_title_h": 17,
    "tab_bar_h": 26,
    "layout_bar_h": 24,
    "status_bar_h": 30,
    "icon_sm": 16,
    "icon_md": 24,
    "icon_lg": 32,
}

# Authentic AutoCAD 2025 Dark Slate Palette (MASTER_DESIGN_SYSTEM.md §1.1)
CAD_DARK_TOKENS: Dict[str, str] = {
    # Surfaces & chrome
    "window": "#222933",                # Main chrome, ribbon body, dock container
    "chrome": "#222933",                # Alias for window
    "base": "#1B2028",                  # Title bar, tab strip, status bar, dock titlebar
    "panel": "#2B333E",                 # Ribbon panel surface, combos, tree rows, elevated controls
    "panel_alt": "#252C36",             # Alternating tree / table rows
    "alt_row": "#252C36",               # Alias for panel_alt
    "panel_title_bg": "#202630",        # Ribbon panel bottom label strip
    "canvas": "#212830",                # Modelspace viewport background
    "canvas_grid_minor": "#29323D",     # Minor drafting grid (1px)
    "canvas_grid_major": "#354150",     # Major drafting grid every 5 lines (1px)
    "input_bg": "#161B22",              # Inset inputs / search / combos
    "button": "#2B333E",                # Standard control surface
    # Text hierarchy
    "text": "#E6ECF2",                  # Primary UI text
    "text_active": "#FFFFFF",           # Active tab / selected text
    "dim": "#9AA5B1",                   # Secondary text, inactive tab/toggle, panel titles
    "disabled": "#5A6573",              # Disabled controls
    "faint": "#5A6573",                 # Alias for disabled
    # Borders & dividers
    "border": "#3B4453",                # Crisp 1px hairlines, separators, button outlines
    "border_strong": "#4E5B6E",         # Focused borders, popup frames, floating CLI border
    "row_grid": "rgba(59, 68, 83, 102)", # Subtle 40% alpha row gridline
    # Interactive states & accent
    "hover": "#333D4B",                 # Button/row hover fill
    "pressed": "#0696D7",               # Active pressed fill
    "accent": "#0696D7",                # AutoCAD signature cyan-blue
    "accent_hover": "#38BDF8",          # Hover border/text on active pills & hyperlinks
    "accent_text": "#FFFFFF",           # Text on solid #0696D7
    "accent_soft": "#163B52",           # Checked toggle fill, active selection soft tint
    "accent_soft_text": "#38BDF8",      # High-contrast cyan text on checked toggles
    # Overlays / HUD / CLI / Dynamic Input
    "overlay_bg": "rgba(24, 30, 38, 228)",
    "overlay_border": "#4E5B6E",
    "hud_text": "#CBD5E1",              # Borderless in-canvas viewport controls text
    "hud_hover_bg": "rgba(6, 150, 215, 45)",
    "cli_bg": "rgba(24, 30, 38, 228)",
    "cli_history_bg": "rgba(22, 27, 34, 165)",
    "cli_keyword": "#38BDF8",
    "dyn_bg": "rgba(24, 30, 38, 232)",
    "dyn_field_bg": "#2B333E",
    "dyn_field_focus": "#163B52",
    "target_badge_bg": "#1e2227",       # Preserved for TargetLayerBadge test parity
    "target_badge_border": "#30363d",
    # Semantic & app chrome
    "ok": "#3FB950",
    "warn": "#E3B341",
    "error": "#F85149",
    "app_red": "#C82333",
    "app_red_hover": "#DC3545",
    "app_red_pressed": "#A71D2A",
    "app_red_top": "#DC3545",
    "app_red_bot": "#A71D2A",
    "app_red_border": "#E04F5F",
    # Drafting canvas tokens
    "crosshair": "#E6ECF2",
    "osnap": "#4ADE80",
    "grip_cold": "#0696D7",
    "grip_warm": "#38BDF8",
    "grip_hot": "#E53935",
    "window_stroke": "#38BDF8",
    "crossing_stroke": "#2ECC71",
    "ucs_x": "#EF4444",
    "ucs_y": "#22C55E",
    "ucs_z": "#3B82F6",
    "is_dark": "1",
}

# Clean AutoCAD 2025 Light Theme Palette (MASTER_DESIGN_SYSTEM.md §1.1)
CAD_LIGHT_TOKENS: Dict[str, str] = {
    # Surfaces & chrome
    "window": "#ECEFF4",                # Main chrome, ribbon body, dock container
    "chrome": "#ECEFF4",                # Alias for window
    "base": "#E1E6EE",                  # Title bar, tab strip, status bar, dock titlebar
    "panel": "#FFFFFF",                 # Ribbon panel surface, combos, tree rows, elevated controls
    "panel_alt": "#F6F8FB",             # Alternating tree / table rows
    "alt_row": "#F6F8FB",               # Alias for panel_alt
    "panel_title_bg": "#E5EAF1",        # Ribbon panel bottom label strip
    "canvas": "#F8FAFC",                # Light canvas / active drawing tab blend
    "canvas_grid_minor": "#E6ECF2",     # Minor drafting grid (1px)
    "canvas_grid_major": "#CBD5E1",     # Major drafting grid every 5 lines (1px)
    "input_bg": "#FFFFFF",              # Inset inputs / search / combos
    "button": "#FFFFFF",                # Standard control surface
    # Text hierarchy
    "text": "#1A222D",                  # Primary UI text
    "text_active": "#1A222D",           # Active tab / selected text on light surface
    "dim": "#5B6777",                   # Secondary text, inactive tab/toggle, panel titles
    "disabled": "#A0AAB8",              # Disabled controls
    "faint": "#A0AAB8",                 # Alias for disabled
    # Borders & dividers
    "border": "#C7D0DC",                # Crisp 1px hairlines, separators, button outlines
    "border_strong": "#9AA8BA",         # Focused borders, popup frames, floating CLI border
    "row_grid": "rgba(199, 208, 220, 110)",
    # Interactive states & accent
    "hover": "#DCE4EE",                 # Button/row hover fill
    "pressed": "#0696D7",               # Active pressed fill
    "accent": "#0696D7",                # AutoCAD signature cyan-blue
    "accent_hover": "#0284C7",          # Hover border/text on active pills & hyperlinks
    "accent_text": "#FFFFFF",           # Text on solid #0696D7
    "accent_soft": "#D6EEFA",           # Checked toggle fill, active selection soft tint
    "accent_soft_text": "#0284C7",      # High-contrast AutoCAD blue on checked toggles
    # Overlays / HUD / CLI / Dynamic Input
    "overlay_bg": "rgba(248, 250, 252, 236)",
    "overlay_border": "#B4C0CE",
    "hud_text": "#334155",
    "hud_hover_bg": "rgba(6, 150, 215, 36)",
    "cli_bg": "rgba(248, 250, 252, 236)",
    "cli_history_bg": "rgba(236, 239, 244, 210)",
    "cli_keyword": "#0284C7",
    "dyn_bg": "rgba(248, 250, 252, 240)",
    "dyn_field_bg": "#FFFFFF",
    "dyn_field_focus": "#E0F2FE",
    "target_badge_bg": "#E8EEF4",
    "target_badge_border": "#B4C0CE",
    # Semantic & app chrome
    "ok": "#1A7F37",
    "warn": "#9A6700",
    "error": "#CF222E",
    "app_red": "#C82333",
    "app_red_hover": "#DC3545",
    "app_red_pressed": "#A71D2A",
    "app_red_top": "#DC3545",
    "app_red_bot": "#A71D2A",
    "app_red_border": "#C82333",
    # Drafting canvas tokens
    "crosshair": "#1E293B",
    "osnap": "#059669",
    "grip_cold": "#0696D7",
    "grip_warm": "#0284C7",
    "grip_hot": "#E53935",
    "window_stroke": "#0284C7",
    "crossing_stroke": "#16A34A",
    "ucs_x": "#DC2626",
    "ucs_y": "#16A34A",
    "ucs_z": "#2563EB",
    "is_dark": "",
}

# Canvas / drafting overlay colour constants (for cad_canvas_widgets / cad_crosshair / cad_map_tool)
CAD_CANVAS_COLORS: Dict[str, str] = {
    "canvas_dark": "#212830",
    "canvas_light": "#F8FAFC",
    "grid_minor_dark": "#29323D",
    "grid_major_dark": "#354150",
    "grid_minor_light": "#E6ECF2",
    "grid_major_light": "#CBD5E1",
    "origin_x_dark": "#7F2E36",
    "origin_y_dark": "#2E6B3E",
    "crosshair_dark": "#E6ECF2",
    "crosshair_light": "#1E293B",
    "osnap_marker": "#4ADE80",
    "osnap_marker_light": "#059669",
    "osnap_tracking": "#3FB950",
    "grip_cold": "#0696D7",
    "grip_warm": "#38BDF8",
    "grip_hot": "#E53935",
    "grip_dyn": "#26C6E8",
    "selection_window_stroke": "#38BDF8",
    "selection_window_fill": "rgba(6, 150, 215, 48)",
    "selection_crossing_stroke": "#2ECC71",
    "selection_crossing_fill": "rgba(46, 204, 113, 48)",
    "ucs_x": "#EF4444",
    "ucs_y": "#22C55E",
    "ucs_z": "#3B82F6",
    "accent": "#0696D7",
    "app_red": "#C82333",
    "app_red_hover": "#DC3545",
    "app_red_pressed": "#A71D2A",
}

# Icon palette tokens (for cad_icons.py dark / light rendering — MASTER_DESIGN_SYSTEM.md §8)
CAD_ICON_COLORS: Dict[str, Dict[str, str]] = {
    THEME_DARK: {
        "ink": "#E6ECF2",
        "ink_dim": "#9AA5B1",
        "accent_geom": "#38BDF8",
        "accent_modify": "#F59E0B",
        "accent_snap": "#3FB950",
        "accent_danger": "#F85149",
        "accent_annotate": "#A78BFA",
    },
    THEME_LIGHT: {
        "ink": "#1E293B",
        "ink_dim": "#5B6777",
        "accent_geom": "#0284C7",
        "accent_modify": "#D97706",
        "accent_snap": "#16A34A",
        "accent_danger": "#DC2626",
        "accent_annotate": "#7C3AED",
    },
}

# Backward-compatible private aliases
_CAD_DARK = CAD_DARK_TOKENS
_CAD_LIGHT = CAD_LIGHT_TOKENS


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _role(name: str):
    return qenum(QPalette, "ColorRole", name)


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    """Linear blend: t=0 -> a, t=1 -> b."""
    t = max(0.0, min(1.0, t))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
    )


def _hex(c: QColor) -> str:
    return c.name()


def _rgba(c: QColor, alpha: int) -> str:
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


def _resolve_tokens(t: Dict[str, str]) -> Dict[str, str]:
    """Fill any missing keys from the matching base palette so custom dicts never KeyError."""
    base = CAD_DARK_TOKENS if t.get("is_dark") else CAD_LIGHT_TOKENS
    merged = dict(base)
    merged.update(t)
    return merged


# ---------------------------------------------------------------------------
# Public token & palette functions
# ---------------------------------------------------------------------------

def palette_is_dark(palette: Optional[QPalette] = None) -> bool:
    pal = palette or QApplication.palette()
    return pal.color(_role("Window")).lightness() < 128


def tokens(cad_dark: Optional[bool] = False, palette: Optional[QPalette] = None) -> Dict[str, str]:
    """
    Return the colour tokens used by every plugin widget.

    * ``cad_dark=True`` -> Authentic AutoCAD 2025 Dark Slate palette
      (``CAD_DARK_TOKENS``).
    * ``cad_dark=False`` and ``palette is None`` -> Clean AutoCAD 2025 Light
      Theme palette (``CAD_LIGHT_TOKENS``).
    * ``cad_dark=False`` with an explicit ``QPalette`` -> derives tokens from
      that palette while filling all extended keys cleanly.
    """
    if cad_dark is None:
        cad_dark = theme_manager().is_dark()
    if cad_dark:
        return dict(CAD_DARK_TOKENS)

    if palette is None:
        return dict(CAD_LIGHT_TOKENS)

    window = palette.color(_role("Window"))
    base = palette.color(_role("Base"))
    text = palette.color(_role("WindowText"))
    button = palette.color(_role("Button"))
    accent = palette.color(_role("Highlight"))
    accent_text = palette.color(_role("HighlightedText"))

    dark = window.lightness() < 128
    defaults = dict(CAD_DARK_TOKENS if dark else CAD_LIGHT_TOKENS)
    defaults.update({
        "window": _hex(window),
        "chrome": _hex(window),
        "base": _hex(base),
        "button": _hex(button),
        "panel": _hex(_mix(window, base, 0.45)),
        "panel_title_bg": _hex(_mix(window, text, 0.06)),
        "input_bg": _hex(base),
        "alt_row": _hex(_mix(window, base, 0.5)),
        "text": _hex(text),
        "text_active": "#FFFFFF" if dark else _hex(text),
        "dim": _hex(_mix(text, window, 0.42)),
        "faint": _hex(_mix(text, window, 0.62)),
        "border": _hex(_mix(window, text, 0.16 if dark else 0.18)),
        "border_strong": _hex(_mix(window, text, 0.32)),
        "hover": _hex(_mix(window, accent, 0.16 if dark else 0.12)),
        "pressed": _hex(_mix(window, accent, 0.30 if dark else 0.24)),
        "accent": _hex(accent),
        "accent_hover": _hex(_mix(accent, QColor("#FFFFFF"), 0.14)),
        "accent_text": _hex(accent_text),
        "accent_soft": _hex(_mix(window, accent, 0.22 if dark else 0.16)),
        "accent_soft_text": "#FFFFFF" if dark else _hex(text),
        "overlay_bg": _rgba(_mix(window, base, 0.5), 236),
        "overlay_border": _rgba(_mix(window, text, 0.25), 220),
        "canvas": "#212830" if dark else "#FFFFFF",
        "ok": "#3FB950" if dark else "#1A7F37",
        "warn": "#D29922" if dark else "#9A6700",
        "error": "#F85149" if dark else "#CF222E",
        "is_dark": "1" if dark else "",
    })
    return defaults


def theme_tokens(theme: Union[str, bool] = THEME_DARK) -> Dict[str, str]:
    """Convenience helper accepting ``'dark'``/``'light'`` or bool."""
    if isinstance(theme, bool):
        return tokens(cad_dark=theme)
    return tokens(cad_dark=str(theme).strip().lower() != THEME_LIGHT)


def qcolor(token_name: str, cad_dark: Optional[bool] = True, alpha: Optional[int] = None) -> QColor:
    """Return a QColor for any token name in ``CAD_DARK_TOKENS`` / ``CAD_LIGHT_TOKENS``.

    ``cad_dark=None`` follows the current theme mode (see :func:`theme_manager`).
    ``rgba(r, g, b, a)`` token strings are parsed too.
    """
    if cad_dark is None:
        cad_dark = theme_manager().is_dark()
    src = CAD_DARK_TOKENS if cad_dark else CAD_LIGHT_TOKENS
    val = src.get(token_name, CAD_CANVAS_COLORS.get(token_name, src["text"]))
    if isinstance(val, str) and val.startswith("rgba("):
        try:
            r, g, b, a = [int(float(x)) for x in val[5:-1].split(",")]
            col = QColor(r, g, b, a)
        except Exception:
            col = QColor(src["text"])
    else:
        col = QColor(val)
    if alpha is not None:
        col.setAlpha(max(0, min(255, int(alpha))))
    return col


def icon_ink(cad_dark: bool = False) -> QColor:
    """Neutral stroke colour for monochrome icon parts (readable on both themes)."""
    return QColor(tokens(cad_dark)["text"])


def _build_palette(t: Dict[str, str], dark: bool) -> QPalette:
    pal = QPalette(QApplication.palette())
    window = QColor(t["window"])
    base = QColor(t["input_bg"] if not dark else t["base"])
    panel = QColor(t["panel"])
    text = QColor(t["text"])
    dim = QColor(t["dim"])
    border = QColor(t["border"])
    accent = QColor(t["accent"])
    accent_text = QColor(t["accent_text"])

    for name, col in (
        ("Window", window),
        ("WindowText", text),
        ("Base", base),
        ("AlternateBase", QColor(t["alt_row"])),
        ("Text", text),
        ("Button", panel),
        ("ButtonText", text),
        ("Highlight", accent),
        ("HighlightedText", accent_text),
        ("ToolTipBase", QColor(t["base"] if dark else "#FFFFFF")),
        ("ToolTipText", text),
        ("Mid", border),
        ("Midlight", _mix(window, text, 0.12)),
        ("Dark", QColor("#14181F" if dark else "#B4C0CE")),
        ("Light", _mix(window, text, 0.2)),
        ("PlaceholderText", dim),
        ("Link", accent),
        ("BrightText", QColor("#FFFFFF" if dark else "#0B4A73")),
    ):
        try:
            pal.setColor(_role(name), col)
        except Exception:
            pass
    return pal


def cad_dark_palette() -> QPalette:
    """Palette used for the scoped AutoCAD 2025 Dark mode (studio window only)."""
    return _build_palette(CAD_DARK_TOKENS, dark=True)


def cad_light_palette() -> QPalette:
    """Palette used for the scoped AutoCAD 2025 Clean Light mode (studio window only)."""
    return _build_palette(CAD_LIGHT_TOKENS, dark=False)


def cad_palette(cad_dark: bool = True) -> QPalette:
    """Return the matching QPalette for Dark or Light CAD Studio theme."""
    return cad_dark_palette() if cad_dark else cad_light_palette()


# ---------------------------------------------------------------------------
# Glyph images for QSS (chevrons / check tick) - generated once into a cache dir
# ---------------------------------------------------------------------------

_GLYPH_CACHE: Dict[tuple, str] = {}


def glyph_url(kind: str, color: str) -> str:
    """Return a QSS ``url(...)`` for a small PNG glyph in ``color``.

    kind: ``chevron_down`` | ``chevron_up`` | ``check`` | ``dot``. Cached in
    ``<tmp>/qgis_cad_suite_theme``; falls back to ``none`` if it cannot be written.
    """
    key = (kind, color)
    if key in _GLYPH_CACHE:
        return _GLYPH_CACHE[key]
    url = "none"
    try:
        import os
        import tempfile
        from qgis.PyQt.QtCore import QPointF
        from qgis.PyQt.QtGui import QImage, QPainter, QPen
        d = os.path.join(tempfile.gettempdir(), "qgis_cad_suite_theme")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{kind}_{color.lstrip('#')}.png")
        if not os.path.exists(path):
            n = 32
            img = QImage(n, n, qenum(QImage, "Format", "Format_ARGB32"))
            img.fill(0)
            pt = QPainter(img)
            pt.setRenderHint(qenum(QPainter, "RenderHint", "Antialiasing"))
            pen = QPen(QColor(color))
            pen.setWidthF(3.2)
            pen.setCapStyle(qenum(Qt, "PenCapStyle", "RoundCap"))
            pen.setJoinStyle(qenum(Qt, "PenJoinStyle", "RoundJoin"))
            pt.setPen(pen)
            if kind == "chevron_down":
                pt.drawPolyline([QPointF(8, 12), QPointF(16, 20), QPointF(24, 12)])
            elif kind == "chevron_up":
                pt.drawPolyline([QPointF(8, 20), QPointF(16, 12), QPointF(24, 20)])
            elif kind == "check":
                pt.drawPolyline([QPointF(7, 17), QPointF(13, 23), QPointF(25, 9)])
            else:
                pt.setPen(qenum(Qt, "PenStyle", "NoPen"))
                pt.setBrush(QColor(color))
                pt.drawEllipse(QPointF(16, 16), 6, 6)
            pt.end()
            if not img.save(path, "PNG"):
                raise OSError(path)
        url = "url(" + path.replace("\\", "/") + ")"
    except Exception:
        url = "none"
    _GLYPH_CACHE[key] = url
    return url


# ---------------------------------------------------------------------------
# Theme mode API (auto / dark / light) + observer
# ---------------------------------------------------------------------------

THEME_AUTO = "auto"
THEME_MODES = (THEME_AUTO, THEME_DARK, THEME_LIGHT)
THEME_SETTINGS_KEY = "qgis_cad_suite/theme_mode"

# Role -> (point size, weight) per MASTER_DESIGN_SYSTEM.md §1.2
UI_FONT_ROLES: Dict[str, tuple] = {
    "tab": (8.5, "bold"),            # ribbon / drawing tab strip
    "ribbon_button": (8.0, "normal"),
    "panel_title": (7.5, "normal"),
    "panel": (8.5, "normal"),        # properties / layers / generic UI
    "status": (8.0, "semibold"),     # status bar toggles
    "base": (8.5, "normal"),
}
MONO_FONT_ROLES: Dict[str, tuple] = {
    "coords": (9.0, "bold"),
    "cli": (9.5, "normal"),          # floating CLI input / history
    "dyn": (9.0, "bold"),            # dynamic input fields
    "base": (8.5, "normal"),
}

_UI_FAMILIES = ["Segoe UI", "Inter", "Arial", "sans-serif"]
_MONO_FAMILIES = ["Consolas", "Cascadia Mono", "Courier New", "monospace"]


def normalize_theme_mode(mode) -> str:
    """Map any user value (``'Sombre'``, ``True``, ``'Clair'``...) to auto/dark/light."""
    if isinstance(mode, bool):
        return THEME_DARK if mode else THEME_LIGHT
    m = str(mode or "").strip().lower()
    if m in ("dark", "sombre", "d", "1", "true"):
        return THEME_DARK
    if m in ("light", "clair", "l", "0", "false"):
        return THEME_LIGHT
    return THEME_AUTO


class ThemeManager(QObject):
    """
    Process-wide theme state. Obtain it with :func:`theme_manager`.

    * ``themeChanged(str)`` is emitted with the *resolved* theme (``'dark'`` or
      ``'light'``) whenever the effective theme changes.
    * ``modeChanged(str)`` is emitted with the chosen mode (auto/dark/light).
    """

    themeChanged = pyqtSignal(str)
    modeChanged = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._mode = self._load_mode()
        self._last_resolved = self.resolved()
        self._watch_palette()

    # -- persistence -----------------------------------------------------
    @staticmethod
    def _load_mode() -> str:
        try:
            from qgis.core import QgsSettings
            return normalize_theme_mode(QgsSettings().value(THEME_SETTINGS_KEY, THEME_AUTO))
        except Exception:
            return THEME_AUTO

    def _save_mode(self):
        try:
            from qgis.core import QgsSettings
            QgsSettings().setValue(THEME_SETTINGS_KEY, self._mode)
        except Exception:
            pass

    def _watch_palette(self):
        app = QApplication.instance()
        sig = getattr(app, "paletteChanged", None) if app is not None else None
        if sig is not None:
            try:
                sig.connect(lambda *_: self.refresh())
            except Exception:
                pass

    # -- state -----------------------------------------------------------
    def mode(self) -> str:
        return self._mode

    def resolved(self) -> str:
        if self._mode == THEME_AUTO:
            try:
                return THEME_DARK if palette_is_dark() else THEME_LIGHT
            except Exception:
                return THEME_DARK
        return self._mode

    def is_dark(self) -> bool:
        return self.resolved() == THEME_DARK

    def tokens(self) -> Dict[str, str]:
        return tokens(cad_dark=self.is_dark())

    def set_mode(self, mode, persist: bool = True) -> str:
        new = normalize_theme_mode(mode)
        changed_mode = new != self._mode
        self._mode = new
        if persist:
            self._save_mode()
        if changed_mode:
            self.modeChanged.emit(new)
        self.refresh()
        return self.resolved()

    def refresh(self):
        """Re-resolve (e.g. after the QGIS palette changed) and notify on change."""
        cur = self.resolved()
        if cur != self._last_resolved:
            self._last_resolved = cur
            self.themeChanged.emit(cur)


_THEME_MANAGER: Optional[ThemeManager] = None


def theme_manager() -> ThemeManager:
    """Singleton :class:`ThemeManager` (created lazily; needs a QApplication for auto mode)."""
    global _THEME_MANAGER
    if _THEME_MANAGER is None:
        _THEME_MANAGER = ThemeManager()
    return _THEME_MANAGER


def theme_mode() -> str:
    """Current chosen mode: ``'auto'``, ``'dark'`` or ``'light'``."""
    return theme_manager().mode()


def set_theme_mode(mode, persist: bool = True) -> str:
    """Set the mode (accepts auto/dark/light, Sombre/Clair, bool). Returns resolved theme."""
    return theme_manager().set_mode(mode, persist)


def resolved_theme() -> str:
    """Effective theme: ``'dark'`` or ``'light'`` (auto resolved against the QGIS palette)."""
    return theme_manager().resolved()


def is_dark_theme() -> bool:
    return theme_manager().is_dark()


def current_tokens() -> Dict[str, str]:
    """Tokens of the effective theme (use this instead of reading palettes)."""
    return theme_manager().tokens()


def connect_theme_changed(slot) -> None:
    """Connect ``slot(resolved: str)`` to the live-restyle signal."""
    theme_manager().themeChanged.connect(slot)


# ---------------------------------------------------------------------------
# Font helpers (MASTER_DESIGN_SYSTEM.md §1.2)
# ---------------------------------------------------------------------------

def _make_font(families, spec) -> QFont:
    size, weight = spec
    f = QFont()
    try:
        f.setFamilies(list(families))
    except Exception:
        f.setFamily(families[0])
    f.setPointSizeF(float(size))
    if weight == "bold":
        f.setBold(True)
    elif weight == "semibold":
        try:
            f.setWeight(qenum(QFont, "Weight", "DemiBold"))
        except Exception:
            f.setBold(True)
    return f


def ui_font(size_role: str = "base") -> QFont:
    """UI font (Segoe UI / Inter). Roles: tab, ribbon_button, panel_title, panel, status, base."""
    return _make_font(_UI_FAMILIES, UI_FONT_ROLES.get(size_role, UI_FONT_ROLES["base"]))


def mono_font(size_role: str = "base") -> QFont:
    """Monospace font (Consolas / Cascadia Mono). Roles: coords, cli, dyn, base."""
    f = _make_font(_MONO_FAMILIES, MONO_FONT_ROLES.get(size_role, MONO_FONT_ROLES["base"]))
    try:
        f.setStyleHint(qenum(QFont, "StyleHint", "Monospace"))
    except Exception:
        pass
    return f


# ---------------------------------------------------------------------------
# Per-role QSS snippets (use these instead of inline hard-coded colours)
# Each returns complete rules for ``selector`` (default: the widget class given),
# meant for ``widget.setStyleSheet(snippet)``. ``t`` is a token dict from
# tokens()/current_tokens(). Re-call them on ``themeChanged``.
# ---------------------------------------------------------------------------

def status_toggle_qss(t: Dict[str, str], checked: bool = False, selector: str = "QToolButton") -> str:
    """Status-bar toggle (OSNAP/ORTHO/...): dim idle, accent_soft fill + accent border when checked."""
    t = _resolve_tokens(t)
    if checked:
        body = (f"color: {t['accent_soft_text']}; background: {t['accent_soft']}; "
                f"border: 1px solid {t['accent']}; font-weight: 600;")
    else:
        body = f"color: {t['dim']}; background: transparent; border: 1px solid transparent;"
    return (
        f"{selector} {{ {body} border-radius: 2px; padding: 1px 5px; font-size: 8pt; }}\n"
        f"{selector}:hover {{ color: {t['text']}; background: {t['hover']}; "
        f"border-color: {t['border_strong']}; }}\n"
        f"{selector}:disabled {{ color: {t['disabled']}; background: transparent; "
        f"border-color: transparent; }}\n"
    )


def pill_button_qss(t: Dict[str, str], checked: bool = False, selector: str = "QPushButton") -> str:
    """Rounded text pill / option button (CLI ``[Option]`` pills, mode buttons)."""
    t = _resolve_tokens(t)
    if checked:
        body = (f"color: {t['accent_text']}; background: {t['accent']}; "
                f"border: 1px solid {t['accent_hover']};")
    else:
        body = (f"color: {t['cli_keyword']}; background: {t['accent_soft']}; "
                f"border: 1px solid {t['accent']};")
    return (
        f"{selector} {{ {body} border-radius: 2px; padding: 1px 6px; "
        f"font-weight: 600; font-size: 8pt; }}\n"
        f"{selector}:hover {{ color: {t['accent_text']}; background: {t['accent']}; "
        f"border-color: {t['accent_hover']}; }}\n"
        f"{selector}:pressed {{ background: {t['pressed']}; }}\n"
        f"{selector}:disabled {{ color: {t['disabled']}; background: {t['panel']}; "
        f"border-color: {t['border']}; }}\n"
    )


def option_button_qss(t: Dict[str, str], selector: str = "QPushButton") -> str:
    """Alias of :func:`pill_button_qss` (unchecked) for ``[Option]`` buttons."""
    return pill_button_qss(t, False, selector)


def badge_qss(t: Dict[str, str], kind: str = "neutral", selector: str = "QLabel") -> str:
    """Rounded badge label. kind: neutral | accent | ok | warn | error."""
    t = _resolve_tokens(t)
    if kind == "accent":
        fg, bg, bd = t["accent_soft_text"], t["accent_soft"], t["accent"]
    elif kind in ("ok", "warn", "error"):
        fg, bg, bd = t[kind], t["panel"], t[kind]
    else:
        fg, bg, bd = t["text"], t["target_badge_bg"], t["target_badge_border"]
    return (f"{selector} {{ color: {fg}; background: {bg}; border: 1px solid {bd}; "
            f"border-radius: 12px; padding: 2px 10px; font-weight: 500; }}\n")


def coords_label_qss(t: Dict[str, str], selector: str = "QLabel") -> str:
    """Monospace coordinate read-out label."""
    t = _resolve_tokens(t)
    return (f"{selector} {{ color: {t['text']}; background: transparent; "
            f"font-family: {CAD_TYPOGRAPHY['mono_family']}; font-size: 9pt; "
            f"font-weight: 700; padding: 0px 6px; }}\n")


def overlay_qss(t: Dict[str, str], selector: str = "QFrame", radius: int = 4) -> str:
    """Floating overlay (CLI / NavBar / Dynamic Input HUD): translucent bg + 1px overlay border."""
    t = _resolve_tokens(t)
    return (f"{selector} {{ background: {t['overlay_bg']}; border: 1px solid {t['overlay_border']}; "
            f"border-radius: {int(radius)}px; color: {t['text']}; }}\n")


def combo_qss(t: Dict[str, str], selector: str = "QComboBox") -> str:
    """Compact combo box including its popup list (no white popup in Dark)."""
    t = _resolve_tokens(t)
    return (
        f"{selector} {{ color: {t['text']}; background: {t['panel']}; border: 1px solid {t['border']}; "
        f"border-radius: 2px; padding: 0px 18px 0px 5px; min-height: 20px; font-size: 8pt; }}\n"
        f"{selector}:hover {{ border-color: {t['accent']}; }}\n"
        f"{selector}::drop-down {{ border: none; width: 16px; background: transparent; }}\n"
        f"{selector}::down-arrow {{ image: {glyph_url('chevron_down', t['dim'])}; width: 10px; height: 10px; }}\n"
        f"{selector} QAbstractItemView {{ background: {t['panel']}; color: {t['text']}; "
        f"border: 1px solid {t['border_strong']}; outline: none; "
        f"selection-background-color: {t['accent']}; selection-color: {t['accent_text']}; }}\n"
    )


def completer_popup_qss(t: Dict[str, str]) -> str:
    """For ``QCompleter.popup().setStyleSheet(...)`` (CLI command completer)."""
    t = _resolve_tokens(t)
    return (
        f"QListView {{ background: {t['panel']}; color: {t['text']}; "
        f"border: 1px solid {t['border_strong']}; outline: none; "
        f"font-family: {CAD_TYPOGRAPHY['mono_family']}; font-size: 9pt; }}\n"
        f"QListView::item {{ padding: 3px 8px; }}\n"
        f"QListView::item:hover {{ background: {t['hover']}; }}\n"
        f"QListView::item:selected {{ background: {t['accent']}; color: {t['accent_text']}; }}\n"
        + _scrollbar_qss(t, "")
    )


def mode_button_qss(t: Dict[str, str], checked: bool = False, selector: str = "QToolButton") -> str:
    """Alias of :func:`status_toggle_qss` (former ``MODE_BUTTON_STYLE``)."""
    return status_toggle_qss(t, checked, selector)


# ---------------------------------------------------------------------------
# Shared "no grey / no white" rule blocks, scope-prefixed
# ---------------------------------------------------------------------------

def _scoped(scope: str, selectors: str) -> str:
    """Prefix every comma-separated selector with ``scope`` (descendant)."""
    if not scope:
        return selectors
    return ",\n".join(f"{scope} {s.strip()}" for s in selectors.split(","))


def _scrollbar_qss(t: Dict[str, str], scope: str) -> str:
    S = lambda s: _scoped(scope, s)  # noqa: E731
    out = []
    for orient, dim, hdim in (("vertical", "width", "min-height"), ("horizontal", "height", "min-width")):
        out.append(
            f"{S(f'QScrollBar:{orient}')} {{ background: {t['base']}; {dim}: 10px; margin: 0px; border: none; }}\n"
            f"{S(f'QScrollBar::handle:{orient}')} {{ background: {t['border_strong']}; {hdim}: 24px; "
            f"border-radius: 3px; margin: 2px; }}\n"
            f"{S(f'QScrollBar::handle:{orient}:hover')} {{ background: {t['accent']}; }}\n"
            f"{S(f'QScrollBar::add-line:{orient}, QScrollBar::sub-line:{orient}')} "
            f"{{ {'height' if orient == 'vertical' else 'width'}: 0px; background: none; border: none; }}\n"
            f"{S(f'QScrollBar::add-page:{orient}, QScrollBar::sub-page:{orient}')} {{ background: none; }}\n"
        )
    out.append(f"{S('QAbstractScrollArea::corner')} {{ background: {t['base']}; border: none; }}\n")
    return "".join(out)


def _common_widgets_qss(t: Dict[str, str], scope: str = "") -> str:
    """Rules for generic widgets so nothing falls back to Qt grey/white. Scope = ancestor selector."""
    S = lambda s: _scoped(scope, s)  # noqa: E731
    is_dark = bool(t["is_dark"])
    pop_bg = t["window"] if is_dark else "#FFFFFF"
    ui_family = CAD_TYPOGRAPHY["ui_family"]
    return (
        f"{S('QToolTip')} {{ background: {t['base'] if is_dark else '#FFFFFF'}; color: {t['text']}; "
        f"border: 1px solid {t['border_strong']}; padding: 3px 6px; font-family: {ui_family}; font-size: 8.5pt; }}\n"
        f"{S('QMenu')} {{ background: {pop_bg}; color: {t['text']}; border: 1px solid {t['border_strong']}; padding: 4px 2px; }}\n"
        f"{S('QMenu::item')} {{ padding: 5px 24px 5px 12px; border-radius: 2px; background: transparent; }}\n"
        f"{S('QMenu::item:selected')} {{ background: {t['accent']}; color: {t['accent_text']}; }}\n"
        f"{S('QMenu::item:disabled')} {{ color: {t['disabled']}; background: transparent; }}\n"
        f"{S('QMenu::separator')} {{ height: 1px; background: {t['border']}; margin: 4px 8px; }}\n"
        f"{S('QMenuBar')} {{ background: {t['base']}; color: {t['text']}; }}\n"
        f"{S('QMenuBar::item:selected')} {{ background: {t['hover']}; }}\n"
        f"{S('QToolBar')} {{ background: {t['window']}; border: none; spacing: 2px; }}\n"
        f"{S('QStatusBar')} {{ background: {t['base']}; color: {t['dim']}; border: none; }}\n"
        f"{S('QSplitter::handle')} {{ background: {t['border']}; }}\n"
        f"{S('QSplitter::handle:hover')} {{ background: {t['accent']}; }}\n"
        f"{S('QAbstractItemView')} {{ background: {t['window']}; alternate-background-color: {t['alt_row']}; "
        f"color: {t['text']}; selection-background-color: {t['accent_soft']}; "
        f"selection-color: {t['accent_soft_text']}; outline: none; }}\n"
        f"{S('QTableCornerButton::section')} {{ background: {t['panel']}; border: none; "
        f"border-right: 1px solid {t['border']}; border-bottom: 1px solid {t['border']}; }}\n"
        f"{S('QSpinBox, QDoubleSpinBox')} {{ background: {t['input_bg']}; color: {t['text']}; "
        f"border: 1px solid {t['border']}; border-radius: 2px; padding: 1px 4px; }}\n"
        f"{S('QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button')} "
        f"{{ background: {t['panel']}; border: none; width: 14px; }}\n"
        f"{S('QSpinBox::up-button:hover, QSpinBox::down-button:hover, QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover')} "
        f"{{ background: {t['hover']}; }}\n"
        f"{S('QComboBox')} {{ background: {t['panel']}; color: {t['text']}; border: 1px solid {t['border']}; "
        f"border-radius: 2px; padding: 1px 18px 1px 5px; min-height: 18px; }}\n"
        f"{S('QComboBox:hover')} {{ border-color: {t['accent']}; }}\n"
        f"{S('QComboBox::drop-down')} {{ border: none; width: 16px; background: transparent; }}\n"
        f"{S('QComboBox::down-arrow')} {{ image: {glyph_url('chevron_down', t['dim'])}; width: 10px; height: 10px; }}\n"
        f"{S('QToolButton::menu-indicator')} {{ image: {glyph_url('chevron_down', t['dim'])}; width: 9px; height: 9px; "
        f"subcontrol-origin: padding; subcontrol-position: right bottom; }}\n"
        f"{S('QSpinBox::up-arrow, QDoubleSpinBox::up-arrow')} {{ image: {glyph_url('chevron_up', t['dim'])}; width: 8px; height: 8px; }}\n"
        f"{S('QSpinBox::down-arrow, QDoubleSpinBox::down-arrow')} {{ image: {glyph_url('chevron_down', t['dim'])}; width: 8px; height: 8px; }}\n"
        f"{S('QComboBox QAbstractItemView')} {{ background: {t['panel']}; color: {t['text']}; "
        f"border: 1px solid {t['border_strong']}; selection-background-color: {t['accent']}; "
        f"selection-color: {t['accent_text']}; outline: none; }}\n"
        f"{S('QCheckBox, QRadioButton')} {{ color: {t['text']}; background: transparent; spacing: 6px; }}\n"
        f"{S('QCheckBox::indicator, QRadioButton::indicator')} {{ width: 13px; height: 13px; "
        f"background: {t['input_bg']}; border: 1px solid {t['border_strong']}; border-radius: 2px; }}\n"
        f"{S('QCheckBox::indicator:checked')} "
        f"{{ background: {t['accent']}; border-color: {t['accent']}; image: {glyph_url('check', '#FFFFFF')}; }}\n"
        f"{S('QRadioButton::indicator:checked')} "
        f"{{ background: {t['accent']}; border-color: {t['accent']}; image: {glyph_url('dot', '#FFFFFF')}; }}\n"
        f"{S('QTabBar')} {{ background: {t['base']}; }}\n"
        f"{S('QTabBar::tab')} {{ background: {t['base']}; color: {t['dim']}; padding: 4px 10px; "
        f"border: none; border-bottom: 2px solid transparent; }}\n"
        f"{S('QTabBar::tab:hover')} {{ color: {t['text']}; background: {t['hover']}; }}\n"
        f"{S('QTabBar::tab:selected')} {{ color: {t['text_active']}; background: {t['window']}; "
        f"border-bottom: 2px solid {t['accent']}; }}\n"
        f"{S('QTabBar QToolButton')} {{ background: {t['base']}; border: none; }}\n"
        f"{S('QToolButton')} {{ color: {t['text']}; background: transparent; border: 1px solid transparent; "
        f"border-radius: 2px; padding: 1px 4px; }}\n"
        f"{S('QToolButton:hover')} {{ background: {t['hover']}; border-color: {t['border']}; }}\n"
        f"{S('QToolButton:checked')} {{ background: {t['accent_soft']}; border-color: {t['accent']}; }}\n"
        + _scrollbar_qss(t, scope)
    )



# ---------------------------------------------------------------------------
# Stylesheets (scoped so they never leak into the rest of QGIS)
# ---------------------------------------------------------------------------

def studio_stylesheet(t: Dict[str, str]) -> str:
    """
    Complete AutoCAD 2025 Dark / Light stylesheet for CadStudioMainWindow.
    Scoped strictly to CadStudioMainWindow and plugin widget object names so
    it never leaks into the rest of QGIS.
    """
    t = _resolve_tokens(t)
    ui_font = CAD_TYPOGRAPHY["ui_family"]
    mono_font = CAD_TYPOGRAPHY["mono_family"]
    is_dark = bool(t["is_dark"])

    input_bg = t["input_bg"]
    alt_row = t["alt_row"]
    row_grid = t["row_grid"]
    active_txt = t["text_active"]
    soft_txt = t["accent_soft_text"]
    disabled_txt = t["faint"]
    tooltip_bg = t["base"] if is_dark else "#FFFFFF"
    menu_bg = t["window"] if is_dark else "#FFFFFF"
    app_hover_border = "#FCA5A5" if is_dark else "#B91C1C"

    return _common_widgets_qss(t, "") + f"""
/* ---------- Studio Main Window, Central Chrome & Zero-Grey Baseline ---------- */
QMainWindow#CadStudioMainWindow {{
    background: {t['base']};
    color: {t['text']};
    font-family: {ui_font};
    font-size: 8.5pt;
}}
QMainWindow#CadStudioMainWindow::separator {{
    background: {t['border']};
    width: 1px;
    height: 1px;
}}
QMainWindow#CadStudioMainWindow::separator:hover {{
    background: {t['accent']};
}}
QWidget#CadStudioCentral {{
    background: {t['base']};
    color: {t['text']};
}}
QMainWindow#CadStudioMainWindow QStackedWidget {{
    background: {t['base']};
    color: {t['text']};
}}
QMainWindow#CadStudioMainWindow QSplitter::handle {{
    background: {t['border']};
}}
QMainWindow#CadStudioMainWindow QSplitter::handle:hover {{
    background: {t['accent']};
}}
QMainWindow#CadStudioMainWindow QDialog,
QMainWindow#CadStudioMainWindow QMessageBox {{
    background: {t['window']};
    color: {t['text']};
    font-family: {ui_font};
    font-size: 8.5pt;
}}
QMainWindow#CadStudioMainWindow QLabel {{
    color: {t['text']};
    background: transparent;
}}
QMainWindow#CadStudioMainWindow QGroupBox {{
    background: {t['panel']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 3px;
    margin-top: 8px;
    padding-top: 6px;
    font-weight: 600;
}}
QMainWindow#CadStudioMainWindow QGroupBox::title {{
    subcontrol-origin: margin;
    left: 8px;
    padding: 0px 4px;
    color: {t['dim']};
}}

/* ---------- Menus & Tooltips ---------- */
QMainWindow#CadStudioMainWindow QMenu {{
    background: {menu_bg};
    color: {t['text']};
    border: 1px solid {t['border_strong']};
    padding: 4px 2px;
    font-family: {ui_font};
    font-size: 8.5pt;
}}
QMainWindow#CadStudioMainWindow QMenu::item {{
    padding: 5px 24px 5px 12px;
    border-radius: 2px;
    background: transparent;
}}
QMainWindow#CadStudioMainWindow QMenu::item:selected {{
    background: {t['accent']};
    color: {t['accent_text']};
}}
QMainWindow#CadStudioMainWindow QMenu::item:disabled {{
    color: {disabled_txt};
}}
QMainWindow#CadStudioMainWindow QMenu::separator {{
    height: 1px;
    background: {t['border']};
    margin: 4px 8px;
}}
QMainWindow#CadStudioMainWindow QToolTip {{
    background: {tooltip_bg};
    color: {t['text']};
    border: 1px solid {t['border_strong']};
    padding: 4px 8px;
    font-family: {ui_font};
    font-size: 8.5pt;
}}

/* ---------- Generic Inputs, Buttons, Views (No White Panels / No Qt Grey) ---------- */
QMainWindow#CadStudioMainWindow QLineEdit,
QMainWindow#CadStudioMainWindow QSpinBox,
QMainWindow#CadStudioMainWindow QDoubleSpinBox,
QMainWindow#CadStudioMainWindow QPlainTextEdit,
QMainWindow#CadStudioMainWindow QTextEdit {{
    background: {input_bg};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 2px;
    padding: 2px 6px;
    selection-background-color: {t['accent']};
    selection-color: {t['accent_text']};
    font-family: {ui_font};
    font-size: 8.5pt;
}}
QMainWindow#CadStudioMainWindow QLineEdit:focus,
QMainWindow#CadStudioMainWindow QSpinBox:focus,
QMainWindow#CadStudioMainWindow QDoubleSpinBox:focus,
QMainWindow#CadStudioMainWindow QPlainTextEdit:focus,
QMainWindow#CadStudioMainWindow QTextEdit:focus {{
    border-color: {t['accent']};
}}
QMainWindow#CadStudioMainWindow QLineEdit:disabled,
QMainWindow#CadStudioMainWindow QComboBox:disabled,
QMainWindow#CadStudioMainWindow QPushButton:disabled,
QMainWindow#CadStudioMainWindow QToolButton:disabled {{
    color: {disabled_txt};
}}
QMainWindow#CadStudioMainWindow QPushButton {{
    background: {t['panel']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 2px;
    padding: 3px 10px;
    font-family: {ui_font};
    font-size: 8.5pt;
}}
QMainWindow#CadStudioMainWindow QPushButton:hover {{
    background: {t['hover']};
    border-color: {t['accent']};
    color: {active_txt};
}}
QMainWindow#CadStudioMainWindow QPushButton:pressed {{
    background: {t['accent_soft']};
    border-color: {t['accent']};
    color: {soft_txt};
}}
QMainWindow#CadStudioMainWindow QCheckBox,
QMainWindow#CadStudioMainWindow QRadioButton {{
    color: {t['text']};
    background: transparent;
    spacing: 6px;
}}
QMainWindow#CadStudioMainWindow QCheckBox::indicator,
QMainWindow#CadStudioMainWindow QRadioButton::indicator {{
    width: 14px;
    height: 14px;
    border: 1px solid {t['border_strong']};
    background: {input_bg};
    border-radius: 2px;
}}
QMainWindow#CadStudioMainWindow QRadioButton::indicator {{
    border-radius: 7px;
}}
QMainWindow#CadStudioMainWindow QCheckBox::indicator:checked,
QMainWindow#CadStudioMainWindow QRadioButton::indicator:checked {{
    background: {t['accent']};
    border-color: {t['accent']};
    image: {glyph_url('check', '#FFFFFF')};
}}
QMainWindow#CadStudioMainWindow QRadioButton::indicator:checked {{
    image: {glyph_url('dot', '#FFFFFF')};
}}
QMainWindow#CadStudioMainWindow QTabWidget::pane {{
    background: {t['window']};
    border: 1px solid {t['border']};
}}
QMainWindow#CadStudioMainWindow QTabBar::tab {{
    background: {t['base']};
    color: {t['dim']};
    border: 1px solid {t['border']};
    border-bottom: none;
    padding: 4px 10px;
    font-size: 8pt;
}}
QMainWindow#CadStudioMainWindow QTabBar::tab:selected {{
    background: {t['window']};
    color: {active_txt};
    border-top: 2px solid {t['accent']};
    font-weight: 600;
}}
QMainWindow#CadStudioMainWindow QAbstractScrollArea {{
    background: {t['window']};
}}
QMainWindow#CadStudioMainWindow QAbstractScrollArea::corner {{
    background: {t['base']};
    border: none;
}}

/* ---------- Global Scrollbars & Thin Scrollbars ---------- */
QMainWindow#CadStudioMainWindow QScrollBar:vertical {{
    background: {t['base']};
    width: 10px;
    margin: 0px;
    border: none;
}}
QMainWindow#CadStudioMainWindow QScrollBar::handle:vertical {{
    background: {t['border_strong']};
    min-height: 24px;
    border-radius: 3px;
    margin: 2px;
}}
QMainWindow#CadStudioMainWindow QScrollBar::handle:vertical:hover {{
    background: {t['accent']};
}}
QMainWindow#CadStudioMainWindow QScrollBar::add-line:vertical,
QMainWindow#CadStudioMainWindow QScrollBar::sub-line:vertical,
QMainWindow#CadStudioMainWindow QScrollBar::add-page:vertical,
QMainWindow#CadStudioMainWindow QScrollBar::sub-page:vertical {{
    height: 0px;
    background: transparent;
}}
QMainWindow#CadStudioMainWindow QScrollBar:horizontal {{
    background: {t['base']};
    height: 10px;
    margin: 0px;
    border: none;
}}
QMainWindow#CadStudioMainWindow QScrollBar::handle:horizontal {{
    background: {t['border_strong']};
    min-width: 24px;
    border-radius: 3px;
    margin: 2px;
}}
QMainWindow#CadStudioMainWindow QScrollBar::handle:horizontal:hover {{
    background: {t['accent']};
}}
QMainWindow#CadStudioMainWindow QScrollBar::add-line:horizontal,
QMainWindow#CadStudioMainWindow QScrollBar::sub-line:horizontal,
QMainWindow#CadStudioMainWindow QScrollBar::add-page:horizontal,
QMainWindow#CadStudioMainWindow QScrollBar::sub-page:horizontal {{
    width: 0px;
    background: transparent;
}}
QScrollArea#CadThinScroll {{
    background: transparent;
    border: none;
}}
QScrollArea#CadThinScroll > QWidget > QWidget {{
    background: transparent;
}}
QScrollArea#CadThinScroll QScrollBar:horizontal {{
    height: 4px;
    background: transparent;
    border: none;
    margin: 0px;
}}
QScrollArea#CadThinScroll QScrollBar::handle:horizontal {{
    background: {t['border_strong']};
    min-width: 24px;
    border-radius: 2px;
}}
QScrollArea#CadThinScroll QScrollBar::handle:horizontal:hover {{
    background: {t['accent']};
}}
QScrollArea#CadThinScroll QScrollBar::add-line:horizontal,
QScrollArea#CadThinScroll QScrollBar::sub-line:horizontal {{
    width: 0px;
    height: 0px;
}}

/* ---------- Ribbon Top Chrome & Application "A" Button ---------- */
QWidget#CadRibbonWidget {{
    background: {t['window']};
    border-bottom: 1px solid {t['border']};
    font-family: {ui_font};
    font-size: 8.5pt;
}}
QFrame#CadRibbonTopBar {{
    background: {t['base']};
    border-bottom: 1px solid {t['border']};
}}
QWidget#CadRibbonWidget QToolButton#CadAppButton {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {t['app_red_top']}, stop:1 {t['app_red_bot']});
    color: #FFFFFF;
    border: 1px solid {t['app_red_border']};
    border-radius: 2px;
    padding: 0px 6px;
    font-family: {ui_font};
    font-size: 11pt;
    font-weight: 800;
}}
QWidget#CadRibbonWidget QToolButton#CadAppButton:hover {{
    background: {t['app_red_hover']};
    border-color: {app_hover_border};
    color: #FFFFFF;
}}
QWidget#CadRibbonWidget QToolButton#CadAppButton:pressed {{
    background: {t['app_red_pressed']};
    color: #FFFFFF;
}}
QWidget#CadRibbonWidget QToolButton#CadAppButton::menu-indicator {{
    image: none;
    width: 0px;
}}

/* ---------- Ribbon Tab Strip ---------- */
QFrame#CadRibbonTabBar {{
    background: {t['base']};
    border-bottom: 1px solid {t['border']};
}}
QPushButton#RibbonTab, QToolButton#RibbonTab {{
    color: {t['dim']};
    background: transparent;
    border: 1px solid transparent;
    border-bottom: none;
    border-top-left-radius: 2px;
    border-top-right-radius: 2px;
    padding: 5px 13px 4px 13px;
    font-family: {ui_font};
    font-weight: 600;
    font-size: 8.5pt;
}}
QPushButton#RibbonTab:hover, QToolButton#RibbonTab:hover {{
    color: {t['text']};
    background: {t['hover']};
}}
QPushButton#RibbonTab:checked, QToolButton#RibbonTab:checked {{
    color: {active_txt};
    background: {t['window']};
    border-top: 2px solid {t['accent']};
    border-left: 1px solid {t['border']};
    border-right: 1px solid {t['border']};
    border-bottom: 1px solid {t['window']};
}}

/* ---------- Ribbon Pages, Panels & Split-Buttons ---------- */
QWidget#CadRibbonPage {{
    background: {t['window']};
}}
QFrame#CadRibbonPanel {{
    background: {t['panel']};
    border: 1px solid {t['border']};
    border-radius: 2px;
    padding: 0px;
    margin: 0px 1px;
}}
QLabel#PanelTitle {{
    background: {t['panel_title_bg']};
    border-top: 1px solid {t['border']};
    color: {t['dim']};
    font-family: {ui_font};
    font-size: 10px;
    font-weight: 500;
    padding: 0px 4px;
}}
QLabel#PanelTitle:hover {{
    color: {t['text']};
    background: {t['hover']};
}}
QWidget#CadRibbonWidget QToolButton {{
    color: {t['text']};
    background: transparent;
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 2px 4px;
    margin: 0px;
    font-family: {ui_font};
    font-size: 8pt;
}}
QWidget#CadRibbonWidget QToolButton:hover {{
    background: {t['hover']};
    border-color: {t['accent']};
    color: {active_txt};
}}
QWidget#CadRibbonWidget QToolButton:pressed {{
    background: {t['accent_soft']};
    border-color: {t['accent']};
    color: {soft_txt};
}}
QWidget#CadRibbonWidget QToolButton:checked {{
    background: {t['accent_soft']};
    border-color: {t['accent']};
    color: {soft_txt};
}}
QWidget#CadRibbonWidget QToolButton::menu-indicator {{
    image: none;
    width: 0px;
}}
QWidget#CadRibbonWidget QToolButton[popupMode="1"] {{
    padding-right: 14px;
}}
QWidget#CadRibbonWidget QToolButton[popupMode="1"]::menu-button {{
    border: none;
    border-left: 1px solid transparent;
    width: 13px;
    background: transparent;
    border-top-right-radius: 2px;
    border-bottom-right-radius: 2px;
}}
QWidget#CadRibbonWidget QToolButton[popupMode="1"]::menu-button:hover {{
    border-left: 1px solid {t['border_strong']};
    background: {t['hover']};
}}
QWidget#CadRibbonWidget QToolButton[popupMode="1"]::menu-arrow {{
    image: {glyph_url('chevron_down', t['dim'])};
    width: 9px;
    height: 9px;
}}
QLabel#RibbonTitle {{
    color: {t['dim']};
    font-family: {ui_font};
    font-weight: 600;
    font-size: 8.5pt;
}}
QFrame#RibbonSeparator {{
    color: {t['border']};
    background: {t['border']};
    max-width: 1px;
}}

/* ---------- ComboBoxes (Crisp AutoCAD Chevron Arrow Everywhere) ---------- */
QMainWindow#CadStudioMainWindow QComboBox {{
    color: {t['text']};
    background: {input_bg};
    border: 1px solid {t['border']};
    border-radius: 2px;
    padding: 1px 20px 1px 6px;
    min-height: 20px;
    font-family: {ui_font};
    font-size: 8pt;
}}
QMainWindow#CadStudioMainWindow QComboBox:hover {{
    border-color: {t['accent']};
}}
QMainWindow#CadStudioMainWindow QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 16px;
    border: none;
    border-left: 1px solid transparent;
    background: transparent;
}}
QMainWindow#CadStudioMainWindow QComboBox::down-arrow {{
    image: {glyph_url('chevron_down', t['dim'])};
    width: 10px;
    height: 10px;
}}
QMainWindow#CadStudioMainWindow QComboBox QAbstractItemView {{
    background: {menu_bg};
    color: {t['text']};
    selection-background-color: {t['accent']};
    selection-color: {t['accent_text']};
    border: 1px solid {t['border_strong']};
    outline: none;
}}
QComboBox#combo_workspace {{
    border: 1px solid {t['border']};
    border-radius: 2px;
    background: {t['panel']};
    color: {t['text']};
    padding: 1px 20px 1px 8px;
    min-height: 20px;
    font-size: 8pt;
    font-weight: 500;
}}
QComboBox#combo_workspace:hover {{
    background: {t['hover']};
    border-color: {t['accent']};
    color: {active_txt};
}}
QComboBox#combo_search {{
    background: {input_bg};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 2px;
    padding: 1px 20px 1px 8px;
    min-height: 20px;
    font-size: 8pt;
}}

/* ---------- Drawing / File Tabs & Model/Layout Tabs ---------- */
QFrame#CadDrawingTabBar {{
    background: {t['base']};
    border: none;
    border-bottom: 1px solid {t['border']};
}}
QFrame#CadLayoutTabBar {{
    background: {t['base']};
    border: none;
    border-top: 1px solid {t['border']};
}}
QFrame#CadDrawingTabBar QPushButton {{
    color: {t['dim']};
    background: {t['window']};
    border: 1px solid {t['border']};
    border-bottom: none;
    border-top-left-radius: 3px;
    border-top-right-radius: 3px;
    padding: 2px 10px;
    margin: 2px 1px 0px 1px;
    font-size: 8pt;
}}
QFrame#CadDrawingTabBar QPushButton:hover {{
    color: {t['text']};
    background: {t['hover']};
}}
QFrame#CadDrawingTabBar QPushButton:checked {{
    color: {active_txt};
    background: {t['canvas'] if t['canvas'] else t['panel']};
    border-top: 2px solid {t['accent']};
    border-left: 1px solid {t['border_strong']};
    border-right: 1px solid {t['border_strong']};
    border-bottom: none;
    font-weight: 600;
}}
QFrame#CadDrawingTabBar QPushButton#BtnFileTabAdd,
QFrame#CadLayoutTabBar QPushButton#BtnLayoutTabAdd {{
    background: transparent;
    border: none;
    color: {t['dim']};
    font-size: 13px;
    font-weight: bold;
    padding: 0px 4px;
    margin: 2px 2px 0px 2px;
}}
QFrame#CadDrawingTabBar QPushButton#BtnFileTabAdd:hover,
QFrame#CadLayoutTabBar QPushButton#BtnLayoutTabAdd:hover {{
    background: {t['hover']};
    color: {active_txt};
    border-radius: 3px;
}}
QFrame#CadDrawingTabBar QToolButton#BtnFileTabClose {{
    background: transparent;
    border: none;
    color: {t['dim']};
    padding: 0px 2px;
    font-size: 8pt;
}}
QFrame#CadDrawingTabBar QToolButton#BtnFileTabClose:hover {{
    color: {t['error']};
    background: {t['hover']};
    border-radius: 2px;
}}
QFrame#CadLayoutTabBar QPushButton {{
    color: {t['dim']};
    background: transparent;
    border: 1px solid transparent;
    border-bottom-left-radius: 3px;
    border-bottom-right-radius: 3px;
    padding: 2px 10px;
    margin: 0px 1px 2px 1px;
    font-size: 8pt;
}}
QFrame#CadLayoutTabBar QPushButton:hover {{
    color: {t['text']};
    background: {t['hover']};
}}
QFrame#CadLayoutTabBar QPushButton:checked {{
    color: {active_txt};
    background: {t['panel']};
    border-bottom: 2px solid {t['accent']};
    border-left: 1px solid {t['border']};
    border-right: 1px solid {t['border']};
    border-top: none;
    font-weight: 600;
}}

/* ---------- Start Page (Optional Start Tab View) ---------- */
QWidget#CadStartPage {{
    background: {t['canvas']};
    color: {t['text']};
}}
QFrame#CadStartCard {{
    background: {t['panel']};
    border: 1px solid {t['border']};
    border-radius: 4px;
}}
QLabel#CadStartTitle {{
    color: {t['text']};
    font-size: 14pt;
    font-weight: 700;
}}
QLabel#CadStartSubtitle {{
    color: {t['dim']};
    font-size: 9pt;
}}
QPushButton#CadStartAction {{
    background: {t['panel']};
    color: {t['text']};
    border: 1px solid {t['border_strong']};
    border-radius: 3px;
    padding: 8px 14px;
    font-weight: 600;
    text-align: left;
}}
QPushButton#CadStartAction:hover {{
    background: {t['accent_soft']};
    border-color: {t['accent']};
    color: {soft_txt};
}}

/* ---------- Status Bar ---------- */
QStatusBar#CadStudioStatusBar {{
    background: {t['base']};
    border: none;
    padding: 0px;
}}
QStatusBar#CadStudioStatusBar::item {{ border: none; }}
QFrame#CadModernStatusBar {{
    background: {t['base']};
    border-top: 1px solid {t['border']};
}}
QFrame#CadModernStatusBar QLabel {{
    color: {t['dim']};
}}
QFrame#StatusBarBarSeparator {{
    background: {t['border']};
    color: {t['border']};
    max-width: 1px;
}}
QLabel#CoordsLabel {{
    color: {t['text']};
    font-family: {mono_font};
    font-size: 8.5pt;
    padding: 0px 6px;
}}
QLabel#CrsBadge, QToolButton#CrsButton {{
    color: {t['text']};
    background: transparent;
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 1px 6px;
    font-size: 8pt;
}}
QToolButton#CrsButton:hover {{
    background: {t['hover']};
    border-color: {t['border_strong']};
}}
QLabel#TargetLayerBadge {{
    color: {t['text']};
    background: {t['target_badge_bg']};
    border: 1px solid {t['target_badge_border']};
    border-radius: 12px;
    padding: 2px 10px;
    font-weight: 500;
}}
QLabel#TargetLayerBadge[warn="true"] {{ color: {t['warn']}; }}
QLabel#CmdPromptLabel {{ color: {t['accent']}; padding: 0px 6px; }}
QFrame#CadModernStatusBar QToolButton {{
    color: {t['dim']};
    background: transparent;
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 1px 5px;
    font-size: 8pt;
}}
QFrame#CadModernStatusBar QToolButton:hover {{
    color: {t['text']};
    background: {t['hover']};
    border-color: {t['border_strong']};
}}
QFrame#CadModernStatusBar QToolButton:checked {{
    color: {soft_txt};
    background: {t['accent_soft']};
    border: 1px solid {t['accent']};
    font-weight: 600;
}}
QFrame#CadModernStatusBar QComboBox {{
    color: {t['text']};
    background: {t['panel']};
    border: 1px solid {t['border']};
    border-radius: 2px;
    padding: 0px 18px 0px 5px;
    min-height: 20px;
    font-size: 8pt;
}}
QFrame#CadModernStatusBar QComboBox:hover {{
    border-color: {t['accent']};
}}

/* ---------- In-Canvas Overlays (Sleek AutoCAD Borderless Viewport HUD) ---------- */
QWidget#CadCanvasHud {{
    background: transparent;
    border: none;
}}
QWidget#CadCanvasHud QToolButton {{
    color: {t['hud_text']};
    background: transparent;
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 1px 4px;
    font-family: {ui_font};
    font-size: 8.5pt;
    font-weight: 500;
}}
QWidget#CadCanvasHud QToolButton:hover {{
    color: {active_txt};
    background: {t['hud_hover_bg']};
    border-color: {t['accent']};
}}
QWidget#CadCanvasHud QToolButton::menu-indicator {{
    image: none;
    width: 0px;
}}

/* ---------- Vertical Navigation Bar (Right Edge of Canvas) ---------- */
QFrame#CadNavBar {{
    background: {t['overlay_bg']};
    border: 1px solid {t['overlay_border']};
    border-radius: 3px;
}}
QFrame#CadNavBar QToolButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 3px;
}}
QFrame#CadNavBar QToolButton:hover {{
    background: {t['hover']};
    border-color: {t['accent']};
}}
QFrame#CadNavBar QToolButton:pressed {{
    background: {t['accent_soft']};
    border-color: {t['accent']};
}}

/* ---------- Floating Command Line & Autocomplete ---------- */
QFrame#CadFloatingCommandLine {{
    background: {t['cli_bg']};
    border: 1px solid {t['border_strong']};
    border-radius: 4px;
}}
QFrame#CadFloatingCommandLine[active="true"] {{
    border: 1px solid {t['accent']};
}}
QTextEdit#CliHistory {{
    background: {t['cli_history_bg']};
    color: {t['dim']};
    border: none;
    border-bottom: 1px solid {t['border']};
    border-radius: 2px;
    padding: 2px 4px;
    font-family: {mono_font};
    font-size: 8pt;
}}
QLabel#CliGrip {{
    color: {t['faint']};
    background: transparent;
    font-size: 13px;
    padding: 0px 2px;
}}
QLineEdit#CliInput {{
    background: transparent;
    color: {t['text']};
    border: none;
    padding: 2px 4px;
    font-family: {mono_font};
    font-size: 8.5pt;
    selection-background-color: {t['accent']};
    selection-color: {t['accent_text']};
}}
QLabel#CliPrompt {{
    color: {active_txt};
    background: transparent;
    font-family: {mono_font};
    font-weight: bold;
    padding-left: 4px;
}}
QFrame#CadFloatingCommandLine QToolButton {{
    color: {t['dim']};
    background: transparent;
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 1px 4px;
}}
QFrame#CadFloatingCommandLine QToolButton:hover {{
    color: {active_txt};
    background: {t['hover']};
}}
QToolButton#CliOption,
QPushButton#CliOption {{
    color: {t['cli_keyword']};
    border: 1px solid {t['accent']};
    border-radius: 2px;
    background: {t['accent_soft']};
    padding: 1px 6px;
    font-weight: 600;
    font-size: 8pt;
}}
QToolButton#CliOption:hover,
QPushButton#CliOption:hover {{
    color: {t['accent_text']};
    background: {t['accent']};
    border-color: {t['accent_hover']};
}}
QListView#CliCompleterPopup,
QMainWindow#CadStudioMainWindow QListView {{
    background: {menu_bg};
    color: {t['text']};
    border: 1px solid {t['border_strong']};
    outline: none;
    font-family: {mono_font};
    font-size: 8.5pt;
}}
QListView#CliCompleterPopup::item,
QMainWindow#CadStudioMainWindow QListView::item {{
    padding: 3px 8px;
}}
QListView#CliCompleterPopup::item:selected,
QMainWindow#CadStudioMainWindow QListView::item:selected {{
    background: {t['accent']};
    color: {t['accent_text']};
}}
QListView#CliCompleterPopup::item:hover,
QMainWindow#CadStudioMainWindow QListView::item:hover {{
    background: {t['hover']};
}}

/* ---------- Dynamic Input HUD (Label & Editable Boxes near Cursor) ---------- */
QLabel#CadDynamicInput,
QFrame#CadDynamicInput {{
    color: {t['text']};
    background: {t['dyn_bg']};
    border: 1px solid {t['accent']};
    border-radius: 3px;
    padding: 3px 7px;
    font-family: {mono_font};
    font-size: 8.5pt;
}}
QLabel#CadDynamicInputPrompt {{
    color: {t['dim']};
    background: transparent;
    font-family: {ui_font};
    font-size: 8pt;
}}
QLineEdit#CadDynamicInputField {{
    background: {t['dyn_field_bg']};
    color: {t['text']};
    border: 1px solid {t['border_strong']};
    border-radius: 2px;
    padding: 1px 4px;
    font-family: {mono_font};
    font-size: 8.5pt;
}}
QLineEdit#CadDynamicInputField:focus {{
    background: {t['dyn_field_focus']};
    border-color: {t['accent']};
    color: {soft_txt};
}}
QLineEdit#CadDynamicInputField[locked="true"] {{
    border-color: {t['warn']};
}}

/* ---------- Studio Docks (Layers & Properties Palettes) ---------- */
QMainWindow#CadStudioMainWindow QDockWidget {{
    color: {t['text']};
    background: {t['window']};
    font-family: {ui_font};
    font-size: 8.5pt;
    font-weight: 600;
    titlebar-close-icon: none;
    titlebar-normal-icon: none;
}}
QMainWindow#CadStudioMainWindow QDockWidget::title {{
    background: {t['base']};
    color: {t['text']};
    border-bottom: 1px solid {t['border']};
    padding: 5px 8px;
    text-align: left;
}}
QMainWindow#CadStudioMainWindow QDockWidget > QWidget {{
    background: {t['window']};
    color: {t['text']};
}}
QMainWindow#CadStudioMainWindow QTreeView,
QMainWindow#CadStudioMainWindow QTreeWidget,
QMainWindow#CadStudioMainWindow QTableView,
QMainWindow#CadStudioMainWindow QTableWidget {{
    background: {t['window']};
    alternate-background-color: {alt_row};
    color: {t['text']};
    border: 1px solid {t['border']};
    gridline-color: {row_grid};
    outline: none;
    font-size: 8.5pt;
    show-decoration-selected: 1;
}}
QMainWindow#CadStudioMainWindow QTreeView::branch,
QMainWindow#CadStudioMainWindow QTreeWidget::branch {{
    background: transparent;
}}
QMainWindow#CadStudioMainWindow QTreeView::item,
QMainWindow#CadStudioMainWindow QTreeWidget::item,
QMainWindow#CadStudioMainWindow QTableView::item,
QMainWindow#CadStudioMainWindow QTableWidget::item {{
    padding: 3px 4px;
    border-bottom: 1px solid {row_grid};
}}
QMainWindow#CadStudioMainWindow QTreeView::item:hover,
QMainWindow#CadStudioMainWindow QTreeWidget::item:hover {{
    background: {t['hover']};
}}
QMainWindow#CadStudioMainWindow QTreeView::item:selected,
QMainWindow#CadStudioMainWindow QTreeWidget::item:selected,
QMainWindow#CadStudioMainWindow QTableView::item:selected,
QMainWindow#CadStudioMainWindow QTableWidget::item:selected {{
    background: {t['accent_soft']};
    color: {soft_txt};
    border: none;
}}
QMainWindow#CadStudioMainWindow QHeaderView {{
    background: {t['panel']};
    border: none;
}}
QMainWindow#CadStudioMainWindow QHeaderView::section {{
    background: {t['panel']};
    color: {t['dim']};
    border: none;
    border-right: 1px solid {t['border']};
    border-bottom: 1px solid {t['border']};
    padding: 4px 6px;
    font-size: 8pt;
    font-weight: 600;
}}
QLabel#CadPropHeader {{
    color: {t['text']};
    background: {t['panel']};
    border: 1px solid {t['border']};
    border-radius: 2px;
    padding: 5px 7px;
    font-weight: 600;
    font-size: 8.5pt;
}}
"""


def dock_stylesheet(t: Dict[str, str]) -> str:
    """Stylesheet for docks (used both inside QGIS main window and Studio)."""
    t = _resolve_tokens(t)
    ui_font = CAD_TYPOGRAPHY["ui_family"]
    mono_font = CAD_TYPOGRAPHY["mono_family"]
    alt_row = t["alt_row"]
    row_grid = t["row_grid"]
    soft_txt = t["accent_soft_text"]
    input_bg = t["input_bg"]

    return _common_widgets_qss(t, "") + f"""
QWidget#CadPropMainWidget,
QWidget#CadCliDockMainWidget {{
    background: {t['window']};
    color: {t['text']};
    font-family: {ui_font};
    font-size: 8.5pt;
}}
QLabel#CadPropHeader {{
    color: {t['text']};
    background: {t['panel']};
    border: 1px solid {t['border']};
    border-radius: 2px;
    padding: 5px 7px;
    font-weight: 600;
    font-size: 8.5pt;
}}
QTreeWidget#CadPropTree {{
    background: {t['window']};
    alternate-background-color: {alt_row};
    color: {t['text']};
    border: 1px solid {t['border']};
    outline: none;
    font-size: 8.5pt;
}}
QTreeWidget#CadPropTree::branch {{
    background: transparent;
}}
QTreeWidget#CadPropTree::item {{
    padding: 3px 4px;
    border-bottom: 1px solid {row_grid};
}}
QTreeWidget#CadPropTree::item:hover {{
    background: {t['hover']};
}}
QTreeWidget#CadPropTree::item:selected {{
    background: {t['accent_soft']};
    color: {soft_txt};
}}
QHeaderView {{
    background: {t['panel']};
    border: none;
}}
QHeaderView::section {{
    background: {t['panel']};
    color: {t['dim']};
    border: none;
    border-right: 1px solid {t['border']};
    border-bottom: 1px solid {t['border']};
    padding: 4px 6px;
    font-size: 8pt;
    font-weight: 600;
}}
QPlainTextEdit, QTextEdit {{
    background: {input_bg};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 2px;
    font-family: {mono_font};
    font-size: 8.5pt;
}}
QLineEdit {{
    background: {input_bg};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 2px;
    padding: 2px 6px;
    selection-background-color: {t['accent']};
    selection-color: {t['accent_text']};
}}
QLineEdit:focus {{
    border-color: {t['accent']};
}}
QLabel#CliDockPrompt {{
    color: {t['accent']};
    font-weight: bold;
    background: transparent;
}}
QToolButton#CliOption,
QPushButton#CliOption {{
    color: {t['cli_keyword']};
    border: 1px solid {t['accent']};
    border-radius: 2px;
    background: {t['accent_soft']};
    padding: 1px 6px;
    font-weight: 600;
    font-size: 8pt;
}}
QToolButton#CliOption:hover,
QPushButton#CliOption:hover {{
    color: {t['accent_text']};
    background: {t['accent']};
    border-color: {t['accent_hover']};
}}
QScrollBar:vertical {{
    background: {t['base']};
    width: 10px;
    margin: 0px;
}}
QScrollBar::handle:vertical {{
    background: {t['border_strong']};
    min-height: 24px;
    border-radius: 3px;
    margin: 2px;
}}
QScrollBar::handle:vertical:hover {{
    background: {t['accent']};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""


def popup_stylesheet(t: Dict[str, str]) -> str:
    """
    Stylesheet for top-level popups and auxiliary windows (QCompleter popup,
    F2 expandable text history dialog, floating menus) so they never flash
    white or default Qt grey in Dark mode.
    """
    t = _resolve_tokens(t)
    ui_font = CAD_TYPOGRAPHY["ui_family"]
    mono_font = CAD_TYPOGRAPHY["mono_family"]
    is_dark = bool(t["is_dark"])
    bg = t["window"] if is_dark else "#FFFFFF"

    return _common_widgets_qss(t, "") + f"""
QDialog, QWidget#CadF2HistoryDialog {{
    background: {t['window']};
    color: {t['text']};
    font-family: {ui_font};
    font-size: 8.5pt;
}}
QPlainTextEdit#CliF2History, QTextEdit#CliF2History {{
    background: {t['input_bg']};
    color: {t['text']};
    border: 1px solid {t['border']};
    font-family: {mono_font};
    font-size: 8.5pt;
}}
QListView, QListView#CliCompleterPopup {{
    background: {bg};
    color: {t['text']};
    border: 1px solid {t['border_strong']};
    outline: none;
    font-family: {mono_font};
    font-size: 8.5pt;
}}
QListView::item, QListView#CliCompleterPopup::item {{
    padding: 3px 8px;
}}
QListView::item:hover, QListView#CliCompleterPopup::item:hover {{
    background: {t['hover']};
}}
QListView::item:selected, QListView#CliCompleterPopup::item:selected {{
    background: {t['accent']};
    color: {t['accent_text']};
}}
QMenu {{
    background: {bg};
    color: {t['text']};
    border: 1px solid {t['border_strong']};
    padding: 4px 2px;
    font-family: {ui_font};
    font-size: 8.5pt;
}}
QMenu::item {{
    padding: 5px 24px 5px 12px;
    border-radius: 2px;
}}
QMenu::item:selected {{
    background: {t['accent']};
    color: {t['accent_text']};
}}
QMenu::separator {{
    height: 1px;
    background: {t['border']};
    margin: 4px 8px;
}}
QScrollBar:vertical {{
    background: {t['base']};
    width: 10px;
}}
QScrollBar::handle:vertical {{
    background: {t['border_strong']};
    min-height: 20px;
    border-radius: 3px;
    margin: 2px;
}}
QScrollBar::handle:vertical:hover {{
    background: {t['accent']};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""


def build_cad_stylesheet(dark: Optional[bool] = True) -> str:
    """Convenience alias for building the CAD studio stylesheet (``dark=None`` -> current mode)."""
    return studio_stylesheet(tokens(cad_dark=dark))
