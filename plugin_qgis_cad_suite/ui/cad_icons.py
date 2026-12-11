# -*- coding: utf-8 -*-
"""
Vector Icon Factory for QGIS CAD Suite.

Every icon is drawn with ``QPainter`` (no external assets) on a 24-unit design
grid and rendered natively at the requested logical size and at 2x for HiDPI.

Visual grammar (MASTER_DESIGN_SYSTEM.md section 8)
--------------------------------------------------
* One stroke weight per size: primary stroke 1.25 px at 16, 1.6 px at 24/32
  (hairline / bold / heavy are fixed multiples of it). Authored pen widths are
  quantised to those buckets, so a 16 px icon never mixes arbitrary widths.
* Pixel snapping: line / rect / ellipse coordinates are snapped to the device
  pixel grid (half-pixel centres for odd stroke widths) by ``_SnapPainter``.
* Semantic colours come from ``ui/cad_theme.py`` (``CAD_ICON_COLORS`` plus the
  surface tokens): ink = neutral geometry, cyan = draw / geometry, amber =
  modify / action, green = snap / positive, red = delete / close / north.
* Dark and Light palettes are rendered natively (no pixel inversion).
* A real *Disabled* pixmap is generated for every icon.
* Renders are cached by (name, logical size, dpr, theme signature) and the
  cache is dropped automatically on theme change.
"""

import math
from typing import Dict, List, Optional, Tuple
from ..compat import (
    QIcon,
    QPixmap,
    QImage,
    QPainter,
    QPen,
    QBrush,
    QColor,
    QFont,
    QPainterPath,
    QPolygonF,
    QRectF,
    QPointF,
    Qt,
)


def _fmt(name: str):
    return getattr(QImage.Format, name) if hasattr(QImage, "Format") else getattr(QImage, name)


def _qenum(group: str, name: str):
    grp = getattr(Qt, group, None)
    if grp is not None and hasattr(grp, name):
        return getattr(grp, name)
    return getattr(Qt, name)


def _painter_enum(group: str, name: str):
    """Resolve ``QPainter.RenderHint.Antialiasing`` (Qt6) / ``QPainter.Antialiasing`` (Qt5)."""
    grp = getattr(QPainter, group, None)
    if grp is not None and hasattr(grp, name):
        return getattr(grp, name)
    return getattr(QPainter, name)


def _icon_mode(name: str):
    grp = getattr(QIcon, "Mode", None)
    if grp is not None and hasattr(grp, name):
        return getattr(grp, name)
    return getattr(QIcon, name)


# --------------------------------------------------------------------------
# Pixel-snapping painter proxy
# --------------------------------------------------------------------------

class _SnapPainter:
    """
    Thin proxy around ``QPainter`` snapping axis-aligned primitives to the
    device pixel grid. Strokes with an odd device width are centred on pixel
    centres (x.5), even widths and fills on pixel boundaries. Snapping is
    switched off inside rotated / scaled / sheared transforms.
    """

    def __init__(self, painter: QPainter, dpr: float):
        self._p = painter
        self._dpr = float(dpr)
        self._odd = True
        self._pen_on = True
        self._on = True
        self._tx = 0.0
        self._ty = 0.0
        self._stack: List[Tuple[bool, float, float, bool, bool]] = []

    def __getattr__(self, name):
        return getattr(self._p, name)

    # -- state tracking ---------------------------------------------------
    def save(self):
        self._stack.append((self._on, self._tx, self._ty, self._odd, self._pen_on))
        self._p.save()

    def restore(self):
        self._p.restore()
        if self._stack:
            self._on, self._tx, self._ty, self._odd, self._pen_on = self._stack.pop()

    def setPen(self, pen, *args):
        self._p.setPen(pen, *args) if args else self._p.setPen(pen)
        try:
            if isinstance(pen, QPen):
                self._pen_on = pen.style() != _qenum("PenStyle", "NoPen")
                self._odd = int(pen.widthF() * self._dpr + 1e-6) % 2 == 1
            elif isinstance(pen, QColor):
                self._pen_on = True
                self._odd = int(self._p.pen().widthF() * self._dpr + 1e-6) % 2 == 1
            else:
                self._pen_on = pen != _qenum("PenStyle", "NoPen")
        except Exception:
            pass

    def translate(self, *a):
        self._p.translate(*a)
        try:
            if len(a) == 1:
                self._tx += a[0].x()
                self._ty += a[0].y()
            else:
                self._tx += a[0]
                self._ty += a[1]
        except Exception:
            self._on = False

    def rotate(self, *a):
        self._p.rotate(*a)
        self._on = False

    def scale(self, *a):
        self._p.scale(*a)
        self._on = False

    def shear(self, *a):
        self._p.shear(*a)
        self._on = False

    def setTransform(self, *a, **k):
        self._p.setTransform(*a, **k)
        self._on = False

    def setWorldTransform(self, *a, **k):
        self._p.setWorldTransform(*a, **k)
        self._on = False

    # -- snapping ---------------------------------------------------------
    def _sv(self, v: float, t: float) -> float:
        if not self._on:
            return v
        d = (v + t) * self._dpr
        if self._pen_on and self._odd:
            d = math.floor(d) + 0.5
        else:
            d = round(d)
        return d / self._dpr - t

    def _pt(self, pt: QPointF) -> QPointF:
        return QPointF(self._sv(pt.x(), self._tx), self._sv(pt.y(), self._ty))

    def _rect(self, r: QRectF) -> QRectF:
        if not self._on:
            return r
        x0 = self._sv(r.left(), self._tx)
        y0 = self._sv(r.top(), self._ty)
        x1 = self._sv(r.right(), self._tx)
        y1 = self._sv(r.bottom(), self._ty)
        return QRectF(x0, y0, max(x1 - x0, 1.0 / self._dpr), max(y1 - y0, 1.0 / self._dpr))

    def drawLine(self, a, b=None, *rest):
        if isinstance(a, QPointF) and isinstance(b, QPointF):
            a2, b2 = self._pt(a), self._pt(b)
            # keep exactly horizontal / vertical lines exact
            self._p.drawLine(a2, b2)
        else:
            self._p.drawLine(a, b, *rest) if b is not None else self._p.drawLine(a)

    def drawRect(self, r, *rest):
        if isinstance(r, QRectF) and not rest:
            self._p.drawRect(self._rect(r))
        else:
            self._p.drawRect(r, *rest)

    def drawRoundedRect(self, r, *rest):
        if isinstance(r, QRectF):
            self._p.drawRoundedRect(self._rect(r), *rest)
        else:
            self._p.drawRoundedRect(r, *rest)

    def drawEllipse(self, *a):
        if self._on and len(a) == 3 and isinstance(a[0], QPointF):
            c, rx, ry = a
            x0 = self._sv(c.x() - rx, self._tx)
            x1 = self._sv(c.x() + rx, self._tx)
            y0 = self._sv(c.y() - ry, self._ty)
            y1 = self._sv(c.y() + ry, self._ty)
            self._p.drawEllipse(QPointF((x0 + x1) / 2.0, (y0 + y1) / 2.0), (x1 - x0) / 2.0, (y1 - y0) / 2.0)
        elif self._on and len(a) == 1 and isinstance(a[0], QRectF):
            self._p.drawEllipse(self._rect(a[0]))
        else:
            self._p.drawEllipse(*a)

    def drawPolyline(self, poly, *rest):
        if isinstance(poly, QPolygonF) and not rest:
            self._p.drawPolyline(QPolygonF([self._pt(pt) for pt in poly]))
        else:
            self._p.drawPolyline(poly, *rest)

    def drawPolygon(self, poly, *rest):
        if isinstance(poly, QPolygonF) and not rest:
            self._p.drawPolygon(QPolygonF([self._pt(pt) for pt in poly]))
        else:
            self._p.drawPolygon(poly, *rest)

    def drawArc(self, r, *rest):
        self._p.drawArc(self._rect(r) if isinstance(r, QRectF) else r, *rest)

    def drawPie(self, r, *rest):
        self._p.drawPie(self._rect(r) if isinstance(r, QRectF) else r, *rest)

    def drawChord(self, r, *rest):
        self._p.drawChord(self._rect(r) if isinstance(r, QRectF) else r, *rest)


# --------------------------------------------------------------------------
# Theme-aware palettes
# --------------------------------------------------------------------------

# Fallbacks mirror MASTER_DESIGN_SYSTEM.md section 8 when cad_theme lacks a key.
_FALLBACK_ICON_COLORS = {
    True: {
        "ink": "#E6ECF2", "ink_dim": "#9AA5B1", "accent_geom": "#38BDF8",
        "accent_modify": "#F59E0B", "accent_snap": "#3FB950", "accent_danger": "#F85149",
        "accent_annotate": "#A78BFA",
    },
    False: {
        "ink": "#1E293B", "ink_dim": "#5B6777", "accent_geom": "#0284C7",
        "accent_modify": "#D97706", "accent_snap": "#16A34A", "accent_danger": "#DC2626",
        "accent_annotate": "#7C3AED",
    },
}
_FALLBACK_SURFACES = {
    True: {"fill": "#1E2530", "fill_alt": "#2B333E", "accent": "#0696D7", "app_red": "#C82333",
           "disabled": "#5A6573", "orange": "#FB923C"},
    False: {"fill": "#F8FAFC", "fill_alt": "#E5EAF1", "accent": "#0696D7", "app_red": "#C82333",
            "disabled": "#A0AAB8", "orange": "#EA580C"},
}

# palette role -> (CAD_ICON_COLORS key | token key | None)
_ROLE_SOURCES = (
    ("C_CYAN", "icon", "accent_geom"),
    ("C_BLUE", "token", "accent"),
    ("C_WHITE", "icon", "ink"),
    ("C_MUTED", "icon", "ink_dim"),
    ("C_AMBER", "icon", "accent_modify"),
    ("C_GREEN", "icon", "accent_snap"),
    ("C_RED", "icon", "accent_danger"),
    ("C_PURPLE", "icon", "accent_annotate"),
    ("C_APP_RED", "token", "app_red"),
    ("C_FILL", "token", "canvas"),
    ("C_FILL_ALT", "token", "panel"),
    ("C_ORANGE", "fallback", "orange"),
)

_RGB_ROLES = {
    (56, 189, 248): "C_CYAN",
    (6, 150, 215): "C_BLUE",
    (230, 236, 242): "C_WHITE",
    (142, 154, 170): "C_MUTED",
    (245, 165, 36): "C_AMBER",
    (52, 211, 153): "C_GREEN",
    (239, 68, 68): "C_RED",
    (251, 146, 60): "C_ORANGE",
}


def _qc(r: int, g: int, b: int, a: int = 255) -> QColor:
    """Theme-aware literal colour: dark-authored RGB values map to the active palette."""
    return CadIconFactory._themed_color(r, g, b, a)


