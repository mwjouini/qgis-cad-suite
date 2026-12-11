# -*- coding: utf-8 -*-
"""
AutoCAD-style full-screen crosshair, pickbox, drafting grid, OSNAP glyphs, grips
and tracking guides painted over the QGIS map canvas.

Design rules (MASTER_DESIGN_SYSTEM.md §3):
- Every colour comes from ``ui/cad_theme.py`` tokens. The token set (dark or
  light) follows the real canvas background, so the crosshair stays visible on
  a light canvas.
- The overlay is transparent for mouse events: QgsMapCanvas keeps every click,
  wheel and drag.
- It is cheap: a mouse move only repaints the strips covered by the old and the
  new crosshair (plus the OSNAP glyph / grips that changed). The world-aligned
  drafting grid is rendered once per extent into a cached pixmap and blitted
  into the dirty strips.
"""

import math
import re
from typing import Dict, List, Optional, Tuple

from ..compat import (
    QWidget,
    QPainter,
    QPen,
    QBrush,
    QColor,
    QEvent,
    QFont,
    QFontMetrics,
    QPixmap,
    QPointF,
    QRect,
    QRectF,
    QPolygonF,
    Qt,
    qenum,
    is_deleted,
    tr,
)


# ---------------------------------------------------------------------------
# Theme helpers shared by the canvas overlays (cad_canvas_widgets imports them)
# ---------------------------------------------------------------------------

_RGBA_RE = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+)\s*)?\)", re.I)


def parse_color(value, alpha: Optional[int] = None) -> QColor:
    """QColor from ``#RRGGBB``, ``#AARRGGBB``, a named colour or ``rgba(r, g, b, a)``."""
    if isinstance(value, QColor):
        col = QColor(value)
    else:
        text = str(value or "").strip()
        m = _RGBA_RE.match(text)
        if m:
            a = m.group(4)
            if a is None:
                a_int = 255
            else:
                a_f = float(a)
                a_int = int(round(a_f * 255)) if a_f <= 1.0 and "." in a else int(a_f)
            col = QColor(int(m.group(1)), int(m.group(2)), int(m.group(3)), max(0, min(255, a_int)))
        else:
            col = QColor(text)
            if not col.isValid():
                col = QColor(128, 128, 128)
    if alpha is not None:
        col.setAlpha(max(0, min(255, int(alpha))))
    return col


def theme_tokens(dark: bool) -> Dict[str, str]:
    """Token dict from ``cad_theme.tokens()`` (never raises)."""
    try:
        from . import cad_theme
        return dict(cad_theme.tokens(cad_dark=bool(dark)))
    except Exception:
        return {}


def theme_module():
    """``ui.cad_theme`` module or None."""
    try:
        from . import cad_theme
        return cad_theme
    except Exception:
        return None


def connect_theme_observer(slot) -> bool:
    """Connect ``slot(resolved_theme: str)`` to ``cad_theme`` live-restyle signal when available."""
    ct = theme_module()
    fn = getattr(ct, "connect_theme_changed", None) if ct is not None else None
    if callable(fn):
        try:
            fn(slot)
            return True
        except Exception:
            return False
    return False


def theme_font(role: str = "base", mono: bool = False) -> QFont:
    """Font from ``cad_theme.ui_font()/mono_font()`` with a safe fallback."""
    ct = theme_module()
    fn = getattr(ct, "mono_font" if mono else "ui_font", None) if ct is not None else None
    if callable(fn):
        try:
            return QFont(fn(role))
        except Exception:
            pass
    f = QFont(mono_font_family() if mono else ui_font_family())
    f.setPointSizeF(9.0 if mono else 8.5)
    return f


def canvas_colors() -> Dict[str, str]:
    """Extra drafting colours (origin hairlines ...) published by cad_theme."""
    try:
        from . import cad_theme
        return dict(getattr(cad_theme, "CAD_CANVAS_COLORS", {}) or {})
    except Exception:
        return {}


def tok(t: Dict[str, str], *names: str, alpha: Optional[int] = None) -> QColor:
    """First available token among ``names`` as a QColor."""
    for name in names:
        val = t.get(name)
        if val:
            return parse_color(val, alpha)
    return parse_color(t.get("text", "#808080"), alpha)


def ui_font_family() -> str:
    try:
        from . import cad_theme
        fam = str(getattr(cad_theme, "CAD_TYPOGRAPHY", {}).get("ui_family", ""))
        first = fam.split(",")[0].strip().strip('"').strip("'")
        if first:
            return first
    except Exception:
        pass
    return "Segoe UI"


def mono_font_family() -> str:
    try:
        from . import cad_theme
        fam = str(getattr(cad_theme, "CAD_TYPOGRAPHY", {}).get("mono_family", ""))
        first = fam.split(",")[0].strip().strip('"').strip("'")
        if first:
            return first
    except Exception:
        pass
    return "Consolas"


def color_is_dark(col: QColor) -> bool:
    return col.lightness() < 128