class CadIconFactory:
    """
    Factory generating crisp AutoCAD 2025-style high-DPI vector icons.

    Public API (unchanged): ``get_icon``, ``get_pixmap``, ``has_icon``,
    ``available_icons``, ``clear_cache``. Additions: ``icon_key_for_command``,
    ``stroke_width``, ``theme_signature``.
    """

    _cache: Dict[tuple, QIcon] = {}
    _image_cache: Dict[tuple, QImage] = {}
    # Logical sizes rendered alongside the requested size.
    _EXTRA_SIZES = (16, 20, 24, 32)
    # Device pixel ratios baked into every QIcon (Qt picks the closest).
    _DPRS = (1.0, 2.0)

    # PyQt5 / PyQt6 compatible Qt enum constants
    NO_BRUSH = _qenum("BrushStyle", "NoBrush")
    NO_PEN = _qenum("PenStyle", "NoPen")
    DASH_LINE = _qenum("PenStyle", "DashLine")
    DOT_LINE = _qenum("PenStyle", "DotLine")
    SOLID_LINE = _qenum("PenStyle", "SolidLine")
    ROUND_CAP = _qenum("PenCapStyle", "RoundCap")
    FLAT_CAP = _qenum("PenCapStyle", "FlatCap")
    ROUND_JOIN = _qenum("PenJoinStyle", "RoundJoin")
    MITER_JOIN = _qenum("PenJoinStyle", "MiterJoin")
    ALIGN_CENTER = _qenum("AlignmentFlag", "AlignCenter")
    ALIGN_VCENTER = _qenum("AlignmentFlag", "AlignVCenter")

    # Active palette (overwritten per render by _apply_palette; the values
    # below are the AutoCAD Dark defaults and keep external references valid).
    C_CYAN = QColor(56, 189, 248)        # #38BDF8 - draw / geometry
    C_BLUE = QColor(6, 150, 215)         # #0696D7 - signature accent blue
    C_WHITE = QColor(230, 236, 242)      # #E6ECF2 - neutral ink
    C_MUTED = QColor(154, 165, 177)      # #9AA5B1 - secondary ink
    C_AMBER = QColor(245, 158, 11)       # #F59E0B - modify / action
    C_ORANGE = QColor(251, 146, 60)      # #FB923C - warm accent
    C_GREEN = QColor(63, 185, 80)        # #3FB950 - snap / positive
    C_RED = QColor(248, 81, 73)          # #F85149 - delete / close / north
    C_PURPLE = QColor(167, 139, 250)     # #A78BFA - annotation accent
    C_APP_RED = QColor(200, 35, 51)      # #C82333 - app chrome red
    C_FILL = QColor(33, 40, 48)          # #212830 - interior fill
    C_FILL_ALT = QColor(43, 51, 62)      # #2B333E - secondary interior fill

    # Render context (set while drawing)
    _cur_size: float = 0.0
    _cur_dark: bool = True

    # Stroke grammar: primary stroke in px per logical size, bucket multipliers.
    _STROKE_PRIMARY = ((16, 1.25), (20, 1.4), (24, 1.6), (10 ** 6, 1.6))
    _STROKE_BUCKETS = ((1.15, 0.78), (1.75, 1.0), (2.2, 1.3), (10 ** 6, 1.6))

    _theme_hooked = False

    # ------------------------------------------------------------------
    # Cache / theme
    # ------------------------------------------------------------------

    @classmethod
    def clear_cache(cls):
        cls._cache.clear()
        cls._image_cache.clear()

    @classmethod
    def _hook_theme(cls):
        """Drop cached renders whenever the CAD theme changes (connected once)."""
        if cls._theme_hooked:
            return
        cls._theme_hooked = True
        try:
            from .cad_theme import connect_theme_changed
            connect_theme_changed(lambda *_: cls.clear_cache())
        except Exception:
            pass

    @classmethod
    def _theme_is_dark(cls) -> bool:
        try:
            from .cad_theme import is_dark_theme
            return bool(is_dark_theme())
        except Exception:
            pass
        try:
            from .cad_theme import palette_is_dark
            return palette_is_dark()
        except Exception:
            return True

    @classmethod
    def _palette_hex(cls, dark: bool) -> Dict[str, str]:
        """Resolve palette role -> hex string from cad_theme tokens (with safe fallbacks)."""
        icon_fb = _FALLBACK_ICON_COLORS[dark]
        surf_fb = _FALLBACK_SURFACES[dark]
        icon_colors, toks = {}, {}
        try:
            from . import cad_theme as _t
            icon_colors = dict(_t.CAD_ICON_COLORS.get(_t.THEME_DARK if dark else _t.THEME_LIGHT, {}))
            toks = dict(_t.tokens(cad_dark=dark))
        except Exception:
            pass
        out: Dict[str, str] = {}
        for role, src, key in _ROLE_SOURCES:
            if src == "icon":
                val = icon_colors.get(key) or icon_fb.get(key)
            elif src == "token":
                val = toks.get(key)
                if key == "canvas" and dark is False:
                    val = "#F8FAFC"
                if key == "panel" and dark is False:
                    val = toks.get("panel_title_bg") or surf_fb["fill_alt"]
                if not val or str(val).startswith("rgba"):
                    val = {"accent": surf_fb["accent"], "app_red": surf_fb["app_red"],
                           "canvas": surf_fb["fill"], "panel": surf_fb["fill_alt"]}[key]
            else:
                val = surf_fb[key]
            out[role] = str(val)
        out["_disabled"] = str(toks.get("disabled") or surf_fb["disabled"])
        return out

    @classmethod
    def theme_signature(cls, dark: bool) -> tuple:
        """Hashable signature of the palette: part of every cache key."""
        h = cls._palette_hex(dark)
        return (bool(dark),) + tuple(h[k] for k in sorted(h))

    @classmethod
    def _apply_palette(cls, dark: bool):
        h = cls._palette_hex(dark)
        for role, _src, _key in _ROLE_SOURCES:
            setattr(cls, role, QColor(h[role]))
        cls._cur_dark = bool(dark)

    @classmethod
    def _themed_color(cls, r: int, g: int, b: int, a: int = 255) -> QColor:
        role = _RGB_ROLES.get((r, g, b))
        if role:
            c = QColor(getattr(cls, role))
            c.setAlpha(a)
            return c
        c = QColor(r, g, b, a)
        if cls._cur_dark:
            return c
        # Light theme: invert neutrals, cap luminance of bright saturated hues.
        rf, gf, bf = c.redF(), c.greenF(), c.blueF()
        mx, mn = max(rf, gf, bf), min(rf, gf, bf)
        light = (mx + mn) / 2.0
        if mx - mn < 0.16:
            v = 0.14 + (1.0 - light) * 0.78
            d = v - light
            return QColor.fromRgbF(max(0.0, min(1.0, rf + d)), max(0.0, min(1.0, gf + d)),
                                   max(0.0, min(1.0, bf + d)), c.alphaF())
        lum = 0.2126 * rf + 0.7152 * gf + 0.0722 * bf
        if lum > 0.38:
            f = 0.38 / lum
            return QColor.fromRgbF(rf * f, gf * f, bf * f, c.alphaF())
        return c

    # ------------------------------------------------------------------
    # Catalogue helpers
    # ------------------------------------------------------------------

    @classmethod
    def available_icons(cls) -> List[str]:
        """Return sorted list of all implemented icon identifiers."""
        return sorted(
            name[6:]
            for name in dir(cls)
            if name.startswith("_draw_") and name not in ("_draw_default", "_draw_arrow", "_draw_sheet_base")
        )

    @classmethod
    def has_icon(cls, name: str) -> bool:
        """Return True if a dedicated vector renderer exists for ``name``."""
        if not name or name in ("default", "arrow", "sheet_base"):
            return False
        fn = getattr(cls, f"_draw_{name}", None)
        return callable(fn) and fn != cls._draw_default

    @classmethod
    def stroke_width(cls, size: float, bucket: str = "regular") -> float:
        """Stroke width in px for a logical icon size (the grammar table)."""
        base = cls._STROKE_PRIMARY[-1][1]
        for limit, val in cls._STROKE_PRIMARY:
            if size <= limit:
                base = val
                break
        mult = {"hair": 0.78, "regular": 1.0, "bold": 1.3, "heavy": 1.6}[bucket]
        return max(1.0, round(base * mult * 4.0) / 4.0)

    # ------------------------------------------------------------------
    # Public rendering API
    # ------------------------------------------------------------------

    @classmethod
    def get_icon(cls, name: str, size: int = 32, dark: Optional[bool] = None) -> QIcon:
        """
        Return a themed high-DPI vector icon (Normal + generated Disabled modes).

        :param name: icon identifier (``_draw_<name>``)
        :param size: preferred logical size in pixels
        :param dark: force a dark (True) / light (False) background variant;
                     ``None`` follows the effective CAD theme.
        """
        cls._hook_theme()
        if dark is None:
            dark = cls._theme_is_dark()
        dark = bool(dark)
        req = max(8, int(size))
        key = (name, req, dark, cls.theme_signature(dark))
        cached = cls._cache.get(key)
        if cached is not None:
            return cached

        icon = QIcon()
        sizes = sorted({req} | {s for s in cls._EXTRA_SIZES if s <= max(req, 32)})
        disabled = _icon_mode("Disabled")
        for logical in sizes:
            for dpr in cls._DPRS:
                img = cls._render_logical(name, logical, dpr, dark)
                px = QPixmap.fromImage(img)
                px.setDevicePixelRatio(dpr)
                icon.addPixmap(px)
                dpx = QPixmap.fromImage(cls._disabled_image(img, dark))
                dpx.setDevicePixelRatio(dpr)
                icon.addPixmap(dpx, disabled)
        cls._cache[key] = icon
        return icon

    @classmethod
    def get_pixmap(cls, name: str, size: int = 32, dark: Optional[bool] = None,
                   dpr: float = 1.0) -> QPixmap:
        cls._hook_theme()
        if dark is None:
            dark = cls._theme_is_dark()
        px = QPixmap.fromImage(cls._render_logical(name, max(8, int(size)), float(dpr), bool(dark)))
        if dpr != 1.0:
            px.setDevicePixelRatio(float(dpr))
        return px

    @classmethod
    def _render_logical(cls, name: str, logical: int, dpr: float, dark: bool) -> QImage:
        """Render ``name`` at ``logical`` px (device size = logical * dpr), cached."""
        cache_key = (name, int(logical), float(dpr), cls.theme_signature(dark))
        cached = cls._image_cache.get(cache_key)
        if cached is not None:
            return cached

        dev = max(1, int(round(logical * dpr)))
        img = QImage(dev, dev, _fmt("Format_ARGB32_Premultiplied"))
        img.fill(0)
        painter = QPainter(img)
        painter.setRenderHint(_painter_enum("RenderHint", "Antialiasing"), True)
        for hint in ("TextAntialiasing", "SmoothPixmapTransform"):
            try:
                painter.setRenderHint(_painter_enum("RenderHint", hint), True)
            except Exception:
                pass
        painter.scale(dpr, dpr)
        snap = _SnapPainter(painter, dpr)
        draw_fn = getattr(cls, f"_draw_{name}", cls._draw_default)
        if name in ("arrow", "sheet_base"):
            draw_fn = cls._draw_default
        prev = (cls._cur_size, cls._cur_dark)
        saved = {role: getattr(cls, role) for role, _s, _k in _ROLE_SOURCES}
        cls._apply_palette(dark)
        cls._cur_size = float(logical)
        try:
            draw_fn(snap, float(logical))
        finally:
            painter.end()
            cls._cur_size, cls._cur_dark = prev
            for role, val in saved.items():
                setattr(cls, role, val)
        cls._image_cache[cache_key] = img
        return img

    @classmethod
    def _render_image(cls, name: str, px_size: int, dark: bool) -> QImage:
        """Back-compat: render at ``px_size`` device pixels (dpr 1)."""
        return cls._render_logical(name, int(px_size), 1.0, bool(dark))

    @classmethod
    def _render(cls, name: str, px_size: int, dark: bool) -> QPixmap:
        return QPixmap.fromImage(cls._render_image(name, px_size, dark))

    @classmethod
    def _disabled_image(cls, img: QImage, dark: bool) -> QImage:
        """Disabled variant: desaturated, pulled toward the theme's disabled grey, 45% alpha."""
        h = cls._palette_hex(dark)
        dis = QColor(h["_disabled"])
        out = img.convertToFormat(_fmt("Format_ARGB32"))
        w, hh = out.width(), out.height()
        try:
            import numpy as np
            ptr = out.bits()
            bpl = out.bytesPerLine()
            if hasattr(ptr, "setsize"):
                ptr.setsize(bpl * hh)
            arr = np.frombuffer(ptr, dtype=np.uint8).reshape(hh, bpl)[:, : w * 4].reshape(hh, w, 4).astype(np.float32)
            b, g, r, a = arr[..., 0], arr[..., 1], arr[..., 2], arr[..., 3]
            gray = 0.2126 * r + 0.7152 * g + 0.0722 * b
            # un-premultiplied by construction (ARGB32): blend gray toward disabled colour
            for idx, base in ((2, dis.red()), (1, dis.green()), (0, dis.blue())):
                arr[..., idx] = np.clip(base * 0.65 + gray * 0.35 - (0.35 * 128 if dark else 0.0) * 0.0, 0, 255)
            arr[..., 3] = a * 0.5
            res = np.ascontiguousarray(arr.astype(np.uint8))
            return QImage(res.data, w, hh, w * 4, _fmt("Format_ARGB32")).copy()
        except Exception:
            tinted = QImage(w, hh, _fmt("Format_ARGB32_Premultiplied"))
            tinted.fill(0)
            p = QPainter(tinted)
            p.setOpacity(0.5)
            p.drawImage(0, 0, img)
            p.setCompositionMode(_painter_enum("CompositionMode", "CompositionMode_SourceIn"))
            p.fillRect(0, 0, w, hh, dis)
            p.end()
            return tinted

    # ------------------------------------------------------------------
    # Drawing helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _font(family: str, px: float, bold: bool = True) -> QFont:
        """Pixel-sized font so glyph icons scale cleanly with icon resolution."""
        font = QFont(family)
        font.setPixelSize(max(1, int(round(px * 1.33))))
        if bold:
            font.setBold(True)
        return font

    @classmethod
    def _pen(cls, color: QColor, width: float, style=None, cap=None, join=None) -> QPen:
        """
        Crisp rounded-cap pen. While rendering, ``width`` (authored on the
        24-unit grid) is quantised to the size's stroke grammar bucket.
        """
        size = cls._cur_size
        if size > 0:
            w24 = float(width) / (size / 24.0)
            bucket = "regular"
            for limit, name in ((1.15, "hair"), (1.75, "regular"), (2.2, "bold"), (10 ** 6, "heavy")):
                if w24 <= limit:
                    bucket = name
                    break
            width = cls.stroke_width(size, bucket)
        pen = QPen(color, max(1.0, float(width)))
        pen.setStyle(cls.SOLID_LINE if style is None else style)
        pen.setCapStyle(cls.ROUND_CAP if cap is None else cap)
        pen.setJoinStyle(cls.ROUND_JOIN if join is None else join)
        return pen

    @classmethod
    def _grip_square(cls, p: QPainter, cx: float, cy: float, half: float,
                     fill: Optional[QColor] = None, border: Optional[QColor] = None):
        """Draw an AutoCAD square endpoint/vertex grip centered at (cx, cy)."""
        p.setPen(cls._pen(border or cls.C_BLUE, max(1.0, half * 0.45), join=cls.MITER_JOIN))
        p.setBrush(QBrush(fill or cls.C_AMBER))
        p.drawRect(QRectF(cx - half, cy - half, half * 2.0, half * 2.0))

    @classmethod
    def _grip_dot(cls, p: QPainter, cx: float, cy: float, r: float,
                  fill: Optional[QColor] = None):
        """Draw an AutoCAD circular control-point / center grip."""
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(fill or cls.C_AMBER))
        p.drawEllipse(QPointF(cx, cy), r, r)

    @classmethod
    def _draw_arrow(cls, p: QPainter, start: QPointF, tip: QPointF,
                    head_len: float, color: QColor):
        """Draw a crisp filled triangular arrowhead pointing from ``start`` to ``tip``."""
        dx = tip.x() - start.x()
        dy = tip.y() - start.y()
        dist = math.hypot(dx, dy)
        if dist < 1e-6:
            return
        ux, uy = dx / dist, dy / dist
        px, py = -uy, ux
        hw = head_len * 0.45
        base_x = tip.x() - ux * head_len
        base_y = tip.y() - uy * head_len
        tri = QPolygonF([
            tip,
            QPointF(base_x + px * hw, base_y + py * hw),
            QPointF(base_x - px * hw, base_y - py * hw),
        ])
        p.save()
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(color))
        p.drawPolygon(tri)
        p.restore()

    @classmethod
    def _draw_sheet_base(cls, p: QPainter, s: float, border: Optional[QColor] = None):
        """Shared crisp folded-corner document silhouette."""
        sc = s / 24.0
        p.setPen(cls._pen(border or cls.C_WHITE, 1.3 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        sheet = QPolygonF([
            QPointF(4.5 * sc, 2.5 * sc),
            QPointF(15.0 * sc, 2.5 * sc),
            QPointF(19.5 * sc, 7.0 * sc),
            QPointF(19.5 * sc, 21.5 * sc),
            QPointF(4.5 * sc, 21.5 * sc),
        ])
        p.drawPolygon(sheet)
        p.setBrush(QBrush(cls.C_FILL_ALT))
        fold = QPolygonF([
            QPointF(15.0 * sc, 2.5 * sc),
            QPointF(15.0 * sc, 7.0 * sc),
            QPointF(19.5 * sc, 7.0 * sc),
        ])
        p.drawPolygon(fold)

    # ------------------ Shared motifs (zoom lens, corner badges) ------------------

    @classmethod
    def _tint(cls, color: QColor, alpha: int) -> QColor:
        c = QColor(color)
        c.setAlpha(alpha)
        return c

    @classmethod
    def _lens(cls, p: QPainter, s: float, cx: float, cy: float, r: float,
              ring: Optional[QColor] = None, handle: bool = True):
        """Magnifier lens at (cx, cy) radius r (24-grid units) with a bottom-right handle."""
        sc = s / 24.0
        p.setPen(cls._pen(ring or cls.C_CYAN, 1.75 * sc))
        p.setBrush(QBrush(cls._tint(ring or cls.C_CYAN, 28)))
        p.drawEllipse(QPointF(cx * sc, cy * sc), r * sc, r * sc)
        if handle:
            k = r * 0.7071 + 0.9
            p.setPen(cls._pen(cls.C_WHITE, 2.1 * sc))
            p.drawLine(QPointF((cx + k) * sc, (cy + k) * sc), QPointF((cx + k + 4.4) * sc, (cy + k + 4.4) * sc))

    @classmethod
    def _badge(cls, p: QPainter, s: float, glyph: str, color: Optional[QColor] = None,
               cx: float = 18.0, cy: float = 18.0, r: float = 5.3):
        """Round corner badge with a tiny glyph: the shared 'variant' grammar."""
        sc = s / 24.0
        col = color or cls.C_AMBER
        p.setPen(cls._pen(col, 1.3 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawEllipse(QPointF(cx * sc, cy * sc), r * sc, r * sc)
        g = r * 0.52
        X, Y = cx, cy

        def P(dx, dy):
            return QPointF((X + dx) * sc, (Y + dy) * sc)

        p.setPen(cls._pen(col, 1.6 * sc))
        p.setBrush(cls.NO_BRUSH)
        if glyph == "plus":
            p.drawLine(P(-g, 0), P(g, 0))
            p.drawLine(P(0, -g), P(0, g))
        elif glyph == "minus":
            p.drawLine(P(-g, 0), P(g, 0))
        elif glyph == "check":
            p.drawPolyline(QPolygonF([P(-g, 0), P(-g * 0.25, g * 0.8), P(g, -g * 0.7)]))
        elif glyph == "x":
            p.drawLine(P(-g, -g), P(g, g))
            p.drawLine(P(-g, g), P(g, -g))
        elif glyph == "back":
            p.drawLine(P(g, 0), P(-g, 0))
            p.drawPolyline(QPolygonF([P(-g * 0.2, -g * 0.8), P(-g, 0), P(-g * 0.2, g * 0.8)]))
        elif glyph == "down":
            p.drawLine(P(0, -g), P(0, g))
            p.drawPolyline(QPolygonF([P(-g * 0.8, g * 0.2), P(0, g), P(g * 0.8, g * 0.2)]))
        elif glyph == "updown":
            p.drawLine(P(0, -g), P(0, g))
            p.drawPolyline(QPolygonF([P(-g * 0.7, -g * 0.3), P(0, -g), P(g * 0.7, -g * 0.3)]))
            p.drawPolyline(QPolygonF([P(-g * 0.7, g * 0.3), P(0, g), P(g * 0.7, g * 0.3)]))
        elif glyph == "pencil":
            p.drawLine(P(-g, g), P(g, -g))
            p.drawLine(P(-g, g), P(-g, g * 0.4))
        elif glyph == "pin":
            cls._grip_dot(p, X * sc, (Y - g * 0.3) * sc, g * 0.62 * sc, col)
            p.drawLine(P(0, g * 0.3), P(0, g))
        elif glyph == "dot":
            cls._grip_dot(p, X * sc, Y * sc, g * 0.6 * sc, col)
        elif glyph == "frame":
            p.drawRect(QRectF((X - g) * sc, (Y - g * 0.8) * sc, g * 2 * sc, g * 1.6 * sc))
        elif glyph == "i":
            cls._grip_dot(p, X * sc, (Y - g * 0.75) * sc, g * 0.28 * sc, col)
            p.drawLine(P(0, -g * 0.2), P(0, g * 0.85))
        elif glyph == "star":
            for ang in (0, 45, 90, 135):
                a = math.radians(ang)
                p.drawLine(P(-g * math.cos(a), -g * math.sin(a)), P(g * math.cos(a), g * math.sin(a)))
        elif glyph == "eq":
            p.drawLine(P(-g, -g * 0.4), P(g, -g * 0.4))
            p.drawLine(P(-g, g * 0.4), P(g, g * 0.4))

    # ------------------ Default Fallback ------------------

    @classmethod
    def _draw_default(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(QRectF(4.5 * sc, 4.5 * sc, 15.0 * sc, 15.0 * sc))

    # ------------------ Drawing Primitives (AutoCAD 2025) ------------------

    @classmethod
    def _draw_line(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.7 * sc))
        p.drawLine(QPointF(4.5 * sc, 19.5 * sc), QPointF(19.5 * sc, 4.5 * sc))
        cls._grip_square(p, 4.5 * sc, 19.5 * sc, 1.8 * sc, cls.C_CYAN, cls.C_BLUE)
        cls._grip_square(p, 19.5 * sc, 4.5 * sc, 1.8 * sc, cls.C_CYAN, cls.C_BLUE)

    @classmethod
    def _draw_polyline(cls, p: QPainter, s: float):
        sc = s / 24.0
        path = QPainterPath()
        path.moveTo(3.5 * sc, 18.0 * sc)
        path.lineTo(10.0 * sc, 6.0 * sc)
        path.lineTo(16.5 * sc, 14.5 * sc)
        path.lineTo(20.5 * sc, 5.5 * sc)
        p.setPen(cls._pen(cls.C_CYAN, 1.7 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawPath(path)
        for x, y in ((3.5, 18.0), (10.0, 6.0), (16.5, 14.5), (20.5, 5.5)):
            cls._grip_square(p, x * sc, y * sc, 1.45 * sc, cls.C_AMBER, cls.C_FILL)

    @classmethod
    def _draw_circle(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.7 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 8.2 * sc, 8.2 * sc)
        # Subtle radius guide to right edge
        p.setPen(cls._pen(cls.C_MUTED, 1.1 * sc, cls.DASH_LINE))
        p.drawLine(QPointF(12.0 * sc, 12.0 * sc), QPointF(20.2 * sc, 12.0 * sc))
        # Amber center & edge grips
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 1.9 * sc, cls.C_AMBER)
        cls._grip_dot(p, 20.2 * sc, 12.0 * sc, 1.4 * sc, cls.C_AMBER)

    @classmethod
    def _draw_arc(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.7 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(4.0 * sc, 4.0 * sc, 16.0 * sc, 16.0 * sc), 25 * 16, 205 * 16)
        # 3-point amber control grips on arc
        for ang_deg in (25.0, 127.5, 230.0):
            rad = math.radians(ang_deg)
            gx = 12.0 + 8.0 * math.cos(rad)
            gy = 12.0 - 8.0 * math.sin(rad)
            cls._grip_dot(p, gx * sc, gy * sc, 1.75 * sc, cls.C_AMBER)

    @classmethod
    def _draw_rectangle(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc, join=cls.MITER_JOIN))
        p.setBrush(QBrush(_qc(56, 189, 248, 32)))
        p.drawRect(QRectF(4.0 * sc, 6.0 * sc, 16.0 * sc, 12.0 * sc))
        cls._grip_square(p, 4.0 * sc, 6.0 * sc, 1.6 * sc, cls.C_AMBER, cls.C_FILL)
        cls._grip_square(p, 20.0 * sc, 18.0 * sc, 1.6 * sc, cls.C_AMBER, cls.C_FILL)

    @classmethod
    def _draw_polygon(cls, p: QPainter, s: float):
        sc = s / 24.0
        pts = []
        for i in range(6):
            ang = math.radians(i * 60.0 - 90.0)
            pts.append(QPointF((12.0 + 8.2 * math.cos(ang)) * sc, (12.0 + 8.2 * math.sin(ang)) * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 30)))
        p.drawPolygon(QPolygonF(pts))
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 1.6 * sc, cls.C_AMBER)

    @classmethod
    def _draw_ellipse(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QRectF(3.0 * sc, 6.5 * sc, 18.0 * sc, 11.0 * sc))
        p.setPen(cls._pen(cls.C_MUTED, 1.0 * sc, cls.DASH_LINE))
        p.drawLine(QPointF(3.0 * sc, 12.0 * sc), QPointF(21.0 * sc, 12.0 * sc))
        p.drawLine(QPointF(12.0 * sc, 6.5 * sc), QPointF(12.0 * sc, 17.5 * sc))
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 1.5 * sc, cls.C_AMBER)
        cls._grip_dot(p, 21.0 * sc, 12.0 * sc, 1.4 * sc, cls.C_AMBER)
        cls._grip_dot(p, 12.0 * sc, 6.5 * sc, 1.4 * sc, cls.C_AMBER)

    @classmethod
    def _draw_hatch(cls, p: QPainter, s: float):
        """Crisp ANSI31 hatch lines strictly clipped inside the boundary box."""
        sc = s / 24.0
        box = QRectF(4.0 * sc, 4.0 * sc, 16.0 * sc, 16.0 * sc)
        p.save()
        p.setClipRect(box)
        p.setPen(cls._pen(cls.C_AMBER, 1.2 * sc))
        for k in range(-4, 9):
            x0 = (4.0 + k * 4.0) * sc
            p.drawLine(QPointF(x0, 20.0 * sc), QPointF(x0 + 16.0 * sc, 4.0 * sc))
        p.restore()
        p.setPen(cls._pen(cls.C_WHITE, 1.5 * sc, join=cls.MITER_JOIN))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(box)

    @classmethod
    def _draw_spline(cls, p: QPainter, s: float):
        """AutoCAD Spline smooth S-curve with amber control vertices."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.setBrush(cls.NO_BRUSH)
        path = QPainterPath()
        path.moveTo(3.0 * sc, 13.0 * sc)
        path.cubicTo(6.0 * sc, 3.5 * sc, 10.5 * sc, 3.5 * sc, 12.0 * sc, 12.0 * sc)
        path.cubicTo(13.5 * sc, 20.5 * sc, 18.0 * sc, 20.5 * sc, 21.0 * sc, 11.0 * sc)
        p.drawPath(path)
        for x, y in ((3.0, 13.0), (8.0, 5.5), (16.0, 18.5), (21.0, 11.0)):
            cls._grip_dot(p, x * sc, y * sc, 1.55 * sc, cls.C_AMBER)

    @classmethod
    def _draw_revcloud(cls, p: QPainter, s: float):
        """Closed scalloped AutoCAD Revision Cloud."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.45 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 22)))
        # Build a clean closed cloud silhouette from 8 outward bumps
        bumps = [
            (6.5, 16.5), (4.5, 12.0), (6.5, 7.5), (11.5, 5.5),
            (17.0, 6.5), (19.5, 11.5), (17.5, 16.5), (12.0, 18.0),
        ]
        path = QPainterPath()
        n = len(bumps)
        path.moveTo(bumps[0][0] * sc, bumps[0][1] * sc)
        for i in range(n):
            x1, y1 = bumps[i]
            x2, y2 = bumps[(i + 1) % n]
            mx, my = (x1 + x2) * 0.5, (y1 + y2) * 0.5
            # Push midpoint outward from center (12, 12)
            vx, vy = mx - 12.0, my - 12.0
            norm = math.hypot(vx, vy) or 1.0
            cx = mx + (vx / norm) * 2.6
            cy = my + (vy / norm) * 2.6
            path.quadTo(cx * sc, cy * sc, x2 * sc, y2 * sc)
        path.closeSubpath()
        p.drawPath(path)

    @classmethod
    def _draw_wipeout(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.3 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(QRectF(3.5 * sc, 3.5 * sc, 12.5 * sc, 12.5 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.setPen(cls._pen(cls.C_CYAN, 1.55 * sc))
        p.drawRect(QRectF(8.0 * sc, 8.0 * sc, 12.5 * sc, 12.5 * sc))

    @classmethod
    def _draw_point(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.6 * sc))
        p.drawLine(QPointF(12.0 * sc, 4.5 * sc), QPointF(12.0 * sc, 19.5 * sc))
        p.drawLine(QPointF(4.5 * sc, 12.0 * sc), QPointF(19.5 * sc, 12.0 * sc))
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 2.2 * sc, cls.C_AMBER)

    @classmethod
    def _draw_xline(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.55 * sc))
        p.drawLine(QPointF(3.5 * sc, 20.5 * sc), QPointF(20.5 * sc, 3.5 * sc))
        cls._draw_arrow(p, QPointF(7.0 * sc, 17.0 * sc), QPointF(3.0 * sc, 21.0 * sc), 4.0 * sc, cls.C_AMBER)
        cls._draw_arrow(p, QPointF(17.0 * sc, 7.0 * sc), QPointF(21.0 * sc, 3.0 * sc), 4.0 * sc, cls.C_AMBER)

    @classmethod
    def _draw_ray(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.6 * sc))
        p.drawLine(QPointF(5.0 * sc, 19.0 * sc), QPointF(20.0 * sc, 4.0 * sc))
        cls._grip_dot(p, 5.0 * sc, 19.0 * sc, 2.0 * sc, cls.C_AMBER)
        cls._draw_arrow(p, QPointF(16.0 * sc, 8.0 * sc), QPointF(21.0 * sc, 3.0 * sc), 4.4 * sc, cls.C_AMBER)

    @classmethod
    def _draw_donut(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 3.2 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 6.5 * sc, 6.5 * sc)

    @classmethod
    def _draw_gradient(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls.NO_PEN)
        for i, alpha in enumerate((210, 150, 95, 50)):
            p.setBrush(QBrush(_qc(56, 189, 248, alpha)))
            p.drawRect(QRectF((4.5 + i * 3.75) * sc, 4.5 * sc, 3.85 * sc, 15.0 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 1.45 * sc, join=cls.MITER_JOIN))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(QRectF(4.5 * sc, 4.5 * sc, 15.0 * sc, 15.0 * sc))

    @classmethod
    def _draw_boundary(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.2 * sc))
        p.drawLine(QPointF(3.0 * sc, 7.0 * sc), QPointF(21.0 * sc, 7.0 * sc))
        p.drawLine(QPointF(3.0 * sc, 17.0 * sc), QPointF(21.0 * sc, 17.0 * sc))
        p.drawLine(QPointF(7.0 * sc, 3.0 * sc), QPointF(7.0 * sc, 21.0 * sc))
        p.drawLine(QPointF(17.0 * sc, 3.0 * sc), QPointF(17.0 * sc, 21.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.8 * sc, join=cls.MITER_JOIN))
        p.setBrush(QBrush(_qc(56, 189, 248, 45)))
        p.drawRect(QRectF(7.0 * sc, 7.0 * sc, 10.0 * sc, 10.0 * sc))

    @classmethod
    def _draw_region(cls, p: QPainter, s: float):
        sc = s / 24.0
        poly = QPolygonF([
            QPointF(4.5 * sc, 17.5 * sc),
            QPointF(8.0 * sc, 5.5 * sc),
            QPointF(19.5 * sc, 8.0 * sc),
            QPointF(16.5 * sc, 19.0 * sc),
        ])
        p.setPen(cls._pen(cls.C_CYAN, 1.6 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 75)))
        p.drawPolygon(poly)

    # ------------------ Modification Tools (AutoCAD 2025) ------------------

    @classmethod
    def _draw_move(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.drawLine(QPointF(12.0 * sc, 4.5 * sc), QPointF(12.0 * sc, 19.5 * sc))
        p.drawLine(QPointF(4.5 * sc, 12.0 * sc), QPointF(19.5 * sc, 12.0 * sc))
        cls._draw_arrow(p, QPointF(12.0 * sc, 8.0 * sc), QPointF(12.0 * sc, 2.5 * sc), 4.0 * sc, cls.C_AMBER)
        cls._draw_arrow(p, QPointF(12.0 * sc, 16.0 * sc), QPointF(12.0 * sc, 21.5 * sc), 4.0 * sc, cls.C_AMBER)
        cls._draw_arrow(p, QPointF(8.0 * sc, 12.0 * sc), QPointF(2.5 * sc, 12.0 * sc), 4.0 * sc, cls.C_AMBER)
        cls._draw_arrow(p, QPointF(16.0 * sc, 12.0 * sc), QPointF(21.5 * sc, 12.0 * sc), 4.0 * sc, cls.C_AMBER)

    @classmethod
    def _draw_copy(cls, p: QPainter, s: float):
        sc = s / 24.0
        # Original circle (muted)
        p.setPen(cls._pen(cls.C_MUTED, 1.45 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(8.5 * sc, 15.5 * sc), 4.8 * sc, 4.8 * sc)
        # Copied circle (bright cyan)
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 38)))
        p.drawEllipse(QPointF(15.5 * sc, 8.5 * sc), 4.8 * sc, 4.8 * sc)
        # Displacement amber arrow
        p.setPen(cls._pen(cls.C_AMBER, 1.3 * sc))
        p.drawLine(QPointF(9.0 * sc, 15.0 * sc), QPointF(14.5 * sc, 9.5 * sc))
        cls._draw_arrow(p, QPointF(11.0 * sc, 13.0 * sc), QPointF(15.5 * sc, 8.5 * sc), 3.6 * sc, cls.C_AMBER)

    @classmethod
    def _draw_rotate(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.75 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(4.5 * sc, 4.5 * sc, 15.0 * sc, 15.0 * sc), 45 * 16, 255 * 16)
        cls._draw_arrow(p, QPointF(14.5 * sc, 4.0 * sc), QPointF(19.2 * sc, 7.6 * sc), 4.6 * sc, cls.C_AMBER)
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 1.5 * sc, cls.C_AMBER)

    @classmethod
    def _draw_mirror(cls, p: QPainter, s: float):
        sc = s / 24.0
        # Mirror axis (amber/red dashed)
        p.setPen(cls._pen(cls.C_AMBER, 1.3 * sc, cls.DASH_LINE))
        p.drawLine(QPointF(12.0 * sc, 2.5 * sc), QPointF(12.0 * sc, 21.5 * sc))
        # Left triangle (original muted)
        p.setPen(cls._pen(cls.C_MUTED, 1.45 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawPolygon(QPolygonF([
            QPointF(9.8 * sc, 5.5 * sc),
            QPointF(3.5 * sc, 12.0 * sc),
            QPointF(9.8 * sc, 18.5 * sc),
        ]))
        # Right triangle (mirrored cyan)
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 45)))
        p.drawPolygon(QPolygonF([
            QPointF(14.2 * sc, 5.5 * sc),
            QPointF(20.5 * sc, 12.0 * sc),
            QPointF(14.2 * sc, 18.5 * sc),
        ]))

    @classmethod
    def _draw_scale(cls, p: QPainter, s: float):
        sc = s / 24.0
        # Original smaller square
        p.setPen(cls._pen(cls.C_MUTED, 1.4 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(QRectF(4.0 * sc, 12.0 * sc, 8.0 * sc, 8.0 * sc))
        # Scaled larger square
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 30)))
        p.drawRect(QRectF(4.0 * sc, 4.0 * sc, 16.0 * sc, 16.0 * sc))
        # Amber diagonal resize arrow
        p.setPen(cls._pen(cls.C_AMBER, 1.4 * sc))
        p.drawLine(QPointF(11.5 * sc, 12.5 * sc), QPointF(18.5 * sc, 5.5 * sc))
        cls._draw_arrow(p, QPointF(14.0 * sc, 10.0 * sc), QPointF(19.5 * sc, 4.5 * sc), 4.0 * sc, cls.C_AMBER)

    @classmethod
    def _draw_trim(cls, p: QPainter, s: float):
        sc = s / 24.0
        # Cutting boundary in cyan
        p.setPen(cls._pen(cls.C_CYAN, 1.75 * sc))
        p.drawLine(QPointF(12.0 * sc, 3.0 * sc), QPointF(12.0 * sc, 21.0 * sc))
        # Retained left segment (white)
        p.setPen(cls._pen(cls.C_WHITE, 1.65 * sc))
        p.drawLine(QPointF(3.0 * sc, 12.0 * sc), QPointF(12.0 * sc, 12.0 * sc))
        # Trimmed right segment (dotted amber/red)
        p.setPen(cls._pen(cls.C_AMBER, 1.45 * sc, cls.DOT_LINE))
        p.drawLine(QPointF(13.5 * sc, 12.0 * sc), QPointF(21.0 * sc, 12.0 * sc))
        # Crisp red X on trimmed tail
        p.setPen(cls._pen(cls.C_RED, 1.6 * sc))
        p.drawLine(QPointF(15.2 * sc, 9.2 * sc), QPointF(19.8 * sc, 14.8 * sc))
        p.drawLine(QPointF(19.8 * sc, 9.2 * sc), QPointF(15.2 * sc, 14.8 * sc))

    @classmethod
    def _draw_extend(cls, p: QPainter, s: float):
        sc = s / 24.0
        # Target boundary line in cyan
        p.setPen(cls._pen(cls.C_CYAN, 1.8 * sc))
        p.drawLine(QPointF(19.5 * sc, 3.0 * sc), QPointF(19.5 * sc, 21.0 * sc))
        # Existing segment (white)
        p.setPen(cls._pen(cls.C_WHITE, 1.65 * sc))
        p.drawLine(QPointF(3.0 * sc, 12.0 * sc), QPointF(11.5 * sc, 12.0 * sc))
        # Dashed amber extension + arrowhead
        p.setPen(cls._pen(cls.C_AMBER, 1.5 * sc, cls.DASH_LINE))
        p.drawLine(QPointF(11.5 * sc, 12.0 * sc), QPointF(17.5 * sc, 12.0 * sc))
        cls._draw_arrow(p, QPointF(14.0 * sc, 12.0 * sc), QPointF(19.0 * sc, 12.0 * sc), 4.2 * sc, cls.C_AMBER)

    @classmethod
    def _draw_fillet(cls, p: QPainter, s: float):
        sc = s / 24.0
        # Original sharp corner (muted dotted)
        p.setPen(cls._pen(cls.C_MUTED, 1.2 * sc, cls.DOT_LINE))
        p.drawLine(QPointF(11.5 * sc, 19.5 * sc), QPointF(19.5 * sc, 19.5 * sc))
        p.drawLine(QPointF(19.5 * sc, 19.5 * sc), QPointF(19.5 * sc, 11.5 * sc))
        # Retained straight legs (white)
        p.setPen(cls._pen(cls.C_WHITE, 1.65 * sc))
        p.drawLine(QPointF(4.0 * sc, 19.5 * sc), QPointF(11.5 * sc, 19.5 * sc))
        p.drawLine(QPointF(19.5 * sc, 4.0 * sc), QPointF(19.5 * sc, 11.5 * sc))
        # Highlighted rounded fillet arc (cyan)
        p.setPen(cls._pen(cls.C_CYAN, 1.9 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(3.5 * sc, 3.5 * sc, 16.0 * sc, 16.0 * sc), 270 * 16, 90 * 16)

    @classmethod
    def _draw_chamfer(cls, p: QPainter, s: float):
        sc = s / 24.0
        # Original sharp corner (muted dotted)
        p.setPen(cls._pen(cls.C_MUTED, 1.2 * sc, cls.DOT_LINE))
        p.drawLine(QPointF(12.5 * sc, 19.5 * sc), QPointF(19.5 * sc, 19.5 * sc))
        p.drawLine(QPointF(19.5 * sc, 19.5 * sc), QPointF(19.5 * sc, 12.5 * sc))
        # Straight legs (white)
        p.setPen(cls._pen(cls.C_WHITE, 1.65 * sc))
        p.drawLine(QPointF(4.0 * sc, 19.5 * sc), QPointF(12.5 * sc, 19.5 * sc))
        p.drawLine(QPointF(19.5 * sc, 4.0 * sc), QPointF(19.5 * sc, 12.5 * sc))
        # Bevel segment (cyan)
        p.setPen(cls._pen(cls.C_CYAN, 1.95 * sc))
        p.drawLine(QPointF(12.5 * sc, 19.5 * sc), QPointF(19.5 * sc, 12.5 * sc))

    @classmethod
    def _draw_offset(cls, p: QPainter, s: float):
        sc = s / 24.0
        # Original curve (muted)
        p.setPen(cls._pen(cls.C_MUTED, 1.5 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(4.0 * sc, 4.0 * sc, 20.0 * sc, 20.0 * sc), 90 * 16, 90 * 16)
        # Offset parallel curve (bright cyan)
        p.setPen(cls._pen(cls.C_CYAN, 1.8 * sc))
        p.drawArc(QRectF(9.5 * sc, 9.5 * sc, 16.0 * sc, 16.0 * sc), 90 * 16, 90 * 16)
        # Amber offset distance arrow
        p.setPen(cls._pen(cls.C_AMBER, 1.3 * sc))
        p.drawLine(QPointF(7.5 * sc, 7.5 * sc), QPointF(12.5 * sc, 12.5 * sc))
        cls._draw_arrow(p, QPointF(9.0 * sc, 9.0 * sc), QPointF(13.5 * sc, 13.5 * sc), 3.6 * sc, cls.C_AMBER)

    @classmethod
    def _draw_stretch(cls, p: QPainter, s: float):
        sc = s / 24.0
        # Crossing window box (dashed cyan)
        p.setPen(cls._pen(cls.C_CYAN, 1.35 * sc, cls.DASH_LINE))
        p.setBrush(QBrush(_qc(56, 189, 248, 28)))
        p.drawRect(QRectF(4.0 * sc, 6.5 * sc, 10.5 * sc, 11.0 * sc))
        # Bold amber stretch arrow
        p.setPen(cls._pen(cls.C_AMBER, 1.75 * sc))
        p.drawLine(QPointF(11.5 * sc, 12.0 * sc), QPointF(19.0 * sc, 12.0 * sc))
        cls._draw_arrow(p, QPointF(14.5 * sc, 12.0 * sc), QPointF(21.0 * sc, 12.0 * sc), 4.6 * sc, cls.C_AMBER)

    @classmethod
    def _draw_array(cls, p: QPainter, s: float):
        sc = s / 24.0
        for row in range(3):
            for col in range(3):
                is_src = (row == 2 and col == 0)
                c = cls.C_AMBER if is_src else cls.C_CYAN
                p.setPen(cls._pen(c, 1.2 * sc, join=cls.MITER_JOIN))
                p.setBrush(QBrush(QColor(c.red(), c.green(), c.blue(), 110 if is_src else 65)))
                p.drawRect(QRectF((3.8 + col * 6.0) * sc, (3.8 + row * 6.0) * sc, 4.2 * sc, 4.2 * sc))

    @classmethod
    def _draw_array_rect(cls, p: QPainter, s: float):
        """Rectangular array: 2x3 grid of copies with offset rulers."""
        sc = s / 24.0
        for r in range(2):
            for c in range(3):
                first = (r == 0 and c == 0)
                p.setPen(cls._pen(cls.C_WHITE if first else cls.C_CYAN, 1.3 * sc))
                p.setBrush(QBrush(cls._tint(cls.C_CYAN, 0 if first else 40)))
                p.drawRect(QRectF((3.2 + c * 6.2) * sc, (7.0 + r * 8.0) * sc, 4.4 * sc, 5.0 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.3 * sc))
        p.drawLine(QPointF(3.2 * sc, 3.6 * sc), QPointF(20.0 * sc, 3.6 * sc))
        p.drawLine(QPointF(21.6 * sc, 7.0 * sc), QPointF(21.6 * sc, 20.0 * sc))

    @classmethod
    def _draw_array_polar(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 1.8 * sc, cls.C_AMBER)
        p.setPen(cls._pen(cls.C_CYAN, 1.3 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 55)))
        for i in range(6):
            ang = math.radians(i * 60.0)
            cx = 12.0 + 7.4 * math.cos(ang)
            cy = 12.0 + 7.4 * math.sin(ang)
            p.drawEllipse(QPointF(cx * sc, cy * sc), 2.1 * sc, 2.1 * sc)

    @classmethod
    def _draw_array_path(cls, p: QPainter, s: float):
        sc = s / 24.0
        path = QPainterPath()
        path.moveTo(4.0 * sc, 18.5 * sc)
        path.quadTo(11.0 * sc, 4.0 * sc, 20.0 * sc, 7.0 * sc)
        p.setPen(cls._pen(cls.C_MUTED, 1.25 * sc, cls.DASH_LINE))
        p.setBrush(cls.NO_BRUSH)
        p.drawPath(path)
        for t in (0.12, 0.48, 0.85):
            pt = path.pointAtPercent(t)
            cls._grip_square(p, pt.x(), pt.y(), 1.9 * sc, cls.C_CYAN, cls.C_BLUE)

    @classmethod
    def _draw_erase(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.save()
        p.translate(12.0 * sc, 11.5 * sc)
        p.rotate(38)
        p.setPen(cls._pen(cls.C_WHITE, 1.25 * sc, join=cls.MITER_JOIN))
        p.setBrush(QBrush(_qc(239, 108, 125)))
        p.drawRoundedRect(QRectF(-3.8 * sc, -7.8 * sc, 7.6 * sc, 7.8 * sc), 1.2 * sc, 1.2 * sc)
        p.setBrush(QBrush(cls.C_CYAN))
        p.drawRect(QRectF(-3.8 * sc, 0.0, 7.6 * sc, 6.8 * sc))
        p.restore()
        # Erase swipe line
        p.setPen(cls._pen(cls.C_AMBER, 1.4 * sc))
        p.drawLine(QPointF(4.0 * sc, 20.0 * sc), QPointF(17.5 * sc, 20.0 * sc))

    @classmethod
    def _draw_explode(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.55 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 35)))
        p.drawRect(QRectF(8.2 * sc, 8.2 * sc, 7.6 * sc, 7.6 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.45 * sc))
        for dx, dy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            p.drawLine(
                QPointF((12.0 + dx * 4.5) * sc, (12.0 + dy * 4.5) * sc),
                QPointF((12.0 + dx * 8.2) * sc, (12.0 + dy * 8.2) * sc),
            )

    @classmethod
    def _draw_break(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.65 * sc))
        p.drawLine(QPointF(3.0 * sc, 12.0 * sc), QPointF(8.8 * sc, 12.0 * sc))
        p.drawLine(QPointF(15.2 * sc, 12.0 * sc), QPointF(21.0 * sc, 12.0 * sc))
        cls._grip_dot(p, 8.8 * sc, 12.0 * sc, 1.7 * sc, cls.C_AMBER)
        cls._grip_dot(p, 15.2 * sc, 12.0 * sc, 1.7 * sc, cls.C_AMBER)

    @classmethod
    def _draw_break_at_point(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.65 * sc))
        p.drawLine(QPointF(3.0 * sc, 12.0 * sc), QPointF(10.5 * sc, 12.0 * sc))
        p.drawLine(QPointF(13.5 * sc, 12.0 * sc), QPointF(21.0 * sc, 12.0 * sc))
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 2.0 * sc, cls.C_AMBER)

    @classmethod
    def _draw_join(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.65 * sc))
        p.drawLine(QPointF(3.0 * sc, 16.5 * sc), QPointF(11.5 * sc, 8.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.drawLine(QPointF(11.5 * sc, 8.0 * sc), QPointF(21.0 * sc, 16.5 * sc))
        cls._grip_dot(p, 11.5 * sc, 8.0 * sc, 1.85 * sc, cls.C_AMBER)

    @classmethod
    def _draw_align(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.7 * sc))
        p.drawLine(QPointF(4.0 * sc, 4.0 * sc), QPointF(4.0 * sc, 20.0 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 1.4 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 45)))
        p.drawRect(QRectF(7.0 * sc, 6.0 * sc, 13.0 * sc, 4.5 * sc))
        p.drawRect(QRectF(7.0 * sc, 13.5 * sc, 8.5 * sc, 4.5 * sc))

    @classmethod
    def _draw_pedit(cls, p: QPainter, s: float):
        cls._draw_polyline(p, s)
        cls._badge(p, s, "pencil", cls.C_AMBER)

    @classmethod
    def _draw_lengthen(cls, p: QPainter, s: float):
        """Lengthen: existing segment with a dashed amber extension and a delta ruler."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.65 * sc))
        p.drawLine(QPointF(3.0 * sc, 15.0 * sc), QPointF(12.0 * sc, 15.0 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.5 * sc, cls.DASH_LINE))
        p.drawLine(QPointF(12.0 * sc, 15.0 * sc), QPointF(19.0 * sc, 15.0 * sc))
        cls._draw_arrow(p, QPointF(15.5 * sc, 15.0 * sc), QPointF(21.0 * sc, 15.0 * sc), 4.4 * sc, cls.C_AMBER)
        p.setPen(cls._pen(cls.C_CYAN, 1.4 * sc))
        p.drawLine(QPointF(12.0 * sc, 8.0 * sc), QPointF(21.0 * sc, 8.0 * sc))
        p.drawLine(QPointF(12.0 * sc, 6.2 * sc), QPointF(12.0 * sc, 9.8 * sc))
        p.drawLine(QPointF(21.0 * sc, 6.2 * sc), QPointF(21.0 * sc, 9.8 * sc))

    @classmethod
    def _draw_reverse(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.6 * sc))
        p.drawLine(QPointF(4.0 * sc, 9.0 * sc), QPointF(19.0 * sc, 9.0 * sc))
        cls._draw_arrow(p, QPointF(14.0 * sc, 9.0 * sc), QPointF(20.5 * sc, 9.0 * sc), 4.2 * sc, cls.C_CYAN)
        p.setPen(cls._pen(cls.C_AMBER, 1.6 * sc))
        p.drawLine(QPointF(5.0 * sc, 15.0 * sc), QPointF(20.0 * sc, 15.0 * sc))
        cls._draw_arrow(p, QPointF(10.0 * sc, 15.0 * sc), QPointF(3.5 * sc, 15.0 * sc), 4.2 * sc, cls.C_AMBER)

    @classmethod
    def _draw_matchprop(cls, p: QPainter, s: float):
        """AutoCAD Match Properties Paintbrush."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL_ALT))
        p.drawRect(QRectF(4.0 * sc, 3.0 * sc, 13.5 * sc, 5.5 * sc))
        p.drawPolyline(QPolygonF([
            QPointF(17.5 * sc, 5.8 * sc),
            QPointF(20.0 * sc, 5.8 * sc),
            QPointF(20.0 * sc, 11.0 * sc),
            QPointF(11.0 * sc, 11.0 * sc),
            QPointF(11.0 * sc, 14.0 * sc),
        ]))
        p.setBrush(QBrush(cls.C_CYAN))
        p.setPen(cls._pen(cls.C_BLUE, 1.0 * sc))
        p.drawRoundedRect(QRectF(9.2 * sc, 14.0 * sc, 3.6 * sc, 7.5 * sc), 1.0 * sc, 1.0 * sc)

    @classmethod
    def _draw_match_properties(cls, p: QPainter, s: float):
        cls._draw_matchprop(p, s)
        cls._badge(p, s, "eq", cls.C_GREEN)

    # ------------------ Annotation & Dimensions ------------------

    @classmethod
    def _draw_text(cls, p: QPainter, s: float):
        """Text: stroke-drawn capital A (no font dependency)."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 2.0 * sc, join=cls.MITER_JOIN))
        p.setBrush(cls.NO_BRUSH)
        p.drawPolyline(QPolygonF([QPointF(4.8 * sc, 19.5 * sc), QPointF(12.0 * sc, 4.0 * sc), QPointF(19.2 * sc, 19.5 * sc)]))
        p.setPen(cls._pen(cls.C_AMBER, 1.6 * sc))
        p.drawLine(QPointF(7.6 * sc, 14.4 * sc), QPointF(16.4 * sc, 14.4 * sc))

    @classmethod
    def _draw_mtext(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setFont(cls._font("Segoe UI", s * 0.44, bold=True))
        p.setPen(cls.C_CYAN)
        p.drawText(QRectF(1.5 * sc, 3.5 * sc, 10.0 * sc, 15.0 * sc), cls.ALIGN_CENTER, "A")
        p.setPen(cls._pen(cls.C_WHITE, 1.4 * sc))
        p.drawLine(QPointF(12.2 * sc, 7.5 * sc), QPointF(21.2 * sc, 7.5 * sc))
        p.drawLine(QPointF(12.2 * sc, 12.0 * sc), QPointF(21.2 * sc, 12.0 * sc))
        p.drawLine(QPointF(12.2 * sc, 16.5 * sc), QPointF(18.2 * sc, 16.5 * sc))

    @classmethod
    def _draw_dimension(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.3 * sc))
        p.drawLine(QPointF(4.0 * sc, 5.5 * sc), QPointF(4.0 * sc, 19.0 * sc))
        p.drawLine(QPointF(20.0 * sc, 5.5 * sc), QPointF(20.0 * sc, 19.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.drawLine(QPointF(4.5 * sc, 10.5 * sc), QPointF(19.5 * sc, 10.5 * sc))
        cls._draw_arrow(p, QPointF(9.0 * sc, 10.5 * sc), QPointF(4.2 * sc, 10.5 * sc), 3.6 * sc, cls.C_CYAN)
        cls._draw_arrow(p, QPointF(15.0 * sc, 10.5 * sc), QPointF(19.8 * sc, 10.5 * sc), 3.6 * sc, cls.C_CYAN)
        p.setPen(cls._pen(cls.C_AMBER, 1.5 * sc))
        p.drawLine(QPointF(9.2 * sc, 6.2 * sc), QPointF(14.8 * sc, 6.2 * sc))

    @classmethod
    def _draw_dim_linear(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.3 * sc))
        p.drawLine(QPointF(3.5 * sc, 6.0 * sc), QPointF(3.5 * sc, 18.5 * sc))
        p.drawLine(QPointF(20.5 * sc, 6.0 * sc), QPointF(20.5 * sc, 18.5 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.drawLine(QPointF(4.0 * sc, 12.0 * sc), QPointF(20.0 * sc, 12.0 * sc))
        cls._draw_arrow(p, QPointF(9.0 * sc, 12.0 * sc), QPointF(3.7 * sc, 12.0 * sc), 3.8 * sc, cls.C_CYAN)
        cls._draw_arrow(p, QPointF(15.0 * sc, 12.0 * sc), QPointF(20.3 * sc, 12.0 * sc), 3.8 * sc, cls.C_CYAN)

    @classmethod
    def _draw_dim_aligned(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.save()
        p.translate(12.0 * sc, 12.0 * sc)
        p.rotate(-35)
        p.setPen(cls._pen(cls.C_MUTED, 1.3 * sc))
        p.drawLine(QPointF(-8.5 * sc, -4.8 * sc), QPointF(-8.5 * sc, 4.8 * sc))
        p.drawLine(QPointF(8.5 * sc, -4.8 * sc), QPointF(8.5 * sc, 4.8 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.drawLine(QPointF(-8.0 * sc, 0.0), QPointF(8.0 * sc, 0.0))
        cls._draw_arrow(p, QPointF(-3.0 * sc, 0.0), QPointF(-8.3 * sc, 0.0), 3.6 * sc, cls.C_CYAN)
        cls._draw_arrow(p, QPointF(3.0 * sc, 0.0), QPointF(8.3 * sc, 0.0), 3.6 * sc, cls.C_CYAN)
        p.restore()

    @classmethod
    def _draw_dim_angular(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.45 * sc))
        p.drawLine(QPointF(4.5 * sc, 19.0 * sc), QPointF(20.5 * sc, 19.0 * sc))
        p.drawLine(QPointF(4.5 * sc, 19.0 * sc), QPointF(18.0 * sc, 5.5 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.55 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(-5.0 * sc, 9.5 * sc, 19.0 * sc, 19.0 * sc), 0, 45 * 16)
        p.setPen(cls.C_AMBER)
        p.setFont(cls._font("Segoe UI", s * 0.24, bold=True))
        p.drawText(QRectF(12.5 * sc, 10.0 * sc, 8.0 * sc, 8.0 * sc), cls.ALIGN_CENTER, "°")

    @classmethod
    def _draw_dim_radius(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.45 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 8.2 * sc, 8.2 * sc)
        p.setPen(cls._pen(cls.C_CYAN, 1.55 * sc))
        p.drawLine(QPointF(12.0 * sc, 12.0 * sc), QPointF(17.5 * sc, 6.5 * sc))
        cls._draw_arrow(p, QPointF(14.0 * sc, 10.0 * sc), QPointF(18.0 * sc, 6.0 * sc), 3.8 * sc, cls.C_CYAN)
        p.setPen(cls.C_AMBER)
        p.setFont(cls._font("Segoe UI", s * 0.25, bold=True))
        p.drawText(QRectF(5.5 * sc, 5.5 * sc, 7.0 * sc, 7.0 * sc), cls.ALIGN_CENTER, "R")

    @classmethod
    def _draw_dim_diameter(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.45 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 7.2 * sc, 7.2 * sc)
        p.setPen(cls._pen(cls.C_CYAN, 1.45 * sc))
        p.drawLine(QPointF(19.5 * sc, 4.5 * sc), QPointF(4.5 * sc, 19.5 * sc))
        cls._draw_arrow(p, QPointF(9.5 * sc, 14.5 * sc), QPointF(6.5 * sc, 17.5 * sc), 3.4 * sc, cls.C_CYAN)
        cls._draw_arrow(p, QPointF(14.5 * sc, 9.5 * sc), QPointF(17.5 * sc, 6.5 * sc), 3.4 * sc, cls.C_CYAN)
        p.setFont(cls._font("Segoe UI", s * 0.24, bold=True))
        p.setPen(cls.C_AMBER)
        p.drawText(QRectF(13.5 * sc, 1.0 * sc, 9.5 * sc, 8.0 * sc), cls.ALIGN_CENTER, "Ø")

    @classmethod
    def _draw_diameter(cls, p: QPainter, s: float):
        """Bare diameter symbol: circle with a diagonal slash."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.8 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 6.6 * sc, 6.6 * sc)
        p.setPen(cls._pen(cls.C_AMBER, 1.8 * sc))
        p.drawLine(QPointF(4.4 * sc, 19.6 * sc), QPointF(19.6 * sc, 4.4 * sc))

    @classmethod
    def _draw_dim_arclength(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.4 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(4.0 * sc, 9.0 * sc, 16.0 * sc, 14.0 * sc), 25 * 16, 130 * 16)
        p.setPen(cls._pen(cls.C_CYAN, 1.6 * sc))
        p.drawArc(QRectF(2.5 * sc, 4.0 * sc, 19.0 * sc, 14.0 * sc), 25 * 16, 130 * 16)

    @classmethod
    def _draw_dim_ordinate(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.drawPolyline(QPolygonF([QPointF(6.0 * sc, 19.0 * sc), QPointF(6.0 * sc, 9.0 * sc), QPointF(12.0 * sc, 5.0 * sc)]))
        cls._grip_dot(p, 6.0 * sc, 19.0 * sc, 1.8 * sc, cls.C_AMBER)
        p.setFont(cls._font("Segoe UI", s * 0.24, bold=True))
        p.setPen(cls.C_WHITE)
        p.drawText(QRectF(12.0 * sc, 3.0 * sc, 10.0 * sc, 9.0 * sc), cls.ALIGN_CENTER, "X")

    @classmethod
    def _draw_dim_continue(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.2 * sc))
        for x in (3.5, 11.5, 20.5):
            p.drawLine(QPointF(x * sc, 6.0 * sc), QPointF(x * sc, 18.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.drawLine(QPointF(3.5 * sc, 12.0 * sc), QPointF(20.5 * sc, 12.0 * sc))
        cls._grip_dot(p, 11.5 * sc, 12.0 * sc, 1.6 * sc, cls.C_AMBER)

    @classmethod
    def _draw_dim_baseline(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.2 * sc))
        p.drawLine(QPointF(4.0 * sc, 4.0 * sc), QPointF(4.0 * sc, 20.0 * sc))
        p.drawLine(QPointF(14.0 * sc, 11.0 * sc), QPointF(14.0 * sc, 20.0 * sc))
        p.drawLine(QPointF(20.0 * sc, 5.0 * sc), QPointF(20.0 * sc, 20.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.drawLine(QPointF(4.0 * sc, 14.0 * sc), QPointF(14.0 * sc, 14.0 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.5 * sc))
        p.drawLine(QPointF(4.0 * sc, 8.0 * sc), QPointF(20.0 * sc, 8.0 * sc))

    @classmethod
    def _draw_qdim(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.3 * sc))
        p.drawLine(QPointF(4.0 * sc, 18.0 * sc), QPointF(4.0 * sc, 5.0 * sc))
        p.drawLine(QPointF(20.0 * sc, 18.0 * sc), QPointF(20.0 * sc, 5.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.drawLine(QPointF(4.5 * sc, 8.0 * sc), QPointF(19.5 * sc, 8.0 * sc))
        cls._draw_arrow(p, QPointF(9.0 * sc, 8.0 * sc), QPointF(4.0 * sc, 8.0 * sc), 3.8 * sc, cls.C_CYAN)
        cls._draw_arrow(p, QPointF(15.0 * sc, 8.0 * sc), QPointF(20.0 * sc, 8.0 * sc), 3.8 * sc, cls.C_CYAN)
        p.setFont(cls._font("Segoe UI", s * 0.28, bold=True))
        p.setPen(cls.C_AMBER)
        p.drawText(QRectF(7.0 * sc, 10.5 * sc, 10.0 * sc, 10.0 * sc), cls.ALIGN_CENTER, "Q")

    @classmethod
    def _draw_leader(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_AMBER, 1.65 * sc))
        p.drawLine(QPointF(4.5 * sc, 18.0 * sc), QPointF(13.0 * sc, 9.5 * sc))
        p.drawLine(QPointF(13.0 * sc, 9.5 * sc), QPointF(20.5 * sc, 9.5 * sc))
        cls._draw_arrow(p, QPointF(9.5 * sc, 13.0 * sc), QPointF(4.0 * sc, 18.5 * sc), 4.6 * sc, cls.C_AMBER)

    @classmethod
    def _draw_mleader_add(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_leader(p, s)
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_GREEN))
        p.drawEllipse(QRectF(14.0 * sc, 14.0 * sc, 8.0 * sc, 8.0 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 1.45 * sc))
        p.drawLine(QPointF(18.0 * sc, 15.8 * sc), QPointF(18.0 * sc, 20.2 * sc))
        p.drawLine(QPointF(15.8 * sc, 18.0 * sc), QPointF(20.2 * sc, 18.0 * sc))

    @classmethod
    def _draw_mleader_remove(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_leader(p, s)
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_RED))
        p.drawEllipse(QRectF(14.0 * sc, 14.0 * sc, 8.0 * sc, 8.0 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 1.45 * sc))
        p.drawLine(QPointF(15.8 * sc, 18.0 * sc), QPointF(20.2 * sc, 18.0 * sc))

    @classmethod
    def _draw_mleader_style(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_leader(p, s)
        p.setPen(cls._pen(cls.C_AMBER, 1.4 * sc))
        p.setBrush(QBrush(cls.C_FILL_ALT))
        p.drawEllipse(QRectF(14.8 * sc, 2.2 * sc, 7.0 * sc, 7.0 * sc))
        cls._grip_dot(p, 18.3 * sc, 5.7 * sc, 1.3 * sc, cls.C_AMBER)

    @classmethod
    def _draw_gis_leader(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_GREEN, 1.4 * sc))
        p.setBrush(QBrush(_qc(52, 211, 153, 55)))
        p.drawPolygon(QPolygonF([
            QPointF(2.8 * sc, 20.2 * sc),
            QPointF(10.0 * sc, 20.2 * sc),
            QPointF(6.4 * sc, 14.0 * sc),
        ]))
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.drawLine(QPointF(6.8 * sc, 13.8 * sc), QPointF(13.5 * sc, 7.2 * sc))
        p.drawLine(QPointF(13.5 * sc, 7.2 * sc), QPointF(21.0 * sc, 7.2 * sc))
        cls._draw_arrow(p, QPointF(10.5 * sc, 10.1 * sc), QPointF(6.4 * sc, 14.2 * sc), 4.0 * sc, cls.C_CYAN)

    @classmethod
    def _draw_table(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.45 * sc, join=cls.MITER_JOIN))
        p.setBrush(QBrush(_qc(56, 189, 248, 45)))
        p.drawRect(QRectF(4.0 * sc, 4.5 * sc, 16.0 * sc, 4.2 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(QRectF(4.0 * sc, 4.5 * sc, 16.0 * sc, 15.0 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 1.15 * sc))
        p.drawLine(QPointF(4.0 * sc, 13.8 * sc), QPointF(20.0 * sc, 13.8 * sc))
        p.drawLine(QPointF(12.0 * sc, 8.7 * sc), QPointF(12.0 * sc, 19.5 * sc))

    @classmethod
    def _draw_table_edit(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_table(p, s)
        p.setPen(cls._pen(cls.C_AMBER, 1.8 * sc))
        p.drawLine(QPointF(11.0 * sc, 18.0 * sc), QPointF(20.5 * sc, 8.5 * sc))
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_RED))
        p.drawPolygon(QPolygonF([
            QPointF(10.0 * sc, 19.0 * sc),
            QPointF(12.0 * sc, 17.0 * sc),
            QPointF(9.0 * sc, 20.0 * sc),
        ]))

    # ------------------ Layers, Properties & Blocks ------------------

    @classmethod
    def _draw_layer_properties(cls, p: QPainter, s: float):
        sc = s / 24.0
        layers = (
            (cls.C_GREEN, 16.5),
            (cls.C_AMBER, 12.0),
            (cls.C_CYAN, 7.5),
        )
        for color, cy in layers:
            p.setPen(cls._pen(color.lighter(120), 1.0 * sc))
            p.setBrush(QBrush(color))
            poly = QPolygonF([
                QPointF(12.0 * sc, (cy - 3.2) * sc),
                QPointF(20.5 * sc, cy * sc),
                QPointF(12.0 * sc, (cy + 3.2) * sc),
                QPointF(3.5 * sc, cy * sc),
            ])
            p.drawPolygon(poly)

    @classmethod
    def _draw_layer_current(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_layer_properties(p, s)
        p.setPen(cls._pen(cls.C_GREEN, 2.0 * sc))
        p.drawLine(QPointF(14.0 * sc, 15.8 * sc), QPointF(16.8 * sc, 18.6 * sc))
        p.drawLine(QPointF(16.8 * sc, 18.6 * sc), QPointF(21.2 * sc, 12.5 * sc))

    @classmethod
    def _draw_layer_new(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_layer_properties(p, s)
        p.setPen(cls._pen(cls.C_AMBER, 2.0 * sc))
        p.drawLine(QPointF(18.0 * sc, 13.0 * sc), QPointF(18.0 * sc, 20.5 * sc))
        p.drawLine(QPointF(14.2 * sc, 16.8 * sc), QPointF(21.8 * sc, 16.8 * sc))

    @classmethod
    def _draw_layer_on(cls, p: QPainter, s: float):
        """Lit AutoCAD layer lightbulb (ON)."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_AMBER, 1.3 * sc))
        p.setBrush(QBrush(_qc(250, 204, 21)))
        p.drawEllipse(QPointF(12.0 * sc, 9.5 * sc), 5.2 * sc, 5.2 * sc)
        p.setPen(cls._pen(cls.C_WHITE, 1.3 * sc))
        p.setBrush(QBrush(cls.C_MUTED))
        p.drawRect(QRectF(9.5 * sc, 15.2 * sc, 5.0 * sc, 3.8 * sc))
        p.drawLine(QPointF(10.5 * sc, 20.5 * sc), QPointF(13.5 * sc, 20.5 * sc))

    @classmethod
    def _draw_layer_off(cls, p: QPainter, s: float):
        """Dimmed AutoCAD layer lightbulb (OFF)."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.3 * sc))
        p.setBrush(QBrush(cls.C_FILL_ALT))
        p.drawEllipse(QPointF(12.0 * sc, 9.5 * sc), 5.2 * sc, 5.2 * sc)
        p.drawRect(QRectF(9.5 * sc, 15.2 * sc, 5.0 * sc, 3.8 * sc))

    @classmethod
    def _draw_layer_thaw(cls, p: QPainter, s: float):
        """AutoCAD Layer Thaw Golden Sun."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_AMBER, 1.4 * sc))
        p.setBrush(QBrush(cls.C_AMBER))
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 3.6 * sc, 3.6 * sc)
        for i in range(8):
            ang = math.radians(i * 45.0)
            p.drawLine(
                QPointF((12.0 + 5.4 * math.cos(ang)) * sc, (12.0 + 5.4 * math.sin(ang)) * sc),
                QPointF((12.0 + 8.6 * math.cos(ang)) * sc, (12.0 + 8.6 * math.sin(ang)) * sc),
            )

    @classmethod
    def _draw_layer_freeze(cls, p: QPainter, s: float):
        """AutoCAD Layer Freeze Snowflake."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.45 * sc))
        p.setBrush(cls.NO_BRUSH)
        cx, cy = 12.0 * sc, 12.0 * sc
        for i in range(3):
            ang = math.radians(i * 60.0)
            dx, dy = 8.2 * sc * math.cos(ang), 8.2 * sc * math.sin(ang)
            p.drawLine(QPointF(cx - dx, cy - dy), QPointF(cx + dx, cy + dy))
        cls._grip_dot(p, cx, cy, 1.8 * sc, cls.C_WHITE)

    @classmethod
    def _draw_layer_lock(cls, p: QPainter, s: float):
        """AutoCAD Layer Lock Padlock."""
        sc = s / 24.0
        p.setBrush(cls.NO_BRUSH)
        p.setPen(cls._pen(cls.C_AMBER, 1.65 * sc))
        p.drawArc(QRectF(7.8 * sc, 4.5 * sc, 8.4 * sc, 10.0 * sc), 0, 180 * 16)
        p.setBrush(QBrush(cls.C_AMBER))
        p.setPen(cls._pen(cls.C_AMBER, 1.0 * sc))
        p.drawRoundedRect(QRectF(5.5 * sc, 10.8 * sc, 13.0 * sc, 9.2 * sc), 1.4 * sc, 1.4 * sc)
        cls._grip_dot(p, 12.0 * sc, 15.4 * sc, 1.3 * sc, cls.C_FILL)

    @classmethod
    def _draw_layer_unlock(cls, p: QPainter, s: float):
        """AutoCAD Layer Unlock Open Padlock."""
        sc = s / 24.0
        p.setBrush(cls.NO_BRUSH)
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.drawArc(QRectF(10.5 * sc, 4.2 * sc, 8.0 * sc, 9.5 * sc), 0, 165 * 16)
        p.setBrush(QBrush(cls.C_FILL_ALT))
        p.setPen(cls._pen(cls.C_CYAN, 1.45 * sc))
        p.drawRoundedRect(QRectF(5.5 * sc, 10.8 * sc, 12.5 * sc, 9.2 * sc), 1.4 * sc, 1.4 * sc)

    @classmethod
    def _draw_layer_isolate(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_layer_properties(p, s)
        p.setPen(cls._pen(cls.C_WHITE, 1.6 * sc))
        p.drawEllipse(QPointF(17.5 * sc, 17.5 * sc), 4.0 * sc, 4.0 * sc)
        cls._grip_dot(p, 17.5 * sc, 17.5 * sc, 1.5 * sc, cls.C_AMBER)

    @classmethod
    def _draw_layer_unisolate(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_layer_properties(p, s)
        p.setPen(cls._pen(cls.C_WHITE, 1.6 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawEllipse(QPointF(17.5 * sc, 17.5 * sc), 4.0 * sc, 4.0 * sc)
        p.setPen(cls._pen(cls.C_RED, 1.6 * sc))
        p.drawLine(QPointF(14.8 * sc, 20.2 * sc), QPointF(20.2 * sc, 14.8 * sc))

    @classmethod
    def _draw_layer_delete(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_layer_properties(p, s)
        p.setPen(cls._pen(cls.C_RED, 2.0 * sc))
        p.drawLine(QPointF(14.5 * sc, 14.5 * sc), QPointF(21.0 * sc, 21.0 * sc))
        p.drawLine(QPointF(21.0 * sc, 14.5 * sc), QPointF(14.5 * sc, 21.0 * sc))

    @classmethod
    def _draw_block(cls, p: QPainter, s: float):
        """3D isometric AutoCAD Block cube."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_AMBER, 1.15 * sc))
        top = QPolygonF([
            QPointF(12.0 * sc, 3.5 * sc),
            QPointF(19.8 * sc, 7.6 * sc),
            QPointF(12.0 * sc, 11.7 * sc),
            QPointF(4.2 * sc, 7.6 * sc),
        ])
        p.setBrush(QBrush(_qc(251, 191, 36)))
        p.drawPolygon(top)
        left = QPolygonF([
            QPointF(4.2 * sc, 7.6 * sc),
            QPointF(12.0 * sc, 11.7 * sc),
            QPointF(12.0 * sc, 20.2 * sc),
            QPointF(4.2 * sc, 16.1 * sc),
        ])
        p.setBrush(QBrush(_qc(202, 130, 18)))
        p.drawPolygon(left)
        right = QPolygonF([
            QPointF(12.0 * sc, 11.7 * sc),
            QPointF(19.8 * sc, 7.6 * sc),
            QPointF(19.8 * sc, 16.1 * sc),
            QPointF(12.0 * sc, 20.2 * sc),
        ])
        p.setBrush(QBrush(_qc(232, 158, 28)))
        p.drawPolygon(right)

    @classmethod
    def _draw_create_block(cls, p: QPainter, s: float):
        cls._draw_block(p, s)
        cls._badge(p, s, "plus", cls.C_GREEN)

    @classmethod
    def _draw_insert(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_block(p, s)
        p.setPen(cls._pen(cls.C_CYAN, 1.8 * sc))
        p.drawLine(QPointF(3.5 * sc, 3.5 * sc), QPointF(10.0 * sc, 9.2 * sc))
        cls._draw_arrow(p, QPointF(6.0 * sc, 5.7 * sc), QPointF(11.4 * sc, 10.5 * sc), 4.2 * sc, cls.C_CYAN)

    @classmethod
    def _draw_insert_block(cls, p: QPainter, s: float):
        cls._draw_insert(p, s)
        cls._badge(p, s, "down", cls.C_CYAN)

    @classmethod
    def _draw_block_edit(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_block(p, s)
        p.setPen(cls._pen(cls.C_CYAN, 1.8 * sc))
        p.drawLine(QPointF(13.0 * sc, 19.5 * sc), QPointF(21.0 * sc, 11.5 * sc))

    @classmethod
    def _draw_attributes(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        tag = QPainterPath()
        tag.moveTo(3.5 * sc, 7.2 * sc)
        tag.lineTo(7.6 * sc, 3.6 * sc)
        tag.lineTo(20.5 * sc, 3.6 * sc)
        tag.lineTo(20.5 * sc, 20.4 * sc)
        tag.lineTo(7.6 * sc, 20.4 * sc)
        tag.lineTo(3.5 * sc, 16.8 * sc)
        tag.closeSubpath()
        p.drawPath(tag)
        cls._grip_dot(p, 7.0 * sc, 12.0 * sc, 1.4 * sc, cls.C_AMBER)
        p.setFont(cls._font("Segoe UI", s * 0.21, bold=True))
        p.setPen(cls.C_WHITE)
        p.drawText(QRectF(9.0 * sc, 6.0 * sc, 11.0 * sc, 12.0 * sc), cls.ALIGN_CENTER, "ATT")

    @classmethod
    def _draw_groups(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.45 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(QRectF(4.5 * sc, 4.5 * sc, 9.5 * sc, 9.5 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.45 * sc))
        p.drawEllipse(QRectF(10.0 * sc, 10.0 * sc, 9.5 * sc, 9.5 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 1.15 * sc, cls.DASH_LINE))
        p.drawRect(QRectF(2.5 * sc, 2.5 * sc, 19.0 * sc, 19.0 * sc))

    @classmethod
    def _draw_properties(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRoundedRect(QRectF(4.0 * sc, 4.0 * sc, 16.0 * sc, 16.0 * sc), 1.5 * sc, 1.5 * sc)
        for y, kx in ((7.8, 14.5), (12.0, 9.5), (16.2, 16.2)):
            p.setPen(cls._pen(cls.C_CYAN, 1.3 * sc))
            p.drawLine(QPointF(6.5 * sc, y * sc), QPointF(17.5 * sc, y * sc))
            cls._grip_dot(p, kx * sc, y * sc, 1.55 * sc, cls.C_AMBER)

    @classmethod
    def _draw_color_swatch(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.2 * sc))
        p.setBrush(QBrush(cls.C_CYAN))
        p.drawRect(QRectF(4.5 * sc, 4.5 * sc, 15.0 * sc, 15.0 * sc))

    @classmethod
    def _draw_linetype(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.5 * sc))
        p.drawLine(QPointF(3.5 * sc, 6.5 * sc), QPointF(20.5 * sc, 6.5 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc, cls.DASH_LINE))
        p.drawLine(QPointF(3.5 * sc, 12.0 * sc), QPointF(20.5 * sc, 12.0 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.5 * sc, cls.DOT_LINE))
        p.drawLine(QPointF(3.5 * sc, 17.5 * sc), QPointF(20.5 * sc, 17.5 * sc))

    # ------------------ Navigation Bar & View Icons (100% Distinct!) ------------------

    @classmethod
    def _draw_nav_wheel(cls, p: QPainter, s: float):
        """AutoCAD Full Navigation Wheel: crisp silver/cyan compass ring + hub."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.55 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 25)))
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 8.6 * sc, 8.6 * sc)
        p.setPen(cls._pen(cls.C_CYAN, 1.45 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 3.6 * sc, 3.6 * sc)
        # 4 sector spokes
        p.drawLine(QPointF(12.0 * sc, 3.6 * sc), QPointF(12.0 * sc, 8.2 * sc))
        p.drawLine(QPointF(12.0 * sc, 15.8 * sc), QPointF(12.0 * sc, 20.4 * sc))
        p.drawLine(QPointF(3.6 * sc, 12.0 * sc), QPointF(8.2 * sc, 12.0 * sc))
        p.drawLine(QPointF(15.8 * sc, 12.0 * sc), QPointF(20.4 * sc, 12.0 * sc))
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 1.4 * sc, cls.C_AMBER)

    @classmethod
    def _draw_pan(cls, p: QPainter, s: float):
        """Authentic AutoCAD open-hand Pan icon."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.4 * sc))
        p.setBrush(QBrush(_qc(230, 236, 242, 42)))
        p.drawRoundedRect(QRectF(7.5 * sc, 11.5 * sc, 9.2 * sc, 8.6 * sc), 3.0 * sc, 3.0 * sc)
        for fx, fy, fh in ((7.9, 5.2, 6.8), (10.3, 3.6, 8.3), (12.8, 4.4, 7.6), (15.2, 6.6, 5.6)):
            p.drawRoundedRect(QRectF(fx * sc, fy * sc, 2.2 * sc, fh * sc), 1.0 * sc, 1.0 * sc)
        p.drawLine(QPointF(7.5 * sc, 15.6 * sc), QPointF(4.6 * sc, 12.0 * sc))

    @classmethod
    def _draw_zoom_extents(cls, p: QPainter, s: float):
        """Zoom Extents: four cyan corner brackets framing the drawing (no lens)."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.75 * sc))
        p.setBrush(cls.NO_BRUSH)
        for (ax, ay), (bx, by), (cx_, cy_) in (
            ((3.0, 8.0), (3.0, 3.0), (8.0, 3.0)),
            ((16.0, 3.0), (21.0, 3.0), (21.0, 8.0)),
            ((3.0, 16.0), (3.0, 21.0), (8.0, 21.0)),
            ((16.0, 21.0), (21.0, 21.0), (21.0, 16.0)),
        ):
            p.drawPolyline(QPolygonF([QPointF(ax * sc, ay * sc), QPointF(bx * sc, by * sc), QPointF(cx_ * sc, cy_ * sc)]))
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.setBrush(QBrush(cls._tint(cls.C_CYAN, 38)))
        p.drawRect(QRectF(7.8 * sc, 7.8 * sc, 8.4 * sc, 8.4 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.35 * sc))
        for (x0, y0, x1, y1) in ((5.0, 5.0, 7.4, 7.4), (19.0, 5.0, 16.6, 7.4), (5.0, 19.0, 7.4, 16.6), (19.0, 19.0, 16.6, 16.6)):
            p.drawLine(QPointF(x0 * sc, y0 * sc), QPointF(x1 * sc, y1 * sc))

    @classmethod
    def _draw_zoom_window(cls, p: QPainter, s: float):
        """Zoom Window: amber dashed selection marquee with grips + small lens badge."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_AMBER, 1.55 * sc, cls.DASH_LINE))
        p.setBrush(QBrush(cls._tint(cls.C_AMBER, 36)))
        p.drawRect(QRectF(3.0 * sc, 3.5 * sc, 14.0 * sc, 12.0 * sc))
        cls._grip_square(p, 3.0 * sc, 3.5 * sc, 1.3 * sc, cls.C_AMBER, cls.C_FILL)
        cls._grip_square(p, 17.0 * sc, 3.5 * sc, 1.3 * sc, cls.C_AMBER, cls.C_FILL)
        cls._grip_square(p, 3.0 * sc, 15.5 * sc, 1.3 * sc, cls.C_AMBER, cls.C_FILL)
        cls._grip_square(p, 17.0 * sc, 15.5 * sc, 1.3 * sc, cls.C_AMBER, cls.C_FILL)
        p.setPen(cls._pen(cls.C_CYAN, 1.6 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawEllipse(QPointF(15.6 * sc, 15.6 * sc), 3.9 * sc, 3.9 * sc)
        p.drawLine(QPointF(18.5 * sc, 18.5 * sc), QPointF(21.5 * sc, 21.5 * sc))

    @classmethod
    def _draw_zoom_in(cls, p: QPainter, s: float):
        """Zoom In: lens with a bold green plus."""
        sc = s / 24.0
        cls._lens(p, s, 10.5, 10.5, 6.8)
        p.setPen(cls._pen(cls.C_GREEN, 2.0 * sc))
        p.drawLine(QPointF(10.5 * sc, 6.8 * sc), QPointF(10.5 * sc, 14.2 * sc))
        p.drawLine(QPointF(6.8 * sc, 10.5 * sc), QPointF(14.2 * sc, 10.5 * sc))

    @classmethod
    def _draw_zoom_out(cls, p: QPainter, s: float):
        """Zoom Out: lens with a bold amber minus."""
        sc = s / 24.0
        cls._lens(p, s, 10.5, 10.5, 6.8)
        p.setPen(cls._pen(cls.C_AMBER, 2.0 * sc))
        p.drawLine(QPointF(6.8 * sc, 10.5 * sc), QPointF(14.2 * sc, 10.5 * sc))

    @classmethod
    def _draw_zoom_all(cls, p: QPainter, s: float):
        """Zoom All: drawing limits grid with objects and four outward corner chevrons."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.1 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(5.0 * sc, 5.0 * sc, 14.0 * sc, 14.0 * sc))
        p.setPen(cls._pen(cls.C_MUTED, 0.9 * sc, cls.DOT_LINE))
        for v in (9.7, 14.3):
            p.drawLine(QPointF(v * sc, 5.0 * sc), QPointF(v * sc, 19.0 * sc))
            p.drawLine(QPointF(5.0 * sc, v * sc), QPointF(19.0 * sc, v * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.setBrush(QBrush(cls._tint(cls.C_CYAN, 50)))
        p.drawEllipse(QPointF(9.8 * sc, 10.2 * sc), 2.4 * sc, 2.4 * sc)
        p.drawLine(QPointF(12.5 * sc, 17.2 * sc), QPointF(17.0 * sc, 13.0 * sc))
        for (tx, ty, dx, dy) in ((2.0, 2.0, 1, 1), (22.0, 2.0, -1, 1), (2.0, 22.0, 1, -1), (22.0, 22.0, -1, -1)):
            p.setPen(cls._pen(cls.C_AMBER, 1.6 * sc))
            p.setBrush(cls.NO_BRUSH)
            p.drawPolyline(QPolygonF([QPointF((tx + dx * 3.6) * sc, ty * sc), QPointF(tx * sc, ty * sc),
                                      QPointF(tx * sc, (ty + dy * 3.6) * sc)]))

    @classmethod
    def _draw_zoom_previous(cls, p: QPainter, s: float):
        """Zoom Previous: lens with a curved amber back arrow."""
        sc = s / 24.0
        cls._lens(p, s, 13.8, 9.6, 6.0)
        p.setPen(cls._pen(cls.C_AMBER, 1.9 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(2.6 * sc, 12.4 * sc, 11.0 * sc, 9.0 * sc), 200 * 16, -170 * 16)
        cls._draw_arrow(p, QPointF(5.0 * sc, 15.6 * sc), QPointF(2.8 * sc, 18.2 * sc), 4.4 * sc, cls.C_AMBER)

    @classmethod
    def _draw_zoom_realtime(cls, p: QPainter, s: float):
        """Zoom Realtime: lens plus a vertical amber up/down drag arrow."""
        sc = s / 24.0
        cls._lens(p, s, 9.0, 11.4, 5.9)
        p.setPen(cls._pen(cls.C_AMBER, 1.8 * sc))
        p.drawLine(QPointF(19.6 * sc, 5.2 * sc), QPointF(19.6 * sc, 15.2 * sc))
        cls._draw_arrow(p, QPointF(19.6 * sc, 8.2 * sc), QPointF(19.6 * sc, 3.2 * sc), 4.4 * sc, cls.C_AMBER)
        cls._draw_arrow(p, QPointF(19.6 * sc, 12.2 * sc), QPointF(19.6 * sc, 17.2 * sc), 4.4 * sc, cls.C_AMBER)

    @classmethod
    def _draw_zoom_object(cls, p: QPainter, s: float):
        """Zoom Object: lens enclosing a selected object with a hot grip."""
        sc = s / 24.0
        cls._lens(p, s, 10.2, 10.2, 7.0)
        p.setPen(cls._pen(cls.C_WHITE, 1.4 * sc))
        p.setBrush(QBrush(cls._tint(cls.C_AMBER, 60)))
        p.drawEllipse(QPointF(10.2 * sc, 10.2 * sc), 2.9 * sc, 2.9 * sc)
        cls._grip_square(p, 13.1 * sc, 10.2 * sc, 1.25 * sc, cls.C_AMBER, cls.C_FILL)

    @classmethod
    def _draw_show_motion(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.3 * sc))
        p.setBrush(QBrush(cls.C_FILL_ALT))
        p.drawRect(QRectF(3.5 * sc, 6.0 * sc, 11.0 * sc, 9.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(9.5 * sc, 9.0 * sc, 11.0 * sc, 9.0 * sc))

    @classmethod
    def _draw_nav_orbit(cls, p: QPainter, s: float):
        """Distinct 3D AutoCAD Orbit icon: green equatorial + cyan meridian + amber core."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_GREEN, 1.65 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QRectF(2.8 * sc, 7.0 * sc, 18.4 * sc, 10.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.drawEllipse(QRectF(7.5 * sc, 2.8 * sc, 9.0 * sc, 18.4 * sc))
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 2.4 * sc, cls.C_AMBER)

    @classmethod
    def _draw_view_previous(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.8 * sc))
        p.drawLine(QPointF(19.0 * sc, 12.0 * sc), QPointF(8.5 * sc, 12.0 * sc))
        cls._draw_arrow(p, QPointF(14.0 * sc, 12.0 * sc), QPointF(6.2 * sc, 12.0 * sc), 5.2 * sc, cls.C_CYAN)
        p.setPen(cls._pen(cls.C_AMBER, 1.8 * sc))
        p.drawLine(QPointF(4.2 * sc, 6.5 * sc), QPointF(4.2 * sc, 17.5 * sc))

    @classmethod
    def _draw_view_next(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.8 * sc))
        p.drawLine(QPointF(5.0 * sc, 12.0 * sc), QPointF(15.5 * sc, 12.0 * sc))
        cls._draw_arrow(p, QPointF(10.0 * sc, 12.0 * sc), QPointF(17.8 * sc, 12.0 * sc), 5.2 * sc, cls.C_CYAN)
        p.setPen(cls._pen(cls.C_AMBER, 1.8 * sc))
        p.drawLine(QPointF(19.8 * sc, 6.5 * sc), QPointF(19.8 * sc, 17.5 * sc))

    @classmethod
    def _draw_viewcube(cls, p: QPainter, s: float):
        """3D Isometric ViewCube with compass ring and North indicator."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.15 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QRectF(2.4 * sc, 2.4 * sc, 19.2 * sc, 19.2 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 0.9 * sc))
        top = QPolygonF([
            QPointF(12.0 * sc, 5.2 * sc),
            QPointF(18.2 * sc, 8.6 * sc),
            QPointF(12.0 * sc, 12.0 * sc),
            QPointF(5.8 * sc, 8.6 * sc),
        ])
        p.setBrush(QBrush(cls.C_BLUE))
        p.drawPolygon(top)
        left = QPolygonF([
            QPointF(5.8 * sc, 8.6 * sc),
            QPointF(12.0 * sc, 12.0 * sc),
            QPointF(12.0 * sc, 18.8 * sc),
            QPointF(5.8 * sc, 15.4 * sc),
        ])
        p.setBrush(QBrush(_qc(48, 56, 68)))
        p.drawPolygon(left)
        right = QPolygonF([
            QPointF(12.0 * sc, 12.0 * sc),
            QPointF(18.2 * sc, 8.6 * sc),
            QPointF(18.2 * sc, 15.4 * sc),
            QPointF(12.0 * sc, 18.8 * sc),
        ])
        p.setBrush(QBrush(_qc(68, 78, 94)))
        p.drawPolygon(right)
        # Red North marker
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_RED))
        p.drawPolygon(QPolygonF([
            QPointF(12.0 * sc, 1.2 * sc),
            QPointF(10.3 * sc, 4.0 * sc),
            QPointF(13.7 * sc, 4.0 * sc),
        ]))

    @classmethod
    def _draw_ucs(cls, p: QPainter, s: float):
        """AutoCAD Colored WCS/UCS X-Y Axis Icon (Red X, Green Y, Origin box)."""
        sc = s / 24.0
        ox, oy = 6.0 * sc, 18.0 * sc
        p.setPen(cls._pen(cls.C_RED, 1.7 * sc))
        p.drawLine(QPointF(ox, oy), QPointF(18.5 * sc, oy))
        cls._draw_arrow(p, QPointF(14.5 * sc, oy), QPointF(20.0 * sc, oy), 3.8 * sc, cls.C_RED)
        p.setPen(cls._pen(cls.C_GREEN, 1.7 * sc))
        p.drawLine(QPointF(ox, oy), QPointF(ox, 5.5 * sc))
        cls._draw_arrow(p, QPointF(ox, 9.5 * sc), QPointF(ox, 4.0 * sc), 3.8 * sc, cls.C_GREEN)
        p.setPen(cls._pen(cls.C_WHITE, 1.1 * sc, join=cls.MITER_JOIN))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(ox - 1.7 * sc, oy - 1.7 * sc, 3.4 * sc, 3.4 * sc))
        p.setFont(cls._font("Segoe UI", s * 0.2, bold=True))
        p.setPen(cls.C_RED)
        p.drawText(QRectF(16.0 * sc, 12.2 * sc, 7.0 * sc, 6.0 * sc), cls.ALIGN_CENTER, "X")
        p.setPen(cls.C_GREEN)
        p.drawText(QRectF(7.2 * sc, 1.5 * sc, 7.0 * sc, 6.0 * sc), cls.ALIGN_CENTER, "Y")

    @classmethod
    def _draw_north(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.25 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 8.5 * sc, 8.5 * sc)
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_RED))
        p.drawPolygon(QPolygonF([QPointF(12.0 * sc, 4.2 * sc), QPointF(9.6 * sc, 12.0 * sc), QPointF(14.4 * sc, 12.0 * sc)]))
        p.setBrush(QBrush(cls.C_WHITE))
        p.drawPolygon(QPolygonF([QPointF(12.0 * sc, 19.8 * sc), QPointF(9.6 * sc, 12.0 * sc), QPointF(14.4 * sc, 12.0 * sc)]))

    @classmethod
    def _draw_theme(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.45 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawEllipse(QRectF(4.2 * sc, 4.2 * sc, 15.6 * sc, 15.6 * sc))
        p.setBrush(QBrush(cls.C_WHITE))
        p.drawPie(QRectF(4.2 * sc, 4.2 * sc, 15.6 * sc, 15.6 * sc), -90 * 16, 180 * 16)

    @classmethod
    def _draw_clean_screen(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.75 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawPolyline(QPolygonF([QPointF(4.2 * sc, 9.0 * sc), QPointF(4.2 * sc, 4.2 * sc), QPointF(9.0 * sc, 4.2 * sc)]))
        p.drawPolyline(QPolygonF([QPointF(15.0 * sc, 4.2 * sc), QPointF(19.8 * sc, 4.2 * sc), QPointF(19.8 * sc, 9.0 * sc)]))
        p.drawPolyline(QPolygonF([QPointF(4.2 * sc, 15.0 * sc), QPointF(4.2 * sc, 19.8 * sc), QPointF(9.0 * sc, 19.8 * sc)]))
        p.drawPolyline(QPolygonF([QPointF(15.0 * sc, 19.8 * sc), QPointF(19.8 * sc, 19.8 * sc), QPointF(19.8 * sc, 15.0 * sc)]))

    @classmethod
    def _draw_regen(cls, p: QPainter, s: float):
        """Regenerate: circular arrow around a drawing grid."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_GREEN, 1.75 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(3.8 * sc, 3.8 * sc, 16.4 * sc, 16.4 * sc), 45 * 16, 265 * 16)
        cls._draw_arrow(p, QPointF(15.8 * sc, 4.2 * sc), QPointF(20.0 * sc, 8.0 * sc), 4.4 * sc, cls.C_GREEN)
        p.setPen(cls._pen(cls.C_CYAN, 1.2 * sc))
        p.drawRect(QRectF(8.2 * sc, 8.2 * sc, 7.6 * sc, 7.6 * sc))
        p.drawLine(QPointF(12.0 * sc, 8.2 * sc), QPointF(12.0 * sc, 15.8 * sc))
        p.drawLine(QPointF(8.2 * sc, 12.0 * sc), QPointF(15.8 * sc, 12.0 * sc))

    @classmethod
    def _draw_refresh(cls, p: QPainter, s: float):
        """Refresh: two opposed circular arrows."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_GREEN, 1.75 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(4.5 * sc, 4.5 * sc, 15.0 * sc, 15.0 * sc), 20 * 16, 130 * 16)
        p.drawArc(QRectF(4.5 * sc, 4.5 * sc, 15.0 * sc, 15.0 * sc), 200 * 16, 130 * 16)
        cls._draw_arrow(p, QPointF(16.0 * sc, 5.6 * sc), QPointF(19.4 * sc, 9.4 * sc), 4.2 * sc, cls.C_GREEN)
        cls._draw_arrow(p, QPointF(8.0 * sc, 18.4 * sc), QPointF(4.6 * sc, 14.6 * sc), 4.2 * sc, cls.C_GREEN)

    # ------------------ App Chrome, QAT, Files & Clipboard ------------------

    @classmethod
    def _draw_app_a(cls, p: QPainter, s: float):
        """Application-menu button: the plugin's own emblem."""
        cls._emblem(p, s)

    @classmethod
    def _draw_home(cls, p: QPainter, s: float):
        """AutoCAD 2025 Start / Home Tab House Icon."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.5 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawPolyline(QPolygonF([QPointF(4.0 * sc, 12.0 * sc), QPointF(12.0 * sc, 4.2 * sc), QPointF(20.0 * sc, 12.0 * sc)]))
        p.drawPolyline(QPolygonF([
            QPointF(6.2 * sc, 11.0 * sc),
            QPointF(6.2 * sc, 19.8 * sc),
            QPointF(17.8 * sc, 19.8 * sc),
            QPointF(17.8 * sc, 11.0 * sc),
        ]))
        p.setBrush(QBrush(cls.C_CYAN))
        p.setPen(cls._pen(cls.C_CYAN, 1.0 * sc))
        p.drawRect(QRectF(10.0 * sc, 14.0 * sc, 4.0 * sc, 5.8 * sc))

    @classmethod
    def _draw_new_drawing(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_sheet_base(p, s)
        p.setPen(cls._pen(cls.C_CYAN, 1.9 * sc))
        p.drawLine(QPointF(12.0 * sc, 10.8 * sc), QPointF(12.0 * sc, 17.6 * sc))
        p.drawLine(QPointF(8.6 * sc, 14.2 * sc), QPointF(15.4 * sc, 14.2 * sc))

    @classmethod
    def _draw_new(cls, p: QPainter, s: float):
        cls._draw_sheet_base(p, s)
        cls._badge(p, s, "plus", cls.C_GREEN, cx=17.5, cy=17.5, r=5.0)

    @classmethod
    def _draw_open(cls, p: QPainter, s: float):
        """AutoCAD Open Folder QAT icon."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_AMBER, 1.45 * sc))
        p.setBrush(QBrush(_qc(245, 165, 36, 48)))
        back = QPolygonF([
            QPointF(3.0 * sc, 6.0 * sc),
            QPointF(9.5 * sc, 6.0 * sc),
            QPointF(11.5 * sc, 8.2 * sc),
            QPointF(19.5 * sc, 8.2 * sc),
            QPointF(19.5 * sc, 18.8 * sc),
            QPointF(3.0 * sc, 18.8 * sc),
        ])
        p.drawPolygon(back)
        p.setBrush(QBrush(_qc(245, 165, 36, 130)))
        flap = QPolygonF([
            QPointF(3.0 * sc, 18.8 * sc),
            QPointF(5.5 * sc, 11.2 * sc),
            QPointF(21.2 * sc, 11.2 * sc),
            QPointF(19.0 * sc, 18.8 * sc),
        ])
        p.drawPolygon(flap)

    @classmethod
    def _draw_save(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setBrush(QBrush(cls.C_BLUE))
        p.setPen(cls._pen(cls.C_WHITE, 1.3 * sc))
        body = QPolygonF([
            QPointF(4.2 * sc, 4.2 * sc),
            QPointF(17.2 * sc, 4.2 * sc),
            QPointF(19.8 * sc, 6.8 * sc),
            QPointF(19.8 * sc, 19.8 * sc),
            QPointF(4.2 * sc, 19.8 * sc),
        ])
        p.drawPolygon(body)
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_WHITE))
        p.drawRect(QRectF(7.6 * sc, 4.6 * sc, 8.2 * sc, 5.2 * sc))
        p.drawRect(QRectF(6.8 * sc, 12.6 * sc, 10.4 * sc, 6.2 * sc))

    @classmethod
    def _draw_save_as(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_save(p, s)
        p.setPen(cls._pen(cls.C_AMBER, 2.0 * sc))
        p.drawLine(QPointF(13.5 * sc, 18.8 * sc), QPointF(20.5 * sc, 11.8 * sc))

    @classmethod
    def _draw_plot(cls, p: QPainter, s: float):
        """Plot / layout print: printer with a cyan plot-window badge."""
        cls._draw_print(p, s)
        cls._badge(p, s, "frame", cls.C_CYAN)

    @classmethod
    def _draw_print(cls, p: QPainter, s: float):
        """Printer."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL_ALT))
        p.drawRoundedRect(QRectF(4.2 * sc, 9.2 * sc, 15.6 * sc, 8.2 * sc), 1.4 * sc, 1.4 * sc)
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(7.2 * sc, 4.4 * sc, 9.6 * sc, 5.0 * sc))
        p.drawRect(QRectF(6.8 * sc, 14.5 * sc, 10.4 * sc, 5.2 * sc))
        cls._grip_dot(p, 17.2 * sc, 11.8 * sc, 1.0 * sc, cls.C_GREEN)

    @classmethod
    def _draw_undo(cls, p: QPainter, s: float):
        """Crisp AutoCAD QAT curved Undo arrow."""
        sc = s / 24.0
        p.setBrush(cls.NO_BRUSH)
        p.setPen(cls._pen(cls.C_CYAN, 2.0 * sc))
        path = QPainterPath()
        path.moveTo(6.2 * sc, 10.5 * sc)
        path.cubicTo(9.0 * sc, 5.5 * sc, 18.8 * sc, 6.0 * sc, 18.8 * sc, 13.5 * sc)
        path.cubicTo(18.8 * sc, 17.5 * sc, 15.5 * sc, 19.2 * sc, 11.5 * sc, 19.2 * sc)
        p.drawPath(path)
        cls._draw_arrow(p, QPointF(10.0 * sc, 7.5 * sc), QPointF(4.2 * sc, 11.5 * sc), 5.6 * sc, cls.C_CYAN)

    @classmethod
    def _draw_redo(cls, p: QPainter, s: float):
        """Crisp AutoCAD QAT curved Redo arrow."""
        sc = s / 24.0
        p.setBrush(cls.NO_BRUSH)
        p.setPen(cls._pen(cls.C_CYAN, 2.0 * sc))
        path = QPainterPath()
        path.moveTo(17.8 * sc, 10.5 * sc)
        path.cubicTo(15.0 * sc, 5.5 * sc, 5.2 * sc, 6.0 * sc, 5.2 * sc, 13.5 * sc)
        path.cubicTo(5.2 * sc, 17.5 * sc, 8.5 * sc, 19.2 * sc, 12.5 * sc, 19.2 * sc)
        p.drawPath(path)
        cls._draw_arrow(p, QPointF(14.0 * sc, 7.5 * sc), QPointF(19.8 * sc, 11.5 * sc), 5.6 * sc, cls.C_CYAN)

    @classmethod
    def _draw_new_window(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setBrush(QBrush(cls.C_FILL))
        p.setPen(cls._pen(cls.C_CYAN, 1.4 * sc))
        p.drawRoundedRect(QRectF(3.5 * sc, 4.2 * sc, 17.0 * sc, 15.6 * sc), 2.0 * sc, 2.0 * sc)
        p.setBrush(QBrush(cls.C_BLUE))
        p.drawRoundedRect(QRectF(3.5 * sc, 4.2 * sc, 17.0 * sc, 4.2 * sc), 1.6 * sc, 1.6 * sc)
        p.setPen(cls._pen(_qc(56, 189, 248, 130), 1.0 * sc))
        p.drawLine(QPointF(9.0 * sc, 8.4 * sc), QPointF(9.0 * sc, 19.6 * sc))
        p.drawLine(QPointF(3.8 * sc, 14.0 * sc), QPointF(20.2 * sc, 14.0 * sc))

    @classmethod
    def _draw_dwg(cls, p: QPainter, s: float):
        """Clean AutoCAD DWG File Icon (no overlapping '+')."""
        sc = s / 24.0
        cls._draw_sheet_base(p, s, cls.C_WHITE)
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_BLUE))
        p.drawRoundedRect(QRectF(4.8 * sc, 10.2 * sc, 14.4 * sc, 7.2 * sc), 1.2 * sc, 1.2 * sc)
        p.setFont(cls._font("Segoe UI", s * 0.19, bold=True))
        p.setPen(QColor(255, 255, 255))
        p.drawText(QRectF(4.8 * sc, 10.2 * sc, 14.4 * sc, 7.2 * sc), cls.ALIGN_CENTER, "DWG")

    @classmethod
    def _draw_dxf(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_sheet_base(p, s, cls.C_WHITE)
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(QColor(234, 88, 12)))
        p.drawRoundedRect(QRectF(4.8 * sc, 10.2 * sc, 14.4 * sc, 7.2 * sc), 1.2 * sc, 1.2 * sc)
        p.setFont(cls._font("Segoe UI", s * 0.19, bold=True))
        p.setPen(QColor(255, 255, 255))
        p.drawText(QRectF(4.8 * sc, 10.2 * sc, 14.4 * sc, 7.2 * sc), cls.ALIGN_CENTER, "DXF")

    @classmethod
    def _draw_pdf(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_sheet_base(p, s, cls.C_RED)
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_APP_RED))
        p.drawRoundedRect(QRectF(4.8 * sc, 10.2 * sc, 14.4 * sc, 7.2 * sc), 1.2 * sc, 1.2 * sc)
        p.setFont(cls._font("Segoe UI", s * 0.19, bold=True))
        p.setPen(QColor(255, 255, 255))
        p.drawText(QRectF(4.8 * sc, 10.2 * sc, 14.4 * sc, 7.2 * sc), cls.ALIGN_CENTER, "PDF")

    @classmethod
    def _draw_clipboard_paste(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawRoundedRect(QRectF(4.0 * sc, 5.0 * sc, 12.0 * sc, 15.0 * sc), 1.5 * sc, 1.5 * sc)
        p.setBrush(QBrush(cls.C_AMBER))
        p.drawRect(QRectF(7.0 * sc, 3.0 * sc, 6.0 * sc, 3.0 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.setPen(cls._pen(cls.C_CYAN, 1.4 * sc))
        p.drawRect(QRectF(10.0 * sc, 9.0 * sc, 10.0 * sc, 12.0 * sc))
        p.drawLine(QPointF(12.2 * sc, 13.0 * sc), QPointF(17.8 * sc, 13.0 * sc))
        p.drawLine(QPointF(12.2 * sc, 16.5 * sc), QPointF(16.8 * sc, 16.5 * sc))

    @classmethod
    def _draw_clipboard_copy(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(4.0 * sc, 4.0 * sc, 11.0 * sc, 13.5 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.45 * sc))
        p.drawRect(QRectF(9.0 * sc, 7.5 * sc, 11.0 * sc, 13.5 * sc))

    @classmethod
    def _draw_cut(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.5 * sc))
        p.drawLine(QPointF(6.5 * sc, 15.0 * sc), QPointF(19.0 * sc, 4.5 * sc))
        p.drawLine(QPointF(6.5 * sc, 9.0 * sc), QPointF(19.0 * sc, 19.5 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(6.0 * sc, 7.5 * sc), 2.5 * sc, 2.5 * sc)
        p.drawEllipse(QPointF(6.0 * sc, 16.5 * sc), 2.5 * sc, 2.5 * sc)

    @classmethod
    def _draw_clipboard_cut(cls, p: QPainter, s: float):
        cls._draw_clipboard_paste(p, s)
        cls._badge(p, s, "x", cls.C_RED)

    # ------------------ GIS / Interop / Layouts ------------------

    @classmethod
    def _draw_raster(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRoundedRect(QRectF(3.5 * sc, 4.2 * sc, 17.0 * sc, 15.6 * sc), 1.8 * sc, 1.8 * sc)
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_AMBER))
        p.drawEllipse(QRectF(14.5 * sc, 6.2 * sc, 3.8 * sc, 3.8 * sc))
        p.setBrush(QBrush(cls.C_GREEN))
        p.drawPolygon(QPolygonF([QPointF(4.2 * sc, 19.2 * sc), QPointF(10.0 * sc, 10.8 * sc), QPointF(16.0 * sc, 19.2 * sc)]))
        p.setBrush(QBrush(_qc(34, 150, 100)))
        p.drawPolygon(QPolygonF([QPointF(11.6 * sc, 19.2 * sc), QPointF(16.2 * sc, 13.0 * sc), QPointF(19.8 * sc, 19.2 * sc)]))

    @classmethod
    def _draw_gpkg(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_GREEN, 1.35 * sc))
        p.setBrush(QBrush(_qc(20, 48, 38)))
        p.drawRoundedRect(QRectF(4.8 * sc, 4.8 * sc, 14.4 * sc, 14.4 * sc), 2.5 * sc, 2.5 * sc)
        p.drawEllipse(QRectF(4.8 * sc, 3.6 * sc, 14.4 * sc, 5.2 * sc))
        p.drawEllipse(QRectF(4.8 * sc, 9.2 * sc, 14.4 * sc, 5.2 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.2 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 180)))
        p.drawPolygon(QPolygonF([
            QPointF(12.0 * sc, 8.6 * sc),
            QPointF(15.6 * sc, 12.2 * sc),
            QPointF(12.0 * sc, 15.8 * sc),
            QPointF(8.4 * sc, 12.2 * sc),
        ]))

    @classmethod
    def _draw_postgis(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_BLUE, 1.35 * sc))
        p.setBrush(QBrush(_qc(24, 42, 62)))
        p.drawRoundedRect(QRectF(4.8 * sc, 4.8 * sc, 14.4 * sc, 14.4 * sc), 2.5 * sc, 2.5 * sc)
        p.setBrush(QBrush(cls.C_BLUE))
        p.drawEllipse(QRectF(4.8 * sc, 3.6 * sc, 14.4 * sc, 5.2 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QRectF(4.8 * sc, 9.2 * sc, 14.4 * sc, 5.2 * sc))
        cls._badge(p, s, "pin", cls.C_GREEN)

    @classmethod
    def _draw_database(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_BLUE, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL_ALT))
        p.drawRect(QRectF(5.0 * sc, 6.0 * sc, 14.0 * sc, 12.0 * sc))
        p.drawEllipse(QRectF(5.0 * sc, 3.6 * sc, 14.0 * sc, 5.0 * sc))
        p.drawEllipse(QRectF(5.0 * sc, 9.6 * sc, 14.0 * sc, 5.0 * sc))
        p.drawEllipse(QRectF(5.0 * sc, 15.4 * sc, 14.0 * sc, 5.0 * sc))

    @classmethod
    def _draw_vector(cls, p: QPainter, s: float):
        sc = s / 24.0
        pts = [QPointF(6.0 * sc, 7.2 * sc), QPointF(18.0 * sc, 4.8 * sc), QPointF(19.2 * sc, 18.0 * sc), QPointF(8.4 * sc, 20.0 * sc)]
        p.setPen(cls._pen(cls.C_GREEN, 1.55 * sc))
        p.setBrush(QBrush(_qc(52, 211, 153, 45)))
        p.drawPolygon(QPolygonF(pts))
        for pt in pts:
            cls._grip_square(p, pt.x(), pt.y(), 1.3 * sc, cls.C_CYAN, cls.C_BLUE)

    @classmethod
    def _draw_shapefile(cls, p: QPainter, s: float):
        sc = s / 24.0
        pts = [QPointF(4.8 * sc, 18.0 * sc), QPointF(12.0 * sc, 4.8 * sc), QPointF(19.2 * sc, 15.6 * sc), QPointF(9.6 * sc, 19.6 * sc)]
        p.setPen(cls._pen(cls.C_CYAN, 1.45 * sc))
        p.setBrush(QBrush(_qc(6, 150, 215, 65)))
        p.drawPolygon(QPolygonF(pts))
        for pt in pts:
            cls._grip_square(p, pt.x(), pt.y(), 1.2 * sc, cls.C_WHITE, cls.C_BLUE)
        p.setFont(cls._font("Segoe UI", s * 0.16, bold=True))
        p.setPen(cls.C_GREEN)
        p.drawText(QRectF(9.5 * sc, 10.5 * sc, 10.5 * sc, 6.5 * sc), cls.ALIGN_CENTER, "SHP")

    @classmethod
    def _draw_shp(cls, p: QPainter, s: float):
        cls._draw_shapefile(p, s)
        cls._badge(p, s, "down", cls.C_CYAN, cx=6.0, cy=18.0, r=4.6)

    @classmethod
    def _draw_gis_to_cad(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_GREEN, 1.35 * sc))
        p.setBrush(QBrush(_qc(52, 211, 153, 55)))
        p.drawPolygon(QPolygonF([QPointF(2.8 * sc, 12.0 * sc), QPointF(7.8 * sc, 6.0 * sc), QPointF(9.0 * sc, 18.0 * sc)]))
        p.setPen(cls._pen(cls.C_AMBER, 1.7 * sc))
        p.drawLine(QPointF(10.0 * sc, 12.0 * sc), QPointF(14.5 * sc, 12.0 * sc))
        cls._draw_arrow(p, QPointF(11.5 * sc, 12.0 * sc), QPointF(15.8 * sc, 12.0 * sc), 3.6 * sc, cls.C_AMBER)
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.drawLine(QPointF(16.4 * sc, 18.0 * sc), QPointF(21.0 * sc, 6.0 * sc))
        cls._grip_square(p, 21.0 * sc, 6.0 * sc, 1.3 * sc, cls.C_CYAN, cls.C_BLUE)

    @classmethod
    def _draw_sync_cad_gis(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setBrush(cls.NO_BRUSH)
        p.setPen(cls._pen(cls.C_CYAN, 1.75 * sc))
        p.drawArc(QRectF(4.8 * sc, 4.8 * sc, 14.4 * sc, 14.4 * sc), 25 * 16, 140 * 16)
        cls._draw_arrow(p, QPointF(16.0 * sc, 6.0 * sc), QPointF(19.2 * sc, 9.6 * sc), 4.0 * sc, cls.C_CYAN)
        p.setPen(cls._pen(cls.C_GREEN, 1.75 * sc))
        p.drawArc(QRectF(4.8 * sc, 4.8 * sc, 14.4 * sc, 14.4 * sc), 205 * 16, 140 * 16)
        cls._draw_arrow(p, QPointF(8.0 * sc, 18.0 * sc), QPointF(4.8 * sc, 14.4 * sc), 4.0 * sc, cls.C_GREEN)

    @classmethod
    def _draw_crs_check(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.35 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 7.2 * sc, 7.2 * sc)
        p.drawEllipse(QRectF(8.4 * sc, 4.8 * sc, 7.2 * sc, 14.4 * sc))
        p.drawLine(QPointF(4.8 * sc, 12.0 * sc), QPointF(19.2 * sc, 12.0 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.45 * sc))
        p.drawLine(QPointF(12.0 * sc, 2.8 * sc), QPointF(12.0 * sc, 21.2 * sc))
        p.drawLine(QPointF(2.8 * sc, 12.0 * sc), QPointF(21.2 * sc, 12.0 * sc))

    @classmethod
    def _draw_layout_manager(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(3.6 * sc, 4.4 * sc, 16.8 * sc, 15.2 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.15 * sc))
        p.setBrush(QBrush(cls.C_FILL_ALT))
        p.drawRect(QRectF(5.2 * sc, 6.2 * sc, 9.2 * sc, 7.6 * sc))
        p.drawRect(QRectF(15.4 * sc, 6.2 * sc, 3.6 * sc, 7.6 * sc))
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_AMBER))
        p.drawRect(QRectF(5.2 * sc, 15.4 * sc, 13.8 * sc, 2.4 * sc))

    @classmethod
    def _draw_layout_a3(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.4 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(3.5 * sc, 5.2 * sc, 17.0 * sc, 13.6 * sc))
        p.setFont(cls._font("Segoe UI", s * 0.25, bold=True))
        p.setPen(cls.C_WHITE)
        p.drawText(QRectF(3.5 * sc, 5.2 * sc, 17.0 * sc, 13.6 * sc), cls.ALIGN_CENTER, "A3")

    @classmethod
    def _draw_layout_a4(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.4 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(5.0 * sc, 3.8 * sc, 14.0 * sc, 16.4 * sc))
        p.setFont(cls._font("Segoe UI", s * 0.25, bold=True))
        p.setPen(cls.C_WHITE)
        p.drawText(QRectF(5.0 * sc, 3.8 * sc, 14.0 * sc, 16.4 * sc), cls.ALIGN_CENTER, "A4")

    # ------------------ Utilities, Inquiry, Audit & CLI ------------------

    @classmethod
    def _draw_measure(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.save()
        p.translate(12.0 * sc, 12.0 * sc)
        p.rotate(-45)
        p.setPen(cls._pen(cls.C_AMBER, 1.35 * sc))
        p.setBrush(QBrush(_qc(245, 165, 36, 55)))
        p.drawRect(QRectF(-9.2 * sc, -2.8 * sc, 18.4 * sc, 5.6 * sc))
        for x in (-6.5, -4.0, -1.5, 1.0, 3.5, 6.0):
            p.drawLine(QPointF(x * sc, -2.8 * sc), QPointF(x * sc, -0.4 * sc))
        p.restore()

    @classmethod
    def _draw_distance(cls, p: QPainter, s: float):
        """Distance: two end points joined by a dimension line with arrowheads."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_AMBER, 1.5 * sc))
        p.drawLine(QPointF(5.0 * sc, 12.0 * sc), QPointF(19.0 * sc, 12.0 * sc))
        cls._draw_arrow(p, QPointF(9.0 * sc, 12.0 * sc), QPointF(4.2 * sc, 12.0 * sc), 4.4 * sc, cls.C_AMBER)
        cls._draw_arrow(p, QPointF(15.0 * sc, 12.0 * sc), QPointF(19.8 * sc, 12.0 * sc), 4.4 * sc, cls.C_AMBER)
        p.setPen(cls._pen(cls.C_WHITE, 1.4 * sc))
        p.drawLine(QPointF(4.2 * sc, 6.0 * sc), QPointF(4.2 * sc, 18.0 * sc))
        p.drawLine(QPointF(19.8 * sc, 6.0 * sc), QPointF(19.8 * sc, 18.0 * sc))

    @classmethod
    def _draw_area(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 55)))
        p.drawPolygon(QPolygonF([
            QPointF(4.5 * sc, 18.0 * sc),
            QPointF(6.5 * sc, 6.5 * sc),
            QPointF(18.5 * sc, 5.0 * sc),
            QPointF(19.5 * sc, 17.5 * sc),
        ]))
        p.setPen(cls.C_AMBER)
        p.setFont(cls._font("Segoe UI", s * 0.22, bold=True))
        p.drawText(QRectF(5.5 * sc, 6.5 * sc, 13.0 * sc, 11.0 * sc), cls.ALIGN_CENTER, "m²")

    @classmethod
    def _draw_id_point(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.45 * sc))
        p.drawLine(QPointF(12.0 * sc, 4.0 * sc), QPointF(12.0 * sc, 20.0 * sc))
        p.drawLine(QPointF(4.0 * sc, 12.0 * sc), QPointF(20.0 * sc, 12.0 * sc))
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 2.2 * sc, cls.C_AMBER)

    @classmethod
    def _draw_list_cmd(cls, p: QPainter, s: float):
        """LIST: bulleted property list."""
        sc = s / 24.0
        for i, y in enumerate((6.5, 12.0, 17.5)):
            cls._grip_dot(p, 5.4 * sc, y * sc, 1.35 * sc, cls.C_CYAN)
            p.setPen(cls._pen(cls.C_WHITE, 1.4 * sc))
            p.drawLine(QPointF(9.4 * sc, y * sc), QPointF((19.5 - i * 2.2) * sc, y * sc))

    @classmethod
    def _draw_qselect(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(10.0 * sc, 10.0 * sc), 5.6 * sc, 5.6 * sc)
        p.drawLine(QPointF(14.2 * sc, 14.2 * sc), QPointF(20.0 * sc, 20.0 * sc))
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_AMBER))
        p.drawPolygon(QPolygonF([
            QPointF(6.8 * sc, 7.2 * sc),
            QPointF(13.2 * sc, 7.2 * sc),
            QPointF(10.8 * sc, 10.6 * sc),
            QPointF(10.8 * sc, 13.0 * sc),
            QPointF(9.2 * sc, 12.2 * sc),
            QPointF(9.2 * sc, 10.6 * sc),
        ]))

    @classmethod
    def _draw_select(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.45 * sc))
        p.setBrush(QBrush(cls.C_CYAN))
        p.drawPolygon(QPolygonF([
            QPointF(5.5 * sc, 3.5 * sc),
            QPointF(5.5 * sc, 18.5 * sc),
            QPointF(9.8 * sc, 14.5 * sc),
            QPointF(13.5 * sc, 20.2 * sc),
            QPointF(15.8 * sc, 19.0 * sc),
            QPointF(12.2 * sc, 13.4 * sc),
            QPointF(17.5 * sc, 13.4 * sc),
        ]))

    @classmethod
    def _draw_calc(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRoundedRect(QRectF(4.8 * sc, 3.4 * sc, 14.4 * sc, 17.2 * sc), 1.6 * sc, 1.6 * sc)
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(_qc(56, 189, 248, 120)))
        p.drawRect(QRectF(6.8 * sc, 5.2 * sc, 10.4 * sc, 3.8 * sc))
        p.setBrush(QBrush(cls.C_WHITE))
        for ry in (10.8, 14.0, 17.2):
            for cx in (6.8, 10.8, 14.8):
                p.drawRect(QRectF(cx * sc, ry * sc, 2.4 * sc, 2.0 * sc))

    @classmethod
    def _draw_units(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_AMBER, 1.4 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(3.5 * sc, 8.2 * sc, 17.0 * sc, 7.6 * sc))
        for x in (6.0, 8.5, 11.0, 13.5, 16.0, 18.0):
            p.drawLine(QPointF(x * sc, 8.2 * sc), QPointF(x * sc, 11.2 * sc))

    @classmethod
    def _draw_overkill(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.75 * sc))
        p.drawLine(QPointF(3.5 * sc, 10.5 * sc), QPointF(18.0 * sc, 10.5 * sc))
        p.setPen(cls._pen(cls.C_RED, 1.45 * sc, cls.DASH_LINE))
        p.drawLine(QPointF(6.0 * sc, 13.2 * sc), QPointF(20.5 * sc, 13.2 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.6 * sc))
        p.drawLine(QPointF(16.8 * sc, 4.8 * sc), QPointF(12.2 * sc, 15.6 * sc))
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_AMBER))
        p.drawPolygon(QPolygonF([
            QPointF(12.2 * sc, 15.6 * sc),
            QPointF(10.0 * sc, 19.5 * sc),
            QPointF(15.2 * sc, 18.4 * sc),
        ]))

    @classmethod
    def _draw_purge(cls, p: QPainter, s: float):
        """Purge: broom sweeping unused items."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.6 * sc))
        p.drawLine(QPointF(19.5 * sc, 3.5 * sc), QPointF(11.5 * sc, 11.5 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.4 * sc))
        p.setBrush(QBrush(cls._tint(cls.C_AMBER, 70)))
        p.drawPolygon(QPolygonF([QPointF(11.5 * sc, 11.5 * sc), QPointF(14.0 * sc, 13.5 * sc), QPointF(8.0 * sc, 20.5 * sc),
                                 QPointF(3.5 * sc, 20.5 * sc), QPointF(4.5 * sc, 16.0 * sc)]))
        p.setPen(cls._pen(cls.C_AMBER, 1.1 * sc))
        for (x0, y0, x1, y1) in ((6.8, 15.2, 5.6, 20.0), (9.2, 14.2, 8.0, 19.4)):
            p.drawLine(QPointF(x0 * sc, y0 * sc), QPointF(x1 * sc, y1 * sc))
        cls._grip_dot(p, 18.8 * sc, 18.2 * sc, 1.1 * sc, cls.C_GREEN)
        cls._grip_dot(p, 21.0 * sc, 14.6 * sc, 0.8 * sc, cls.C_GREEN)

    @classmethod
    def _draw_audit(cls, p: QPainter, s: float):
        sc = s / 24.0
        cls._draw_sheet_base(p, s, cls.C_CYAN)
        p.setPen(cls._pen(cls.C_GREEN, 1.9 * sc))
        p.drawLine(QPointF(8.2 * sc, 14.2 * sc), QPointF(11.0 * sc, 17.0 * sc))
        p.drawLine(QPointF(11.0 * sc, 17.0 * sc), QPointF(16.4 * sc, 10.6 * sc))

    @classmethod
    def _draw_xref(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawRoundedRect(QRectF(3.5 * sc, 9.0 * sc, 9.5 * sc, 6.0 * sc), 3.0 * sc, 3.0 * sc)
        p.setPen(cls._pen(cls.C_AMBER, 1.65 * sc))
        p.drawRoundedRect(QRectF(11.0 * sc, 9.0 * sc, 9.5 * sc, 6.0 * sc), 3.0 * sc, 3.0 * sc)

    @classmethod
    def _draw_cli(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.4 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRoundedRect(QRectF(3.2 * sc, 5.0 * sc, 17.6 * sc, 14.0 * sc), 2.0 * sc, 2.0 * sc)
        p.setFont(cls._font("Consolas", s * 0.28, bold=True))
        p.setPen(cls.C_CYAN)
        p.drawText(QRectF(5.0 * sc, 6.0 * sc, 14.0 * sc, 12.0 * sc), cls.ALIGN_VCENTER, ">_")

    @classmethod
    def _draw_wrench(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 2.0 * sc))
        p.drawLine(QPointF(5.5 * sc, 18.5 * sc), QPointF(14.5 * sc, 9.5 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.6 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(12.2 * sc, 3.6 * sc, 7.6 * sc, 7.6 * sc), 65 * 16, 250 * 16)

    @classmethod
    def _draw_history(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.55 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(4.2 * sc, 4.2 * sc, 15.6 * sc, 15.6 * sc), -20 * 16, 290 * 16)
        p.setPen(cls._pen(cls.C_WHITE, 1.5 * sc))
        p.drawLine(QPointF(12.0 * sc, 7.5 * sc), QPointF(12.0 * sc, 12.2 * sc))
        p.drawLine(QPointF(12.0 * sc, 12.2 * sc), QPointF(15.5 * sc, 14.0 * sc))

    @classmethod
    def _draw_settings(cls, p: QPainter, s: float):
        """Settings: three sliders."""
        sc = s / 24.0
        for y, kx in ((6.5, 8.5), (12.0, 15.5), (17.5, 10.5)):
            p.setPen(cls._pen(cls.C_MUTED, 1.4 * sc))
            p.drawLine(QPointF(4.0 * sc, y * sc), QPointF(20.0 * sc, y * sc))
            p.setPen(cls._pen(cls.C_CYAN, 1.4 * sc))
            p.setBrush(QBrush(cls.C_FILL))
            p.drawEllipse(QPointF(kx * sc, y * sc), 2.3 * sc, 2.3 * sc)

    @classmethod
    def _draw_search(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.65 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(10.2 * sc, 10.2 * sc), 5.6 * sc, 5.6 * sc)
        p.setPen(cls._pen(cls.C_CYAN, 1.9 * sc))
        p.drawLine(QPointF(14.5 * sc, 14.5 * sc), QPointF(20.0 * sc, 20.0 * sc))

    @classmethod
    def _draw_report(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.3 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(4.4 * sc, 3.0 * sc, 15.2 * sc, 18.0 * sc))
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_CYAN))
        p.drawRect(QRectF(6.8 * sc, 13.0 * sc, 2.4 * sc, 5.4 * sc))
        p.setBrush(QBrush(cls.C_GREEN))
        p.drawRect(QRectF(10.8 * sc, 9.2 * sc, 2.4 * sc, 9.2 * sc))
        p.setBrush(QBrush(cls.C_AMBER))
        p.drawRect(QRectF(14.8 * sc, 6.2 * sc, 2.4 * sc, 12.2 * sc))

    @classmethod
    def _draw_metrics(cls, p: QPainter, s: float):
        """Metrics: gauge dial with needle."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.6 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(3.8 * sc, 6.0 * sc, 16.4 * sc, 16.4 * sc), 0, 180 * 16)
        p.setPen(cls._pen(cls.C_GREEN, 1.6 * sc))
        p.drawArc(QRectF(3.8 * sc, 6.0 * sc, 16.4 * sc, 16.4 * sc), 100 * 16, 80 * 16)
        p.setPen(cls._pen(cls.C_AMBER, 1.8 * sc))
        p.drawLine(QPointF(12.0 * sc, 14.2 * sc), QPointF(16.2 * sc, 9.0 * sc))
        cls._grip_dot(p, 12.0 * sc, 14.2 * sc, 1.5 * sc, cls.C_WHITE)
        p.setPen(cls._pen(cls.C_MUTED, 1.3 * sc))
        p.drawLine(QPointF(4.0 * sc, 18.8 * sc), QPointF(20.0 * sc, 18.8 * sc))

    @classmethod
    def _draw_shortcuts(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.3 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRoundedRect(QRectF(3.5 * sc, 4.4 * sc, 17.0 * sc, 15.2 * sc), 2.0 * sc, 2.0 * sc)
        p.setPen(cls._pen(cls.C_CYAN, 1.0 * sc))
        p.setBrush(QBrush(cls.C_FILL_ALT))
        p.drawRoundedRect(QRectF(5.2 * sc, 5.8 * sc, 13.6 * sc, 12.0 * sc), 1.3 * sc, 1.3 * sc)
        p.setFont(cls._font("Segoe UI", s * 0.25, bold=True))
        p.setPen(cls.C_WHITE)
        p.drawText(QRectF(5.2 * sc, 5.8 * sc, 13.6 * sc, 12.0 * sc), cls.ALIGN_CENTER, "F3")

    @classmethod
    def _draw_docs(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(5.2 * sc, 3.6 * sc, 13.6 * sc, 16.8 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 1.2 * sc))
        for y in (7.4, 10.4, 13.4, 16.4):
            p.drawLine(QPointF(7.4 * sc, y * sc), QPointF(16.6 * sc, y * sc))

    @classmethod
    def _draw_help(cls, p: QPainter, s: float):
        """Help: circle with a question mark drawn from strokes."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.55 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 8.2 * sc, 8.2 * sc)
        path = QPainterPath()
        path.moveTo(9.2 * sc, 9.6 * sc)
        path.cubicTo(9.2 * sc, 5.9 * sc, 14.8 * sc, 5.9 * sc, 14.8 * sc, 9.4 * sc)
        path.cubicTo(14.8 * sc, 11.6 * sc, 12.0 * sc, 11.6 * sc, 12.0 * sc, 14.0 * sc)
        p.setPen(cls._pen(cls.C_WHITE, 1.6 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawPath(path)
        cls._grip_dot(p, 12.0 * sc, 17.0 * sc, 1.1 * sc, cls.C_AMBER)

    @classmethod
    def _draw_about(cls, p: QPainter, s: float):
        """About: the plugin's own emblem with an info badge."""
        cls._emblem(p, s)
        cls._badge(p, s, "i", cls.C_CYAN, cx=18.4, cy=18.4, r=5.0)

    @classmethod
    def _draw_info(cls, p: QPainter, s: float):
        """Info: circle with an i drawn from strokes."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.55 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 8.2 * sc, 8.2 * sc)
        cls._grip_dot(p, 12.0 * sc, 7.9 * sc, 1.15 * sc, cls.C_CYAN)
        p.setPen(cls._pen(cls.C_WHITE, 1.9 * sc))
        p.drawLine(QPointF(12.0 * sc, 11.0 * sc), QPointF(12.0 * sc, 16.6 * sc))

    @classmethod
    def _draw_collapse(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.8 * sc))
        p.drawPolyline(QPolygonF([QPointF(6.0 * sc, 15.0 * sc), QPointF(12.0 * sc, 9.0 * sc), QPointF(18.0 * sc, 15.0 * sc)]))

    @classmethod
    def _draw_expand(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.8 * sc))
        p.drawPolyline(QPolygonF([QPointF(6.0 * sc, 9.0 * sc), QPointF(12.0 * sc, 15.0 * sc), QPointF(18.0 * sc, 9.0 * sc)]))

    @classmethod
    def _draw_close(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.8 * sc))
        p.drawLine(QPointF(6.5 * sc, 6.5 * sc), QPointF(17.5 * sc, 17.5 * sc))
        p.drawLine(QPointF(17.5 * sc, 6.5 * sc), QPointF(6.5 * sc, 17.5 * sc))

    # ------------------ Status Bar Drafting Toggle Icons ------------------

    @classmethod
    def _draw_grid(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.25 * sc))
        for pos in (6.0, 12.0, 18.0):
            p.drawLine(QPointF(pos * sc, 4.0 * sc), QPointF(pos * sc, 20.0 * sc))
            p.drawLine(QPointF(4.0 * sc, pos * sc), QPointF(20.0 * sc, pos * sc))

    @classmethod
    def _draw_snap(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_MUTED))
        r = max(1.0, 1.15 * sc)
        for x in (6.0, 12.0, 18.0):
            for y in (6.0, 12.0, 18.0):
                p.drawEllipse(QPointF(x * sc, y * sc), r, r)
        p.setPen(cls._pen(cls.C_GREEN, 1.65 * sc, join=cls.MITER_JOIN))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(QRectF(9.2 * sc, 9.2 * sc, 5.6 * sc, 5.6 * sc))

    @classmethod
    def _draw_grid_snap(cls, p: QPainter, s: float):
        """Grid snap: grid lines with a green snap marker on an intersection."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.0 * sc))
        for pos in (5.0, 12.0, 19.0):
            p.drawLine(QPointF(pos * sc, 3.5 * sc), QPointF(pos * sc, 20.5 * sc))
            p.drawLine(QPointF(3.5 * sc, pos * sc), QPointF(20.5 * sc, pos * sc))
        p.setPen(cls._pen(cls.C_GREEN, 1.65 * sc, join=cls.MITER_JOIN))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(9.4 * sc, 9.4 * sc, 5.2 * sc, 5.2 * sc))

    @classmethod
    def _draw_osnap(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_GREEN, 1.7 * sc, join=cls.MITER_JOIN))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(QRectF(6.2 * sc, 6.2 * sc, 11.6 * sc, 11.6 * sc))
        p.drawLine(QPointF(12.0 * sc, 3.2 * sc), QPointF(12.0 * sc, 20.8 * sc))
        p.drawLine(QPointF(3.2 * sc, 12.0 * sc), QPointF(20.8 * sc, 12.0 * sc))

    @classmethod
    def _draw_ortho(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.75 * sc))
        p.drawLine(QPointF(5.5 * sc, 18.5 * sc), QPointF(19.0 * sc, 18.5 * sc))
        p.drawLine(QPointF(5.5 * sc, 18.5 * sc), QPointF(5.5 * sc, 5.0 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.35 * sc, join=cls.MITER_JOIN))
        p.drawRect(QRectF(5.5 * sc, 13.5 * sc, 5.0 * sc, 5.0 * sc))

    @classmethod
    def _draw_polar(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.drawLine(QPointF(5.5 * sc, 18.5 * sc), QPointF(19.0 * sc, 18.5 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.55 * sc, cls.DASH_LINE))
        p.drawLine(QPointF(5.5 * sc, 18.5 * sc), QPointF(18.5 * sc, 5.5 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.35 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawArc(QRectF(-0.5 * sc, 12.5 * sc, 12.0 * sc, 12.0 * sc), 0, 45 * 16)

    @classmethod
    def _draw_isodraft(cls, p: QPainter, s: float):
        sc = s / 24.0
        cx, cy = 12.0 * sc, 13.2 * sc
        p.setPen(cls._pen(cls.C_CYAN, 1.7 * sc))
        p.drawLine(QPointF(cx, cy), QPointF(cx, cy - 8.4 * sc))
        p.setPen(cls._pen(cls.C_RED, 1.7 * sc))
        p.drawLine(QPointF(cx, cy), QPointF(cx + 7.6 * sc, cy + 4.4 * sc))
        p.setPen(cls._pen(cls.C_GREEN, 1.7 * sc))
        p.drawLine(QPointF(cx, cy), QPointF(cx - 7.6 * sc, cy + 4.4 * sc))

    @classmethod
    def _draw_autotrack(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_GREEN, 1.45 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawPolygon(QPolygonF([
            QPointF(6.0 * sc, 9.5 * sc),
            QPointF(8.5 * sc, 12.0 * sc),
            QPointF(6.0 * sc, 14.5 * sc),
            QPointF(3.5 * sc, 12.0 * sc),
        ]))
        p.setPen(cls._pen(cls.C_GREEN, 1.35 * sc, cls.DASH_LINE))
        p.drawLine(QPointF(8.8 * sc, 12.0 * sc), QPointF(19.2 * sc, 12.0 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.drawLine(QPointF(19.2 * sc, 9.2 * sc), QPointF(19.2 * sc, 14.8 * sc))
        p.drawLine(QPointF(16.4 * sc, 12.0 * sc), QPointF(22.0 * sc, 12.0 * sc))

    @classmethod
    def _draw_otrack(cls, p: QPainter, s: float):
        cls._draw_autotrack(p, s)
        cls._badge(p, s, "x", cls.C_GREEN, cx=18.6, cy=18.6, r=4.6)

    @classmethod
    def _draw_dyn(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.5 * sc))
        p.drawLine(QPointF(3.5 * sc, 10.8 * sc), QPointF(10.5 * sc, 10.8 * sc))
        p.drawLine(QPointF(7.0 * sc, 7.2 * sc), QPointF(7.0 * sc, 14.4 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRoundedRect(QRectF(10.8 * sc, 7.6 * sc, 10.4 * sc, 8.6 * sc), 1.4 * sc, 1.4 * sc)
        p.setPen(cls._pen(cls.C_AMBER, 1.35 * sc))
        p.drawLine(QPointF(12.6 * sc, 12.0 * sc), QPointF(19.4 * sc, 12.0 * sc))

    @classmethod
    def _draw_lwt(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.0 * sc))
        p.drawLine(QPointF(4.5 * sc, 7.0 * sc), QPointF(19.5 * sc, 7.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 2.0 * sc))
        p.drawLine(QPointF(4.5 * sc, 12.0 * sc), QPointF(19.5 * sc, 12.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 3.2 * sc))
        p.drawLine(QPointF(4.5 * sc, 17.5 * sc), QPointF(19.5 * sc, 17.5 * sc))

    @classmethod
    def _draw_lineweight(cls, p: QPainter, s: float):
        """Lineweight list: sample strokes with selection dots."""
        sc = s / 24.0
        for y, w, col in ((6.0, 1.0, cls.C_WHITE), (12.0, 2.0, cls.C_CYAN), (18.0, 3.2, cls.C_CYAN)):
            cls._grip_dot(p, 4.6 * sc, y * sc, 1.2 * sc, cls.C_AMBER)
            p.setPen(cls._pen(col, w * sc))
            p.drawLine(QPointF(8.5 * sc, y * sc), QPointF(20.0 * sc, y * sc))

    @classmethod
    def _draw_infer(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.65 * sc))
        p.drawLine(QPointF(5.0 * sc, 18.0 * sc), QPointF(19.0 * sc, 18.0 * sc))
        p.drawLine(QPointF(5.0 * sc, 18.0 * sc), QPointF(5.0 * sc, 5.0 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.5 * sc))
        p.drawLine(QPointF(11.0 * sc, 7.0 * sc), QPointF(18.5 * sc, 7.0 * sc))
        p.drawLine(QPointF(11.0 * sc, 11.0 * sc), QPointF(18.5 * sc, 11.0 * sc))

    @classmethod
    def _draw_trp(cls, p: QPainter, s: float):
        """Transparency checkerboard toggle icon."""
        sc = s / 24.0
        p.setPen(cls.NO_PEN)
        for r in range(3):
            for c in range(3):
                if (r + c) % 2 == 0:
                    p.setBrush(QBrush(cls.C_CYAN))
                else:
                    p.setBrush(QBrush(cls.C_FILL_ALT))
                p.drawRect(QRectF((4.5 + c * 5.0) * sc, (4.5 + r * 5.0) * sc, 5.0 * sc, 5.0 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 1.2 * sc, join=cls.MITER_JOIN))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(QRectF(4.5 * sc, 4.5 * sc, 15.0 * sc, 15.0 * sc))

    @classmethod
    def _draw_transparency(cls, p: QPainter, s: float):
        """Transparency: droplet, half filled."""
        sc = s / 24.0
        path = QPainterPath()
        path.moveTo(12.0 * sc, 3.2 * sc)
        path.cubicTo(12.0 * sc, 3.2 * sc, 5.0 * sc, 10.6 * sc, 5.0 * sc, 14.8 * sc)
        path.cubicTo(5.0 * sc, 18.6 * sc, 8.2 * sc, 21.0 * sc, 12.0 * sc, 21.0 * sc)
        path.cubicTo(15.8 * sc, 21.0 * sc, 19.0 * sc, 18.6 * sc, 19.0 * sc, 14.8 * sc)
        path.cubicTo(19.0 * sc, 10.6 * sc, 12.0 * sc, 3.2 * sc, 12.0 * sc, 3.2 * sc)
        p.setPen(cls._pen(cls.C_CYAN, 1.6 * sc))
        p.setBrush(QBrush(cls._tint(cls.C_CYAN, 40)))
        p.drawPath(path)
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls._tint(cls.C_CYAN, 150)))
        p.drawPie(QRectF(5.6 * sc, 9.6 * sc, 12.8 * sc, 11.0 * sc), 180 * 16, 180 * 16)

    @classmethod
    def _draw_qp(cls, p: QPainter, s: float):
        """Quick Properties toggle icon."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.4 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(4.0 * sc, 4.5 * sc, 16.0 * sc, 15.0 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.3 * sc))
        p.drawLine(QPointF(6.5 * sc, 8.8 * sc), QPointF(17.5 * sc, 8.8 * sc))
        p.setPen(cls._pen(cls.C_WHITE, 1.2 * sc))
        p.drawLine(QPointF(6.5 * sc, 12.4 * sc), QPointF(15.0 * sc, 12.4 * sc))
        p.drawLine(QPointF(6.5 * sc, 15.8 * sc), QPointF(16.5 * sc, 15.8 * sc))

    @classmethod
    def _draw_quick_properties(cls, p: QPainter, s: float):
        cls._draw_qp(p, s)
        cls._badge(p, s, "star", cls.C_AMBER, cx=18.4, cy=18.4, r=4.8)

    @classmethod
    def _draw_selection_cycling(cls, p: QPainter, s: float):
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.4 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawRect(QRectF(4.0 * sc, 4.0 * sc, 11.0 * sc, 11.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.55 * sc))
        p.setBrush(QBrush(_qc(56, 189, 248, 45)))
        p.drawRect(QRectF(9.0 * sc, 9.0 * sc, 11.0 * sc, 11.0 * sc))

    @classmethod
    def _draw_model_space(cls, p: QPainter, s: float):
        """Model space: isometric wire cube with axes."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.4 * sc))
        p.setBrush(QBrush(cls._tint(cls.C_CYAN, 28)))
        p.drawPolygon(QPolygonF([QPointF(12.0 * sc, 3.5 * sc), QPointF(19.5 * sc, 7.8 * sc), QPointF(12.0 * sc, 12.0 * sc),
                                 QPointF(4.5 * sc, 7.8 * sc)]))
        p.setBrush(cls.NO_BRUSH)
        p.drawPolyline(QPolygonF([QPointF(4.5 * sc, 7.8 * sc), QPointF(4.5 * sc, 16.2 * sc), QPointF(12.0 * sc, 20.5 * sc),
                                  QPointF(19.5 * sc, 16.2 * sc), QPointF(19.5 * sc, 7.8 * sc)]))
        p.drawLine(QPointF(12.0 * sc, 12.0 * sc), QPointF(12.0 * sc, 20.5 * sc))
        p.setPen(cls._pen(cls.C_RED, 1.6 * sc))
        p.drawLine(QPointF(12.0 * sc, 12.0 * sc), QPointF(17.0 * sc, 14.9 * sc))
        p.setPen(cls._pen(cls.C_GREEN, 1.6 * sc))
        p.drawLine(QPointF(12.0 * sc, 12.0 * sc), QPointF(7.0 * sc, 14.9 * sc))

    @classmethod
    def _draw_paper_space(cls, p: QPainter, s: float):
        """Paper space: sheet with a viewport frame."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(3.6 * sc, 4.0 * sc, 16.8 * sc, 16.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc, cls.DASH_LINE))
        p.setBrush(QBrush(cls._tint(cls.C_CYAN, 34)))
        p.drawRect(QRectF(6.6 * sc, 7.0 * sc, 10.8 * sc, 8.0 * sc))

    @classmethod
    def _draw_workspace_gear(cls, p: QPainter, s: float):
        """AutoCAD Status Bar Workspace Switching Gear."""
        sc = s / 24.0
        cx, cy = 12.0 * sc, 12.0 * sc
        p.setPen(cls._pen(cls.C_WHITE, 1.65 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(cx, cy), 4.2 * sc, 4.2 * sc)
        for i in range(8):
            ang = math.radians(i * 45.0)
            p.drawLine(
                QPointF(cx + 5.6 * sc * math.cos(ang), cy + 5.6 * sc * math.sin(ang)),
                QPointF(cx + 8.6 * sc * math.cos(ang), cy + 8.6 * sc * math.sin(ang)),
            )

    @classmethod
    def _emblem(cls, p: QPainter, s: float):
        """QGIS CAD Suite emblem: slate tile, cyan crosshair ring, amber compass legs, blue CAD bar."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_BLUE, 1.5 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRoundedRect(QRectF(1.8 * sc, 1.8 * sc, 20.4 * sc, 20.4 * sc), 4.0 * sc, 4.0 * sc)
        p.setPen(cls._pen(cls.C_CYAN, 1.3 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(12.0 * sc, 9.6 * sc), 4.6 * sc, 4.6 * sc)
        p.drawLine(QPointF(5.4 * sc, 9.6 * sc), QPointF(18.6 * sc, 9.6 * sc))
        p.drawLine(QPointF(12.0 * sc, 4.0 * sc), QPointF(12.0 * sc, 15.2 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.5 * sc))
        p.drawLine(QPointF(12.0 * sc, 6.4 * sc), QPointF(8.2 * sc, 15.0 * sc))
        p.drawLine(QPointF(12.0 * sc, 6.4 * sc), QPointF(15.8 * sc, 15.0 * sc))
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_BLUE))
        p.drawRoundedRect(QRectF(6.4 * sc, 16.8 * sc, 11.2 * sc, 3.4 * sc), 1.2 * sc, 1.2 * sc)

    @classmethod
    def _draw_node(cls, p: QPainter, s: float):
        """POINT command: crosshair point marker."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawEllipse(QPointF(12.0 * sc, 12.0 * sc), 6.2 * sc, 6.2 * sc)
        p.drawLine(QPointF(12.0 * sc, 3.0 * sc), QPointF(12.0 * sc, 21.0 * sc))
        p.drawLine(QPointF(3.0 * sc, 12.0 * sc), QPointF(21.0 * sc, 12.0 * sc))
        cls._grip_dot(p, 12.0 * sc, 12.0 * sc, 1.7 * sc, cls.C_AMBER)

    @classmethod
    def _draw_layout(cls, p: QPainter, s: float):
        """Layout / sheet tab: sheet with a viewport and a title block."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_WHITE, 1.35 * sc))
        p.setBrush(QBrush(cls.C_FILL))
        p.drawRect(QRectF(3.4 * sc, 3.8 * sc, 17.2 * sc, 16.4 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.3 * sc))
        p.drawRect(QRectF(5.6 * sc, 6.0 * sc, 12.8 * sc, 8.0 * sc))
        p.setPen(cls.NO_PEN)
        p.setBrush(QBrush(cls.C_AMBER))
        p.drawRect(QRectF(13.4 * sc, 16.0 * sc, 5.0 * sc, 2.4 * sc))

    @classmethod
    def _draw_area(cls, p: QPainter, s: float):
        """AREA: polygon with hatched interior and an amber centroid."""
        sc = s / 24.0
        poly = QPolygonF([QPointF(4.0 * sc, 17.5 * sc), QPointF(6.5 * sc, 6.0 * sc), QPointF(17.5 * sc, 4.5 * sc),
                          QPointF(20.0 * sc, 16.0 * sc)])
        p.setPen(cls._pen(cls.C_CYAN, 1.6 * sc))
        p.setBrush(QBrush(cls._tint(cls.C_CYAN, 52)))
        p.drawPolygon(poly)
        p.setPen(cls._pen(cls.C_CYAN, 0.9 * sc))
        for off in (-3.0, 0.0, 3.0):
            p.drawLine(QPointF((8.0 + off) * sc, 15.0 * sc), QPointF((13.0 + off) * sc, 7.5 * sc))
        cls._grip_dot(p, 12.0 * sc, 11.2 * sc, 1.6 * sc, cls.C_AMBER)
        cls._badge(p, s, "frame", cls.C_AMBER, cx=18.6, cy=18.8, r=4.4)

    @classmethod
    def _draw_copybase(cls, p: QPainter, s: float):
        cls._draw_copy(p, s)
        cls._badge(p, s, "pin", cls.C_AMBER)

    @classmethod
    def _draw_id_point(cls, p: QPainter, s: float):
        """ID: coordinate pin over guide lines."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.2 * sc, cls.DOT_LINE))
        p.drawLine(QPointF(3.0 * sc, 18.0 * sc), QPointF(21.0 * sc, 18.0 * sc))
        p.drawLine(QPointF(7.0 * sc, 3.0 * sc), QPointF(7.0 * sc, 21.0 * sc))
        p.setPen(cls._pen(cls.C_CYAN, 1.6 * sc))
        p.setBrush(QBrush(cls._tint(cls.C_CYAN, 50)))
        p.drawEllipse(QPointF(14.5 * sc, 9.5 * sc), 4.4 * sc, 4.4 * sc)
        p.drawLine(QPointF(14.5 * sc, 13.9 * sc), QPointF(14.5 * sc, 18.0 * sc))
        cls._grip_dot(p, 14.5 * sc, 9.5 * sc, 1.4 * sc, cls.C_AMBER)

    @classmethod
    def _draw_clear_history(cls, p: QPainter, s: float):
        """CLEAR: console lines swept away."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_MUTED, 1.4 * sc))
        for y, x1 in ((6.5, 19.5), (11.0, 14.0)):
            p.drawLine(QPointF(4.5 * sc, y * sc), QPointF(x1 * sc, y * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.6 * sc))
        p.setBrush(cls.NO_BRUSH)
        p.drawPolyline(QPolygonF([QPointF(4.5 * sc, 16.0 * sc), QPointF(7.5 * sc, 19.0 * sc), QPointF(4.5 * sc, 22.0 * sc)]))
        p.drawLine(QPointF(10.5 * sc, 20.0 * sc), QPointF(14.5 * sc, 20.0 * sc))
        cls._badge(p, s, "x", cls.C_RED, cx=18.4, cy=14.0, r=4.4)

    @classmethod
    def _draw_mleader(cls, p: QPainter, s: float):
        """MLEADER: multiple leader lines converging on a text note."""
        sc = s / 24.0
        p.setPen(cls._pen(cls.C_CYAN, 1.5 * sc))
        p.drawLine(QPointF(5.5 * sc, 5.5 * sc), QPointF(13.0 * sc, 12.5 * sc))
        p.drawLine(QPointF(5.5 * sc, 19.0 * sc), QPointF(13.0 * sc, 12.5 * sc))
        cls._draw_arrow(p, QPointF(8.0 * sc, 7.8 * sc), QPointF(3.6 * sc, 3.8 * sc), 4.2 * sc, cls.C_CYAN)
        cls._draw_arrow(p, QPointF(8.0 * sc, 17.0 * sc), QPointF(3.6 * sc, 21.0 * sc), 4.2 * sc, cls.C_CYAN)
        p.setPen(cls._pen(cls.C_WHITE, 1.5 * sc))
        p.drawLine(QPointF(13.0 * sc, 12.5 * sc), QPointF(20.5 * sc, 12.5 * sc))
        p.setPen(cls._pen(cls.C_AMBER, 1.3 * sc))
        p.drawLine(QPointF(14.0 * sc, 9.2 * sc), QPointF(20.0 * sc, 9.2 * sc))
        p.drawLine(QPointF(14.0 * sc, 15.8 * sc), QPointF(20.0 * sc, 15.8 * sc))


# --------------------------------------------------------------------------
# Command name -> icon key (authoritative; the command-line completer, ribbon
# tooltips and the QGIS toolbar resolve icons through CadIconFactory.icon_key_for_command)
# --------------------------------------------------------------------------

COMMAND_ICON_KEYS: Dict[str, str] = {
    # Draw
    "LINE": "line", "PLINE": "polyline", "POLYLINE": "polyline", "CIRCLE": "circle", "ARC": "arc",
    "RECTANGLE": "rectangle", "RECT": "rectangle", "RECTANG": "rectangle", "POLYGON": "polygon",
    "ELLIPSE": "ellipse", "SPLINE": "spline", "HATCH": "hatch", "REVCLOUD": "revcloud",
    "WIPEOUT": "wipeout", "POINT": "node", "XLINE": "xline", "RAY": "ray", "DONUT": "donut",
    "BOUNDARY": "boundary", "REGION": "region",
    # Modify
    "MOVE": "move", "COPY": "copy", "COPYBASE": "copybase", "ROTATE": "rotate", "MIRROR": "mirror",
    "SCALE": "scale", "TRIM": "trim", "EXTEND": "extend", "OFFSET": "offset", "FILLET": "fillet",
    "CHAMFER": "chamfer", "STRETCH": "stretch", "ARRAY": "array", "ARRAYRECT": "array_rect",
    "ARRAYPOLAR": "array_polar", "ARRAYPATH": "array_path", "ERASE": "erase", "DELETE": "erase",
    "EXPLODE": "explode", "BREAK": "break", "JOIN": "join", "ALIGN": "align", "LENGTHEN": "lengthen",
    "PEDIT": "pedit", "MATCHPROP": "matchprop", "OVERKILL": "overkill",
    # Annotate
    "TEXT": "text", "DTEXT": "text", "MTEXT": "mtext", "DIMENSION": "dimension", "DIM": "dimension",
    "DIMLINEAR": "dim_linear", "DIMALIGNED": "dim_aligned", "DIMANGULAR": "dim_angular",
    "DIMRADIUS": "dim_radius", "DIMDIAMETER": "dim_diameter", "QDIM": "qdim", "LEADER": "leader",
    "MLEADER": "mleader", "GISLEADER": "gis_leader", "TABLE": "table",
    # Layers
    "LAYER": "layer_properties", "LAYFRZ": "layer_freeze", "LAYTHW": "layer_thaw", "LAYOFF": "layer_off",
    "LAYLCK": "layer_lock", "LAYULK": "layer_unlock", "LAYISO": "layer_isolate", "LAYUNISO": "layer_unisolate",
    # Blocks / properties
    "BLOCK": "block", "INSERT": "insert", "PROPERTIES": "properties",
    # Inquiry / utilities
    "MEASURE": "measure", "DIST": "distance", "MEASUREGEOM": "measure", "AREA": "area", "ID": "id_point",
    "LIST": "list_cmd", "CALC": "calc", "QSELECT": "qselect", "PURGE": "purge", "UNITS": "units",
    "OPTIONS": "settings", "REGEN": "regen",
    # View / history / output
    "ZOOM": "zoom_realtime", "PAN": "pan", "UNDO": "undo", "REDO": "redo", "PLOT": "plot",
    # Console built-ins
    "HELP": "help", "CLEAR": "clear_history", "STUDIO": "app_a",
}

_COMMAND_PREFIX_FALLBACK = (
    ("DIM", "dimension"), ("ZOOM", "zoom_realtime"), ("LAY", "layer_properties"), ("ARRAY", "array"),
    ("MLEADER", "mleader"), ("TEXT", "text"),
)


def _icon_key_for_command(cmd_name: str) -> str:
    key = (cmd_name or "").strip().upper()
    name = COMMAND_ICON_KEYS.get(key)
    if name and CadIconFactory.has_icon(name):
        return name
    for prefix, fallback in _COMMAND_PREFIX_FALLBACK:
        if key.startswith(prefix):
            return fallback
    return "cli"


CadIconFactory.icon_key_for_command = staticmethod(_icon_key_for_command)