def canvas_is_dark(canvas) -> Optional[bool]:
    """True/False from the canvas background colour, None when unknown."""
    try:
        if canvas is not None and not is_deleted(canvas) and hasattr(canvas, "canvasColor"):
            return color_is_dark(canvas.canvasColor())
    except Exception:
        pass
    return None


def blend_target(target: QColor, background: QColor) -> QColor:
    """
    Translucent colour that composites to ``target`` over ``background``.

    Lets the grid use the exact token colours (``canvas_grid_minor`` ...) while
    staying translucent over the drawing geometry.
    """
    for a in (0.30, 0.40, 0.55, 0.70, 0.85, 1.0):
        comps = []
        ok = True
        for t_c, b_c in ((target.red(), background.red()),
                         (target.green(), background.green()),
                         (target.blue(), background.blue())):
            v = (t_c - (1.0 - a) * b_c) / a
            if v < -0.5 or v > 255.5:
                ok = False
                break
            comps.append(int(round(max(0.0, min(255.0, v)))))
        if ok:
            return QColor(comps[0], comps[1], comps[2], int(round(a * 255)))
    col = QColor(target)
    col.setAlpha(255)
    return col


def _region_rects(region) -> List[QRect]:
    if hasattr(region, "rects"):
        try:
            return list(region.rects())
        except Exception:
            pass
    try:
        return list(region)
    except Exception:
        return [region.boundingRect()]


# AutoCAD OSNAP glyph kinds -> user label (French UI, English AutoCAD name in brackets)
OSNAP_LABELS = {
    "endpoint": "Extrémité",
    "vertex": "Sommet",
    "midpoint": "Milieu",
    "center": "Centre",
    "centroid": "Centroïde",
    "intersection": "Intersection",
    "perpendicular": "Perpendiculaire",
    "tangent": "Tangente",
    "quadrant": "Quadrant",
    "node": "Nœud",
    "area": "Surface",
    "nearest": "Proche",
    "insertion": "Insertion",
}


def osnap_label(kind: str) -> str:
    return tr(OSNAP_LABELS.get((kind or "").lower(), "Accrochage"))


class CadCrosshairOverlay(QWidget):
    """
    Transparent overlay on the QgsMapCanvas viewport rendering the AutoCAD
    crosshair, pickbox, aperture, selection window, OSNAP glyphs, grips,
    polar/ortho tracking ray and the drafting grid.
    """

    _MARKER_HALF = 5.5  # 11x11 px OSNAP glyphs
    _BADGE_PAD = 14.0   # tooltip badge offset right of the marker

    def __init__(self, canvas, parent=None):
        parent_widget = canvas.viewport() if hasattr(canvas, "viewport") else canvas
        super().__init__(parent_widget)
        self.canvas = canvas
        self.setObjectName("CadCrosshairOverlay")

        # Mouse events pass straight through to QgsMapCanvas
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_TransparentForMouseEvents"), True)
        self.setAttribute(qenum(Qt, "WidgetAttribute", "WA_NoSystemBackground"), True)
        self.setFocusPolicy(qenum(Qt, "FocusPolicy", "NoFocus"))

        self._cursor_pos: Optional[QPointF] = None
        self._is_visible: bool = True
        self._grid_visible: bool = True
        self._pickbox_size: int = 5  # half-width -> 10x10 px
        self._show_pickbox: bool = True
        self._show_aperture: bool = False
        self._full_screen: bool = True

        self._sel_start: Optional[QPointF] = None
        self._sel_current: Optional[QPointF] = None

        self._snap_pos: Optional[QPointF] = None
        self._snap_type: str = ""
        self._snap_label: str = ""

        # Grips: list of dicts {pos: QPointF, kind: 'vertex'|'midpoint'|'center', state: 'cold'|'warm'|'hot'}
        self._grips: List[Dict] = []

        self._track_ref: Optional[QPointF] = None
        self._track_cur: Optional[QPointF] = None
        self._track_mode: str = ""
        self._track_angle_deg: float = 0.0

        self._grip_stretch_neighbors: List[QPointF] = []
        self._grip_stretch_target: Optional[QPointF] = None

        # Theme / grid caches
        self._dark_cache: Optional[bool] = None
        self._tokens: Dict[str, str] = {}
        self._colors: Dict[str, QColor] = {}
        self._grid_pixmap: Optional[QPixmap] = None
        self._grid_key = None
        self._badge_font = QFont(ui_font_family())
        self._badge_font.setPointSizeF(8.0)
        self._badge_font.setBold(True)
        self._badge_fm = QFontMetrics(self._badge_font)
        self._refresh_theme()

        self._connect_canvas_signals()
        self.setGeometry(parent_widget.rect())
        parent_widget.installEventFilter(self)
        self.show()
        self.raise_()

    # ------------------------------------------------------------------
    # Theme
    # ------------------------------------------------------------------
    def _connect_canvas_signals(self):
        cv = self.canvas
        if cv is None or is_deleted(cv):
            return
        for sig_name in ("extentsChanged", "rotationChanged", "destinationCrsChanged", "transformContextChanged"):
            sig = getattr(cv, sig_name, None)
            if sig is not None:
                try:
                    sig.connect(self._invalidate_grid)
                except Exception:
                    pass
        sig = getattr(cv, "canvasColorChanged", None)
        if sig is not None:
            try:
                sig.connect(self.refresh_theme)
            except Exception:
                pass
        connect_theme_observer(self.refresh_theme)

    def _is_canvas_dark(self) -> bool:
        val = canvas_is_dark(self.canvas)
        return True if val is None else val

    def _refresh_theme(self):
        dark = self._is_canvas_dark()
        self._dark_cache = dark
        t = theme_tokens(dark)
        self._tokens = t
        extra = canvas_colors()
        try:
            bg = self.canvas.canvasColor()
        except Exception:
            bg = tok(t, "canvas")
        if dark:
            ox = parse_color(extra.get("origin_x_dark") or t.get("ucs_x", "#7F2E36"))
            oy = parse_color(extra.get("origin_y_dark") or t.get("ucs_y", "#2E6B3E"))
        else:
            ox = tok(t, "ucs_x", alpha=120)
            oy = tok(t, "ucs_y", alpha=120)
        self._colors = {
            "grid_minor": blend_target(tok(t, "canvas_grid_minor"), bg),
            "grid_major": blend_target(tok(t, "canvas_grid_major"), bg),
            "origin_x": blend_target(ox, bg) if ox.alpha() == 255 else ox,
            "origin_y": blend_target(oy, bg) if oy.alpha() == 255 else oy,
            "crosshair": tok(t, "crosshair", "text", alpha=215),
            "pickbox": tok(t, "crosshair", "text", alpha=250),
            "aperture": tok(t, "crosshair", "text", alpha=90),
            "osnap": tok(t, "osnap", "ok"),
            "osnap_halo": tok(t, "base", alpha=200) if dark else tok(t, "panel", alpha=225),
            "badge_bg": tok(t, "overlay_bg", "dyn_bg"),
            "badge_text": tok(t, "text"),
            "win_stroke": tok(t, "window_stroke", "accent_hover"),
            "win_fill": tok(t, "accent", alpha=48),
            "cross_stroke": tok(t, "crossing_stroke", "ok"),
            "cross_fill": tok(t, "crossing_stroke", "ok", alpha=48),
            "track_ray": tok(t, "ok", alpha=200),
            "track_ext": tok(t, "dim", alpha=130),
            "rubber": tok(t, "accent_hover", "accent"),
            "grip_cold": tok(t, "grip_cold", "accent"),
            "grip_warm": tok(t, "grip_warm", "accent_hover"),
            "grip_hot": tok(t, "grip_hot", "error"),
            "grip_border": tok(t, "accent_text"),
            "grip_glow": tok(t, "grip_warm", "accent_hover", alpha=70),
        }
        self._grid_key = None

    def refresh_theme(self, *args):
        """Re-read tokens (canvas colour / theme changed) and repaint everything."""
        self._refresh_theme()
        self.update()

    def color(self, key: str) -> QColor:
        """Theme colour used by the overlay (e.g. ``color('crosshair')``)."""
        if self._dark_cache != self._is_canvas_dark():
            self._refresh_theme()
        return QColor(self._colors.get(key, QColor(128, 128, 128)))

    # ------------------------------------------------------------------
    # Region helpers
    # ------------------------------------------------------------------
    def _cross_rects(self, pos: Optional[QPointF]) -> List[QRect]:
        if pos is None:
            return []
        w, h = self.width(), self.height()
        x, y = int(round(pos.x())), int(round(pos.y()))
        rects = []
        if self._full_screen:
            rects.append(QRect(0, y - 1, w, 3))
            rects.append(QRect(x - 1, 0, 3, h))
        else:
            rects.append(QRect(x - 62, y - 1, 125, 3))
            rects.append(QRect(x - 1, y - 62, 3, 125))
        rects.append(QRect(x - 10, y - 10, 21, 21))  # pickbox + aperture
        return rects

    def _snap_rects(self) -> List[QRect]:
        if self._snap_pos is None:
            return []
        sx, sy = self._snap_pos.x(), self._snap_pos.y()
        rects = [QRect(int(sx) - 10, int(sy) - 10, 21, 21)]
        badge = self._badge_rect()
        if badge is not None:
            rects.append(badge.toAlignedRect().adjusted(-2, -2, 2, 2))
        return rects

    def _badge_rect(self) -> Optional[QRectF]:
        if self._snap_pos is None or not self._snap_label:
            return None
        fm = self._badge_fm
        tw = fm.horizontalAdvance(self._snap_label) if hasattr(fm, "horizontalAdvance") else fm.width(self._snap_label)
        th = fm.height()
        sx, sy = float(self._snap_pos.x()), float(self._snap_pos.y())
        bw, bh = tw + 12.0, th + 4.0
        bx = sx + self._BADGE_PAD
        by = sy + 6.0
        if bx + bw > self.width() - 2:
            bx = sx - self._BADGE_PAD - bw
        if by + bh > self.height() - 2:
            by = sy - 6.0 - bh
        return QRectF(bx, by, bw, bh)

    @staticmethod
    def _line_rects(p1: QPointF, p2: QPointF, pad: int = 3, chunks: int = 12) -> List[QRect]:
        rects = []
        for i in range(chunks):
            t0, t1 = i / chunks, (i + 1) / chunks
            ax = p1.x() + (p2.x() - p1.x()) * t0
            ay = p1.y() + (p2.y() - p1.y()) * t0
            bx = p1.x() + (p2.x() - p1.x()) * t1
            by = p1.y() + (p2.y() - p1.y()) * t1
            rects.append(QRect(int(min(ax, bx)) - pad, int(min(ay, by)) - pad,
                               int(abs(bx - ax)) + 2 * pad + 1, int(abs(by - ay)) + 2 * pad + 1))
        return rects

    def _track_rects(self) -> List[QRect]:
        if self._track_ref is None or self._track_cur is None:
            return []
        r, c = self._track_ref, self._track_cur
        dx, dy = c.x() - r.x(), c.y() - r.y()
        dist = math.hypot(dx, dy)
        if dist < 6.0:
            return []
        rects = []
        if self._track_mode in ("polar", "ortho", "iso"):
            span = max(self.width(), self.height()) * 1.5
            end = QPointF(r.x() + dx / dist * span, r.y() + dy / dist * span)
            rects.extend(self._line_rects(r, end))
        arc_r = min(max(24.0, dist * 0.42), 90.0)
        rects.append(QRect(int(r.x() - arc_r) - 2, int(r.y() - arc_r) - 2,
                           int(arc_r * 2 + 16), int(arc_r * 2) + 5))
        return rects

    def _grip_rect(self, grip: Dict) -> QRect:
        pos = grip.get("pos")
        if pos is None:
            return QRect()
        return QRect(int(pos.x()) - 8, int(pos.y()) - 8, 17, 17)

    def _sel_rect(self) -> Optional[QRect]:
        if self._sel_start is None or self._sel_current is None:
            return None
        x1, y1 = self._sel_start.x(), self._sel_start.y()
        x2, y2 = self._sel_current.x(), self._sel_current.y()
        return QRect(int(min(x1, x2)) - 2, int(min(y1, y2)) - 2, int(abs(x2 - x1)) + 5, int(abs(y2 - y1)) + 5)

    def _invalidate(self, rects: List[QRect]):
        for r in rects:
            if r is not None and not r.isEmpty():
                self.update(r)

    # ------------------------------------------------------------------
    # Position & lifecycle
    # ------------------------------------------------------------------
    def set_cursor_pos(self, pos):
        """Update cursor position (viewport pixels); only the old/new strips repaint."""
        old = self._cursor_pos
        new = QPointF(pos) if pos is not None else None
        if old is not None and new is not None and old == new:
            return
        self._cursor_pos = new
        if self.isVisible():
            self._invalidate(self._cross_rects(old) + self._cross_rects(new))

    def cursor_pos(self) -> Optional[QPointF]:
        return QPointF(self._cursor_pos) if self._cursor_pos is not None else None

    def set_show_pickbox(self, show: bool):
        val = bool(show)
        if self._show_pickbox != val:
            self._show_pickbox = val
            self._invalidate(self._cross_rects(self._cursor_pos))

    def set_show_aperture(self, show: bool):
        val = bool(show)
        if self._show_aperture != val:
            self._show_aperture = val
            self._invalidate(self._cross_rects(self._cursor_pos))

    def set_grid_visible(self, visible: bool):
        val = bool(visible)
        if self._grid_visible != val:
            self._grid_visible = val
            self.update()

    def _effective_grid_visible(self) -> bool:
        try:
            win = self.window()
            if win is not None and hasattr(win, "mode_grid"):
                return bool(win.mode_grid)
        except Exception:
            pass
        return bool(self._grid_visible)

    def set_full_screen(self, full: bool):
        self._full_screen = bool(full)
        self.update()

    def sync_geometry(self):
        """Ensure overlay matches canvas viewport bounds."""
        if self.canvas is not None and not is_deleted(self.canvas):
            vp = self.canvas.viewport() if hasattr(self.canvas, "viewport") else self.canvas
            if vp is not None and not is_deleted(vp):
                if self.geometry() != vp.rect():
                    self.setGeometry(vp.rect())
                    self._grid_key = None
                self.raise_()

    def eventFilter(self, obj, event):
        """Follow the viewport size (the canvas resizes with the studio window)."""
        try:
            if obj is self.parentWidget() and event.type() == qenum(QEvent, "Type", "Resize"):
                if self.geometry() != obj.rect():
                    self.setGeometry(obj.rect())
                    self._grid_key = None
        except Exception:
            pass
        return False

    def resizeEvent(self, event):
        self._grid_key = None
        super().resizeEvent(event)

    def set_active(self, active: bool):
        self._is_visible = bool(active)
        if not self._is_visible:
            self._cursor_pos = None
            self._snap_pos = None
            self._track_ref = None
            self._track_cur = None
        self.update()

    def _invalidate_grid(self, *args):
        self._grid_key = None
        if self._effective_grid_visible() or self._grips:
            self.update()

    # ------------------------------------------------------------------
    # Selection window / crossing window
    # ------------------------------------------------------------------
    def set_selection_window(self, start, current):
        old = self._sel_rect()
        self._sel_start = QPointF(start) if start is not None else None
        self._sel_current = QPointF(current) if current is not None else None
        self._invalidate([old, self._sel_rect()])

    def clear_selection_window(self):
        old = self._sel_rect()
        self._sel_start = None
        self._sel_current = None
        self._invalidate([old])

    # ------------------------------------------------------------------
    # OSNAP marker
    # ------------------------------------------------------------------
    def set_snap_marker(self, screen_pos, snap_type: str = "endpoint", label: str = ""):
        """Display a vector AutoCAD OSNAP glyph (+ AutoSnap badge) at a viewport position."""
        if screen_pos is None:
            self.clear_snap_marker()
            return
        new_pos = QPointF(screen_pos)
        kind = (snap_type or "endpoint").lower()
        if self._snap_pos is not None and self._snap_pos == new_pos and kind == self._snap_type and label == self._snap_label:
            return
        old = self._snap_rects()
        self._snap_pos = new_pos
        self._snap_type = kind
        self._snap_label = label or ""
        self._invalidate(old + self._snap_rects())

    def clear_snap_marker(self):
        if self._snap_pos is not None:
            old = self._snap_rects()
            self._snap_pos = None
            self._snap_type = ""
            self._snap_label = ""
            self._invalidate(old)

    def snap_marker_state(self) -> Tuple[Optional[QPointF], str, str]:
        return (QPointF(self._snap_pos) if self._snap_pos is not None else None, self._snap_type, self._snap_label)

    # ------------------------------------------------------------------
    # Grips
    # ------------------------------------------------------------------
    def set_grips(self, grips: List[Dict]):
        """Set entity grips: [{pos: QPointF, kind: 'vertex'|'midpoint'|'center', state: 'cold'|'warm'|'hot'}]."""
        old = self._grips
        self._grips = list(grips) if grips else []
        if len(old) + len(self._grips) > 240:
            self.update()
        else:
            self._invalidate([self._grip_rect(g) for g in old] + [self._grip_rect(g) for g in self._grips])

    def grips(self) -> List[Dict]:
        return list(self._grips)

    def set_grip_state(self, index: int, state: str):
        """Change one grip state (cold/warm/hot) and repaint only that grip."""
        if 0 <= index < len(self._grips):
            g = self._grips[index]
            if g.get("state") != state:
                g["state"] = state
                self._invalidate([self._grip_rect(g)])

    def clear_grips(self):
        if self._grips or self._grip_stretch_target is not None:
            self._grips = []
            self._grip_stretch_neighbors = []
            self._grip_stretch_target = None
            self.update()

    def set_grip_stretch_preview(self, neighbors: List, target):
        """Live rubber-band preview while stretching a hot grip."""
        old = self._stretch_rects()
        self._grip_stretch_neighbors = [QPointF(pt) for pt in neighbors] if neighbors else []
        self._grip_stretch_target = QPointF(target) if target is not None else None
        self._invalidate(old + self._stretch_rects())

    def _stretch_rects(self) -> List[QRect]:
        if self._grip_stretch_target is None:
            return []
        rects = []
        for nb in self._grip_stretch_neighbors:
            rects.extend(self._line_rects(nb, self._grip_stretch_target, pad=3, chunks=6))
        return rects

    def clear_grip_stretch_preview(self):
        if self._grip_stretch_target is not None or self._grip_stretch_neighbors:
            old = self._stretch_rects()
            self._grip_stretch_neighbors = []
            self._grip_stretch_target = None
            self._invalidate(old)

    # ------------------------------------------------------------------
    # Polar / Ortho / dynamic dimension guide
    # ------------------------------------------------------------------
    def set_tracking_guide(self, ref_px, cur_px, mode: str = "dim", angle_deg: float = 0.0):
        """Extension line, angle arc and polar/ortho dashed tracking ray."""
        old = self._track_rects()
        self._track_ref = QPointF(ref_px) if ref_px is not None else None
        self._track_cur = QPointF(cur_px) if cur_px is not None else None
        self._track_mode = mode or ""
        self._track_angle_deg = float(angle_deg)
        self._invalidate(old + self._track_rects())

    def clear_tracking_guide(self):
        if self._track_ref is not None or self._track_cur is not None:
            old = self._track_rects()
            self._track_ref = None
            self._track_cur = None
            self._track_mode = ""
            self._invalidate(old)

    # ------------------------------------------------------------------
    # Drafting grid (cached per extent)
    # ------------------------------------------------------------------
    def _grid_cache_key(self):
        try:
            ext = self.canvas.extent()
            return (
                self.width(), self.height(),
                round(ext.xMinimum(), 9), round(ext.yMinimum(), 9),
                round(ext.xMaximum(), 9), round(ext.yMaximum(), 9),
                round(float(self.canvas.rotation()), 4) if hasattr(self.canvas, "rotation") else 0.0,
                self._dark_cache, self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0,
            )
        except Exception:
            return (self.width(), self.height(), self._dark_cache)

    def _ensure_grid_pixmap(self) -> Optional[QPixmap]:
        key = self._grid_cache_key()
        if self._grid_pixmap is not None and key == self._grid_key:
            return self._grid_pixmap
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return None
        dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        pm = QPixmap(max(1, int(w * dpr)), max(1, int(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(QColor(0, 0, 0, 0))
        gp = QPainter(pm)
        try:
            self._paint_drafting_grid(gp)
        finally:
            gp.end()
        self._grid_pixmap = pm
        self._grid_key = key
        return pm

    @staticmethod
    def _grid_step(mupp: float) -> float:
        raw_step = mupp * 24.0
        exp = math.floor(math.log10(raw_step))
        base = 10.0 ** exp
        frac = raw_step / base
        if frac <= 1.5:
            return 1.0 * base
        if frac <= 3.5:
            return 2.0 * base
        if frac <= 7.5:
            return 5.0 * base
        return 10.0 * base

    def _paint_drafting_grid(self, p: QPainter, dark: Optional[bool] = None):
        """Theme-aware adaptive drafting grid aligned to map units + X/Y origin hairlines."""
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        minor_pen = QPen(self._colors["grid_minor"], 1)
        major_pen = QPen(self._colors["grid_major"], 1)
        drawn_world = False
        try:
            cv = self.canvas
            if cv is not None and not is_deleted(cv):
                ext = cv.extent()
                mupp = float(cv.mapUnitsPerPixel())
                rot = float(cv.rotation()) if hasattr(cv, "rotation") else 0.0
                if ext is not None and not ext.isEmpty() and mupp > 0.0 and math.isfinite(mupp) and abs(rot) < 0.01:
                    step = self._grid_step(mupp)
                    mtm = cv.getCoordinateTransform()
                    xmin, xmax = ext.xMinimum(), ext.xMaximum()
                    ymin, ymax = ext.yMinimum(), ext.yMaximum()
                    ix0, ix1 = int(math.floor(xmin / step)), int(math.ceil(xmax / step))
                    iy0, iy1 = int(math.floor(ymin / step)), int(math.ceil(ymax / step))
                    if (ix1 - ix0) <= 400 and (iy1 - iy0) <= 400:
                        for ix in range(ix0, ix1 + 1):
                            if ix == 0:
                                continue
                            sx = int(round(mtm.transform(ix * step, ymin).x()))
                            if 0 <= sx <= w:
                                p.setPen(major_pen if ix % 5 == 0 else minor_pen)
                                p.drawLine(sx, 0, sx, h)
                        for iy in range(iy0, iy1 + 1):
                            if iy == 0:
                                continue
                            sy = int(round(mtm.transform(xmin, iy * step).y()))
                            if 0 <= sy <= h:
                                p.setPen(major_pen if iy % 5 == 0 else minor_pen)
                                p.drawLine(0, sy, w, sy)
                        if ymin <= 0.0 <= ymax:
                            oy = int(round(mtm.transform(xmin, 0.0).y()))
                            p.setPen(QPen(self._colors["origin_x"], 1))
                            p.drawLine(0, oy, w, oy)
                        if xmin <= 0.0 <= xmax:
                            ox = int(round(mtm.transform(0.0, ymin).x()))
                            p.setPen(QPen(self._colors["origin_y"], 1))
                            p.drawLine(ox, 0, ox, h)
                        drawn_world = True
        except Exception:
            drawn_world = False

        if not drawn_world:
            step_px = 24
            for idx, gx in enumerate(range(0, w + 1, step_px)):
                p.setPen(major_pen if idx % 5 == 0 else minor_pen)
                p.drawLine(gx, 0, gx, h)
            for idx, gy in enumerate(range(0, h + 1, step_px)):
                p.setPen(major_pen if idx % 5 == 0 else minor_pen)
                p.drawLine(0, gy, w, gy)

    # ------------------------------------------------------------------
    # Painting helpers
    # ------------------------------------------------------------------
    def _paint_selection_window(self, p: QPainter):
        if self._sel_start is None or self._sel_current is None:
            return
        x1, y1 = self._sel_start.x(), self._sel_start.y()
        x2, y2 = self._sel_current.x(), self._sel_current.y()
        if abs(x2 - x1) < 2 and abs(y2 - y1) < 2:
            return
        rect = QRectF(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
        if x2 < x1:  # right-to-left = Crossing
            pen = QPen(self._colors["cross_stroke"], 1.0)
            pen.setStyle(qenum(Qt, "PenStyle", "CustomDashLine"))
            pen.setDashPattern([5.0, 3.0])
            p.setPen(pen)
            p.setBrush(QBrush(self._colors["cross_fill"]))
        else:
            p.setPen(QPen(self._colors["win_stroke"], 1.0))
            p.setBrush(QBrush(self._colors["win_fill"]))
        p.drawRect(rect)

    def _paint_tracking_guide(self, p: QPainter):
        if self._track_ref is None or self._track_cur is None:
            return
        rx, ry = self._track_ref.x(), self._track_ref.y()
        cx, cy = self._track_cur.x(), self._track_cur.y()
        dx, dy = cx - rx, cy - ry
        dist_px = math.hypot(dx, dy)
        if dist_px < 6.0:
            return
        p.save()
        p.setRenderHint(qenum(QPainter, "RenderHint", "Antialiasing"), True)
        if self._track_mode in ("polar", "ortho", "iso"):
            ray_pen = QPen(self._colors["track_ray"], 1.0)
            ray_pen.setStyle(qenum(Qt, "PenStyle", "CustomDashLine"))
            ray_pen.setDashPattern([6.0, 4.0])
            p.setPen(ray_pen)
            span = max(self.width(), self.height()) * 1.5
            p.drawLine(QPointF(rx, ry), QPointF(rx + dx / dist_px * span, ry + dy / dist_px * span))
        ext_pen = QPen(self._colors["track_ext"], 1.0)
        ext_pen.setStyle(qenum(Qt, "PenStyle", "DotLine"))
        p.setPen(ext_pen)
        arc_r = min(max(24.0, dist_px * 0.42), 90.0)
        p.drawLine(QPointF(rx, ry), QPointF(rx + arc_r + 12.0, ry))
        screen_ang = math.degrees(math.atan2(-(cy - ry), cx - rx)) % 360.0
        if 2.0 < screen_ang < 358.0:
            span_deg = screen_ang if screen_ang <= 180.0 else -(360.0 - screen_ang)
            p.drawArc(QRectF(rx - arc_r, ry - arc_r, arc_r * 2.0, arc_r * 2.0), 0, int(round(span_deg * 16.0)))
        p.restore()

    def _paint_grips(self, p: QPainter):
        if not self._grips and self._grip_stretch_target is None:
            return
        p.save()
        p.setRenderHint(qenum(QPainter, "RenderHint", "Antialiasing"), False)
        if self._grip_stretch_target is not None and self._grip_stretch_neighbors:
            rb_pen = QPen(self._colors["rubber"], 1.2)
            rb_pen.setStyle(qenum(Qt, "PenStyle", "DashLine"))
            p.setPen(rb_pen)
            for nb in self._grip_stretch_neighbors:
                p.drawLine(nb, self._grip_stretch_target)
        border = self._colors["grip_border"]
        for grip in self._grips:
            pos = grip.get("pos")
            if pos is None:
                continue
            gx, gy = float(pos.x()), float(pos.y())
            state = grip.get("state", "cold")
            kind = grip.get("kind", "vertex")
            if state == "hot":
                fill, half = self._colors["grip_hot"], 4.5
            elif state == "warm":
                fill, half = self._colors["grip_warm"], 4.5
                p.setPen(qenum(Qt, "PenStyle", "NoPen"))
                p.setBrush(QBrush(self._colors["grip_glow"]))
                p.drawRect(QRectF(gx - half - 2.0, gy - half - 2.0, (half + 2.0) * 2.0, (half + 2.0) * 2.0))
            else:
                fill, half = self._colors["grip_cold"], 3.5
            p.setPen(QPen(border, 1.0))
            p.setBrush(QBrush(fill))
            if kind == "midpoint" and state == "cold":
                p.drawRect(QRectF(gx - 4.5, gy - 2.5, 9.0, 5.0))
            else:
                p.drawRect(QRectF(gx - half, gy - half, half * 2.0, half * 2.0))
        p.restore()

    def _glyph(self, p: QPainter, kind: str, sx: float, sy: float):
        r = self._MARKER_HALF - 0.5  # 10x10 body
        if kind in ("endpoint", "vertex", "box"):
            p.drawRect(QRectF(sx - r, sy - r, r * 2.0, r * 2.0))
        elif kind == "midpoint":
            h = self._MARKER_HALF
            p.drawPolygon(QPolygonF([QPointF(sx, sy - h), QPointF(sx - h, sy + h - 1.0), QPointF(sx + h, sy + h - 1.0)]))
        elif kind in ("center", "centroid"):
            p.drawEllipse(QPointF(sx, sy), r, r)
        elif kind == "intersection":
            p.drawLine(QPointF(sx - r, sy - r), QPointF(sx + r, sy + r))
            p.drawLine(QPointF(sx - r, sy + r), QPointF(sx + r, sy - r))
        elif kind == "quadrant":
            h = self._MARKER_HALF
            p.drawPolygon(QPolygonF([QPointF(sx, sy - h), QPointF(sx + h, sy), QPointF(sx, sy + h), QPointF(sx - h, sy)]))
        elif kind == "perpendicular":
            p.drawLine(QPointF(sx - r, sy - r), QPointF(sx - r, sy + r))
            p.drawLine(QPointF(sx - r, sy + r), QPointF(sx + r, sy + r))
            p.drawLine(QPointF(sx - r, sy), QPointF(sx, sy))
            p.drawLine(QPointF(sx, sy), QPointF(sx, sy + r))
        elif kind == "tangent":
            p.drawEllipse(QPointF(sx, sy + 0.5), r - 0.5, r - 0.5)
            p.drawLine(QPointF(sx - r - 0.5, sy - r), QPointF(sx + r + 0.5, sy - r))
        elif kind in ("nearest", "segment", "edge"):
            p.drawPolygon(QPolygonF([QPointF(sx - r, sy - r), QPointF(sx + r, sy - r),
                                     QPointF(sx - r, sy + r), QPointF(sx + r, sy + r)]))
        elif kind in ("node", "area"):
            p.drawEllipse(QPointF(sx, sy), r, r)
            k = r * 0.68
            p.drawLine(QPointF(sx - k, sy - k), QPointF(sx + k, sy + k))
            p.drawLine(QPointF(sx - k, sy + k), QPointF(sx + k, sy - k))
        elif kind == "insertion":
            p.drawRect(QRectF(sx - r, sy - r, r * 1.2, r * 1.2))
            p.drawRect(QRectF(sx - r * 0.2, sy - r * 0.2, r * 1.2, r * 1.2))
        else:
            p.drawRect(QRectF(sx - r, sy - r, r * 2.0, r * 2.0))

    def _paint_osnap_marker(self, p: QPainter):
        if self._snap_pos is None:
            return
        sx, sy = float(self._snap_pos.x()), float(self._snap_pos.y())
        kind = self._snap_type
        p.save()
        p.setRenderHint(qenum(QPainter, "RenderHint", "Antialiasing"), True)
        p.setBrush(qenum(Qt, "BrushStyle", "NoBrush"))
        for width, col in ((5.0, self._colors["osnap_halo"]), (2.0, self._colors["osnap"])):
            pen = QPen(col, width)
            pen.setJoinStyle(qenum(Qt, "PenJoinStyle", "MiterJoin"))
            pen.setCapStyle(qenum(Qt, "PenCapStyle", "SquareCap"))
            p.setPen(pen)
            self._glyph(p, kind, sx, sy)
        badge = self._badge_rect()
        if badge is not None:
            p.setFont(self._badge_font)
            p.setPen(QPen(self._colors["osnap"], 1.0))
            p.setBrush(QBrush(self._colors["badge_bg"]))
            p.drawRoundedRect(badge, 2.5, 2.5)
            p.setPen(self._colors["badge_text"])
            p.drawText(badge, qenum(Qt, "AlignmentFlag", "AlignCenter"), self._snap_label)
        p.restore()

    def _paint_crosshair(self, p: QPainter):
        if not self._is_visible or self._cursor_pos is None:
            return
        w, h = self.width(), self.height()
        cx, cy = int(round(self._cursor_pos.x())), int(round(self._cursor_pos.y()))
        bs = int(self._pickbox_size) if self._show_pickbox else 0
        p.setPen(QPen(self._colors["crosshair"], 1))
        if self._full_screen:
            if bs > 0:
                p.drawLine(0, cy, cx - bs - 1, cy)
                p.drawLine(cx + bs + 1, cy, w, cy)
                p.drawLine(cx, 0, cx, cy - bs - 1)
                p.drawLine(cx, cy + bs + 1, cx, h)
            else:
                p.drawLine(0, cy, w, cy)
                p.drawLine(cx, 0, cx, h)
        else:
            span = 60
            p.drawLine(cx - span, cy, cx - bs - 1, cy)
            p.drawLine(cx + bs + 1, cy, cx + span, cy)
            p.drawLine(cx, cy - span, cx, cy - bs - 1)
            p.drawLine(cx, cy + bs + 1, cx, cy + span)
        p.setBrush(qenum(Qt, "BrushStyle", "NoBrush"))
        if bs > 0:
            p.setPen(QPen(self._colors["pickbox"], 1))
            p.drawRect(QRect(cx - bs, cy - bs, bs * 2, bs * 2))
        if self._show_aperture:
            ap_pen = QPen(self._colors["aperture"], 1)
            ap_pen.setStyle(qenum(Qt, "PenStyle", "DashLine"))
            p.setPen(ap_pen)
            p.drawRect(QRect(cx - 8, cy - 8, 16, 16))

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def paintEvent(self, event):
        grid_on = self._effective_grid_visible()
        if (not grid_on and not self._is_visible and not self._grips
                and self._snap_pos is None and self._sel_start is None):
            return
        if self._dark_cache != self._is_canvas_dark():
            self._refresh_theme()
        p = QPainter(self)
        try:
            p.setRenderHint(qenum(QPainter, "RenderHint", "Antialiasing"), False)
            if grid_on:
                pm = self._ensure_grid_pixmap()
                if pm is not None:
                    dpr = pm.devicePixelRatio() if hasattr(pm, "devicePixelRatio") else 1.0
                    for r in _region_rects(event.region()):
                        src = QRectF(r.x() * dpr, r.y() * dpr, r.width() * dpr, r.height() * dpr)
                        p.drawPixmap(QRectF(r), pm, src)
            self._paint_selection_window(p)
            self._paint_tracking_guide(p)
            self._paint_grips(p)
            self._paint_crosshair(p)
            self._paint_osnap_marker(p)
        finally:
            p.end()
