# -*- coding: utf-8 -*-
"""
Lossless CAD <-> GIS geometry conversion for QGIS CAD Suite.

* ``qgs_to_dxf``  : QgsGeometry -> ezdxf entities (true arcs as bulges / ARC / CIRCLE,
  rings as closed LWPOLYLINE, optional HATCH with islands, Z kept).
* ``dxf_to_qgs``  : ezdxf entity -> QgsGeometry (bulges -> CircularString/CompoundCurve,
  HATCH boundary paths -> polygons with holes, 3D polylines -> Z geometries).
* ``clean_lines`` : make CAD linework topologically clean (snap, close, dedupe, merge).
* ``polygonize``  : build GIS polygons (holes respected) from CAD linework.

ezdxf is imported lazily: the module loads without it, functions then return
None / empty results and ``last_error`` holds a French message.

Bulge maths (exact, no linearisation):
  export  : arc (a, m, b) -> bulge = sign * (|u||v| + u.v) / |u x v|, u = a-m, v = b-m
            (= tan(sweep/4)); sign > 0 when the arc runs counter-clockwise.
  import  : bulge b on chord p1->p2 -> arc midpoint = (p1+p2)/2 + b/2 * (dy, -dx).
"""

import math
from typing import Dict, List, Optional, Tuple

from qgis.core import (
    QgsAbstractGeometry,
    QgsCircularString,
    QgsCompoundCurve,
    QgsCurve,
    QgsCurvePolygon,
    QgsFeature,
    QgsGeometry,
    QgsGeometryCollection,
    QgsLineString,
    QgsMultiPolygon,
    QgsMultiSurface,
    QgsPoint,
    QgsPolygon,
    QgsRectangle,
    QgsSpatialIndex,
    QgsVectorLayer,
)

try:  # plugin package
    from ..compat import geometry_type, wkb_has_z, wkb_is_multi, make_field
except Exception:  # pragma: no cover - standalone use
    geometry_type = wkb_has_z = wkb_is_multi = make_field = None

__all__ = [
    "qgs_to_dxf",
    "dxf_to_qgs",
    "clean_lines",
    "polygonize",
    "curves_to_polygon",
    "bulge_from_arc",
    "arc_midpoint_from_bulge",
    "last_error",
    "last_stats",
]

last_error: str = ""
last_stats: Dict[str, int] = {}

_EPS = 1e-12

# HATCH boundary path flags (DXF group code 92)
_PATH_EXTERNAL = 1
_PATH_TEXTBOX = 8
_PATH_OUTERMOST = 16


def _set_error(msg: str) -> None:
    global last_error
    last_error = msg


def _ezdxf():
    """Lazy ezdxf import; None (and a French last_error) when unavailable."""
    try:
        import ezdxf  # noqa: F401
        return ezdxf
    except Exception as exc:  # pragma: no cover - depends on install
        _set_error("Le module Python 'ezdxf' est introuvable : %s" % exc)
        return None


def _max_difference():
    """QgsAbstractGeometry.MaximumDifference (Qt5 unscoped / Qt6 scoped enum)."""
    scope = getattr(QgsAbstractGeometry, "SegmentationToleranceType", None)
    if scope is not None and hasattr(scope, "MaximumDifference"):
        return scope.MaximumDifference
    return QgsAbstractGeometry.MaximumDifference


def _rel_tol(geom, cap: float = 1e-3) -> float:
    """Linearisation tolerance relative to the geometry size: min(cap, 1e-4 x bbox diagonal),
    floor 1e-12 (works in degrees as well as in metres)."""
    try:
        bb = geom.boundingBox()
        diag = math.hypot(bb.width(), bb.height())
    except Exception:
        diag = 0.0
    return max(min(cap, 1e-4 * diag), 1e-12)


def _segmentize(curve, tolerance: float):
    tol = tolerance if tolerance and tolerance > 0 else 0.01
    return curve.segmentize(tol, _max_difference())


# ---------------------------------------------------------------------------
# Exact bulge maths
# ---------------------------------------------------------------------------

def bulge_from_arc(a, m, b) -> float:
    """Exact DXF bulge of the arc a -> m -> b (2D tuples). 0 for straight/degenerate."""
    ux, uy = a[0] - m[0], a[1] - m[1]
    vx, vy = b[0] - m[0], b[1] - m[1]
    cross = ux * vy - uy * vx
    lu = math.hypot(ux, uy)
    lv = math.hypot(vx, vy)
    if lu <= _EPS or lv <= _EPS:
        return 0.0
    if abs(cross) <= 1e-15 * lu * lv:
        return 0.0
    mag = (lu * lv + (ux * vx + uy * vy)) / abs(cross)
    # orientation of (a, m, b): cross(m-a, b-m) = cross(-u, v) = -cross(u, v)
    return mag if cross < 0 else -mag


def arc_midpoint_from_bulge(p1, p2, bulge: float) -> Tuple[float, float]:
    """Exact midpoint of the arc defined by a bulge on chord p1 -> p2."""
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    return ((p1[0] + p2[0]) * 0.5 + bulge * 0.5 * dy,
            (p1[1] + p2[1]) * 0.5 - bulge * 0.5 * dx)


def _circumcircle(a, m, b):
    """Centre (x, y) and radius of the circle through 3 points (None if collinear)."""
    bx, by = m[0] - a[0], m[1] - a[1]
    cx, cy = b[0] - a[0], b[1] - a[1]
    d = 2.0 * (bx * cy - by * cx)
    if abs(d) <= _EPS * max(1.0, bx * bx + by * by, cx * cx + cy * cy):
        return None
    b2 = bx * bx + by * by
    c2 = cx * cx + cy * cy
    ux = (cy * b2 - by * c2) / d
    uy = (bx * c2 - cx * b2) / d
    return (a[0] + ux, a[1] + uy), math.hypot(ux, uy)


def _same_xy(p, q, tol: float = 0.0) -> bool:
    return abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol


# ---------------------------------------------------------------------------
# QGIS -> DXF
# ---------------------------------------------------------------------------

def _pt3(p: QgsPoint):
    z = p.z() if p.is3D() else None
    if z is not None and math.isnan(z):
        z = None
    return (p.x(), p.y(), z)


def _curve_bulge_vertices(curve) -> Tuple[List[list], bool]:
    """Curve -> ([[x, y, z, bulge], ...], closed). Bulge of vertex i applies to i -> i+1."""
    out: List[list] = []

    def add_point(p, bulge=0.0):
        if out and _same_xy(out[-1], p) and (out[-1][2] == p[2] or p[2] is None):
            # identical joint vertex: only refresh the outgoing bulge
            out[-1][3] = bulge
            return
        out.append([p[0], p[1], p[2], bulge])

    def walk(c):
        if isinstance(c, QgsCompoundCurve):
            for i in range(c.nCurves()):
                walk(c.curveAt(i))
        elif isinstance(c, QgsCircularString):
            n = c.numPoints()
            pts = [_pt3(c.pointN(i)) for i in range(n)]
            i = 0
            while i + 2 < n:
                a, m, b = pts[i], pts[i + 1], pts[i + 2]
                if _same_xy(a, b):
                    # full circle stored as (a, opposite, a): two semicircles
                    add_point(a, 1.0)
                    add_point(m, 1.0)
                else:
                    add_point(a, bulge_from_arc(a, m, b))
                i += 2
            if n:
                add_point(pts[min(i, n - 1)], 0.0)
        else:
            for i in range(c.numPoints()):
                add_point(_pt3(c.pointN(i)), 0.0)

    walk(curve)
    closed = len(out) > 2 and _same_xy(out[0], out[-1])
    if closed:
        out.pop()
    elif len(out) == 2 and _same_xy(out[0], out[-1]) and out[0][3]:
        closed = True
        out.pop()
    if out and not closed:
        out[-1][3] = 0.0
    return out, closed


def _const_z(zs) -> Tuple[bool, float]:
    """(is_constant, value) for a list of z (None = 2D)."""
    vals = [z for z in zs if z is not None]
    if not vals:
        return True, 0.0
    z0 = vals[0]
    tol = 1e-9 * max(1.0, abs(z0))
    return all(abs(z - z0) <= tol for z in vals), z0


def _add_arc_entity(layout, a, m, b, z, attribs):
    """Single open arc -> ARC (clockwise arcs use extrusion (0,0,-1) to keep direction)."""
    from ezdxf.math import OCS, Vec3
    cc = _circumcircle(a, m, b)
    if cc is None:
        return None
    (cx, cy), r = cc
    ccw = bulge_from_arc(a, m, b) > 0
    extrusion = (0.0, 0.0, 1.0) if ccw else (0.0, 0.0, -1.0)
    ocs = OCS(extrusion)
    zz = z or 0.0
    c_o = ocs.from_wcs(Vec3(cx, cy, zz))
    a_o = ocs.from_wcs(Vec3(a[0], a[1], zz))
    b_o = ocs.from_wcs(Vec3(b[0], b[1], zz))
    sa = math.degrees(math.atan2(a_o.y - c_o.y, a_o.x - c_o.x))
    ea = math.degrees(math.atan2(b_o.y - c_o.y, b_o.x - c_o.x))
    att = dict(attribs)
    if not ccw:
        att["extrusion"] = extrusion
    return layout.add_arc(center=(c_o.x, c_o.y, c_o.z), radius=r, start_angle=sa, end_angle=ea,
                          dxfattribs=att)


def _export_curve(layout, curve, attribs, keep_curves, tol, force_closed=False) -> list:
    if not keep_curves and curve.hasCurvedSegments():
        curve = _segmentize(curve, tol)
    # closed 5-point CircularString whose two arcs lie on one circle (same turn) -> CIRCLE
    if not force_closed and isinstance(curve, QgsCircularString) and curve.numPoints() == 5:
        p = [_pt3(curve.pointN(i)) for i in range(5)]
        const, z = _const_z([q[2] for q in p])
        if const and _same_xy(p[0], p[4]) and not _same_xy(p[0], p[2]):
            c1 = _circumcircle(p[0], p[1], p[2])
            c2 = _circumcircle(p[2], p[3], p[4])
            b1, b2 = bulge_from_arc(p[0], p[1], p[2]), bulge_from_arc(p[2], p[3], p[4])
            if c1 and c2 and b1 * b2 > 0:
                (x1, y1), r1 = c1
                (x2, y2), r2 = c2
                if math.hypot(x1 - x2, y1 - y2) <= 1e-9 * max(1.0, r1) and abs(r1 - r2) <= 1e-9 * max(1.0, r1):
                    zz = z if p[0][2] is not None else 0.0
                    return [layout.add_circle(center=((x1 + x2) * 0.5, (y1 + y2) * 0.5, zz or 0.0),
                                              radius=(r1 + r2) * 0.5, dxfattribs=dict(attribs))]
    # single CircularString of 3 points: CIRCLE / ARC
    if (not force_closed and isinstance(curve, QgsCircularString) and curve.numPoints() == 3):
        a, m, b = (_pt3(curve.pointN(i)) for i in range(3))
        const, z = _const_z([a[2], m[2], b[2]])
        if const:
            zz = z if a[2] is not None else None
            if _same_xy(a, b):
                c = ((a[0] + m[0]) * 0.5, (a[1] + m[1]) * 0.5)
                r = math.hypot(m[0] - a[0], m[1] - a[1]) * 0.5
                if r > 0:
                    return [layout.add_circle(center=(c[0], c[1], zz or 0.0), radius=r,
                                              dxfattribs=dict(attribs))]
            else:
                e = _add_arc_entity(layout, a, m, b, zz, attribs)
                if e is not None:
                    return [e]
    verts, closed = _curve_bulge_vertices(curve)
    closed = closed or force_closed
    if len(verts) < 2 and not (closed and len(verts) >= 1):
        return []
    has_bulge = any(v[3] for v in verts)
    is3d = curve.is3D()
    const, z = _const_z([v[2] for v in verts])
    if is3d and not const:
        # varying Z: 3D POLYLINE (no bulges possible -> linearise arcs)
        if has_bulge:
            lin = _segmentize(curve, tol)
            pts = [(lin.xAt(i), lin.yAt(i), lin.zAt(i)) for i in range(lin.numPoints())]
            if closed and len(pts) > 2 and _same_xy(pts[0], pts[-1]):
                pts.pop()
        else:
            pts = [(v[0], v[1], v[2] if v[2] is not None else 0.0) for v in verts]
        return [layout.add_polyline3d(pts, close=closed, dxfattribs=dict(attribs))]
    att = dict(attribs)
    if is3d and z:
        att["elevation"] = z
    pl = layout.add_lwpolyline([(v[0], v[1], 0.0, 0.0, v[3]) for v in verts], format="xyseb",
                               close=closed, dxfattribs=att)
    return [pl]


def _ring_hatch_path(curve, keep_curves, tol):
    if not keep_curves and curve.hasCurvedSegments():
        curve = _segmentize(curve, tol)
    verts, _closed = _curve_bulge_vertices(curve)
    zs = [v[2] for v in verts if v[2] is not None]
    return [(v[0], v[1], v[3]) for v in verts], (zs[0] if zs else None)


def _surface_rings(surface) -> List:
    rings = []
    ext = surface.exteriorRing()
    if ext is not None:
        rings.append(ext)
    for i in range(surface.numInteriorRings()):
        rings.append(surface.interiorRing(i))
    return rings


def _iter_parts(abstract):
    if isinstance(abstract, QgsGeometryCollection):
        for i in range(abstract.numGeometries()):
            yield from _iter_parts(abstract.geometryN(i))
    elif hasattr(abstract, "numPatches") and hasattr(abstract, "patchN"):
        for i in range(abstract.numPatches()):  # QgsPolyhedralSurface / TIN (3.40+)
            yield abstract.patchN(i)
    else:
        yield abstract


def qgs_to_dxf(layout, geom: QgsGeometry, dxfattribs: dict = None, keep_curves: bool = True,
               hatch_polygons: bool = False, arc_tolerance: float = 0.01) -> list:
    """Write ``geom`` into the ezdxf ``layout``; return the created entities.

    Point -> POINT; LineString -> LWPOLYLINE (3D POLYLINE when Z varies, LWPOLYLINE
    elevation when Z is constant); CircularString/CompoundCurve -> LWPOLYLINE with exact
    bulges (full circle -> CIRCLE, single open arc -> ARC); Polygon/CurvePolygon -> one
    closed LWPOLYLINE per ring (+ one HATCH with islands when ``hatch_polygons``);
    Multi* -> each part (one HATCH for all polygon parts).
    """
    _set_error("")
    if layout is None or geom is None:
        _set_error("Géométrie ou espace objet DXF manquant.")
        return []
    if _ezdxf() is None:
        return []
    try:
        if geom.isNull() or geom.isEmpty():
            return []
    except Exception:
        return []
    attribs = dict(dxfattribs or {})
    entities: list = []
    hatch_paths: List[Tuple[list, bool]] = []
    hatch_z: Optional[float] = None
    try:
        for part in _iter_parts(geom.constGet()):
            if isinstance(part, QgsPoint):
                z = part.z() if part.is3D() else 0.0
                entities.append(layout.add_point((part.x(), part.y(), 0.0 if math.isnan(z) else z),
                                                 dxfattribs=dict(attribs)))
            elif isinstance(part, QgsCurve):
                entities.extend(_export_curve(layout, part, attribs, keep_curves, arc_tolerance))
            elif isinstance(part, QgsCurvePolygon):
                for idx, ring in enumerate(_surface_rings(part)):
                    if ring is None or ring.isEmpty():
                        continue
                    entities.extend(_export_curve(layout, ring, attribs, keep_curves,
                                                  arc_tolerance, force_closed=True))
                    if hatch_polygons:
                        path, z = _ring_hatch_path(ring, keep_curves, arc_tolerance)
                        if len(path) >= 2:
                            hatch_paths.append((path, idx == 0))
                            if hatch_z is None and z is not None:
                                hatch_z = z
        if hatch_paths:
            hatch = layout.add_hatch(dxfattribs=dict(attribs))
            hatch.dxf.hatch_style = 0  # normal / nested: islands alternate fill
            if hatch_z:
                hatch.dxf.elevation = (0.0, 0.0, hatch_z)
            for path, is_outer in hatch_paths:
                flags = (_PATH_EXTERNAL | _PATH_OUTERMOST) if is_outer else 0
                hatch.paths.add_polyline_path(path, is_closed=True, flags=flags)
            entities.append(hatch)
    except Exception as exc:
        _set_error("Échec de la conversion de la géométrie en entités DXF : %s" % exc)
    return entities


# ---------------------------------------------------------------------------
# DXF -> QGIS
# ---------------------------------------------------------------------------

def _qpt(x, y, z=None) -> QgsPoint:
    return QgsPoint(float(x), float(y)) if z is None else QgsPoint(float(x), float(y), float(z))


def _wcs_points(ocs, pts2d, elevation, want_z):
    """OCS 2D points (+ elevation) -> list of (x, y, z|None) in WCS."""
    from ezdxf.math import Vec3
    out = []
    trivial = ocs is None or not ocs.transform
    for p in pts2d:
        if trivial:
            out.append((p[0], p[1], elevation if want_z else None))
        else:
            w = ocs.to_wcs(Vec3(p[0], p[1], elevation))
            out.append((w.x, w.y, w.z if want_z else None))
    return out


def _bulge_segments(pts2d, bulges, closed, ocs, elevation, want_z):
    """Polyline OCS vertices + bulges -> list of segments in WCS:
    ('L', p1, p2) or ('A', p1, mid, p2)."""
    n = len(pts2d)
    if n == 0:
        return []
    count = n if closed else n - 1
    raw = []
    for i in range(count):
        p1 = pts2d[i]
        p2 = pts2d[(i + 1) % n]
        b = bulges[i] if i < len(bulges) else 0.0
        if _same_xy(p1, p2):
            continue
        if b and abs(b) > 1e-12:
            raw.append(("A", p1, arc_midpoint_from_bulge(p1, p2, b), p2))
        else:
            raw.append(("L", p1, p2))
    segs = []
    for s in raw:
        segs.append((s[0],) + tuple(_wcs_points(ocs, s[1:], elevation, want_z)))
    return segs


def _segments_to_curve(segs):
    """('L'|'A', ...) segments -> QgsLineString / QgsCircularString / QgsCompoundCurve."""
    if not segs:
        return None
    runs = []  # [kind, [points]]
    for s in segs:
        kind = s[0]
        pts = list(s[1:])
        if runs and runs[-1][0] == kind:
            runs[-1][1].extend(pts[1:])
        else:
            if runs:
                pts[0] = runs[-1][1][-1]  # exact joint
            runs.append([kind, pts])
    curves = []
    for kind, pts in runs:
        qpts = [_qpt(*p) for p in pts]
        if kind == "L":
            curves.append(QgsLineString(qpts))
        else:
            cs = QgsCircularString()
            cs.setPoints(qpts)
            curves.append(cs)
    if len(curves) == 1:
        return curves[0]
    cc = QgsCompoundCurve()
    for c in curves:
        cc.addCurve(c)
    return cc


def _finish_curve(curve, keep_curves, tol):
    if curve is None:
        return None
    if not keep_curves and curve.hasCurvedSegments():
        curve = _segmentize(curve, tol)
    return QgsGeometry(curve)


def _entity_ocs(entity):
    try:
        ocs = entity.ocs()
        return ocs if ocs.transform else None
    except Exception:
        return None


def _ocs_tilted(ocs) -> bool:
    """True when the OCS is not parallel to WCS Z (then planar entities get varying Z).
    Extrusion (0,0,-1) (mirrored / clockwise entities) keeps a constant Z = -elevation."""
    if ocs is None:
        return False
    try:
        return abs(abs(float(ocs.uz.z)) - 1.0) > 1e-12
    except Exception:
        return True


def _polyline_curve(pts2d, bulges, closed, ocs, elevation, keep_curves, tol, want_z):
    if not keep_curves and any(abs(b) > 1e-12 for b in bulges):
        segs = _bulge_segments(pts2d, bulges, closed, ocs, elevation, want_z)
        curve = _segments_to_curve(segs)
        return _segmentize(curve, tol) if curve is not None else None
    if any(abs(b) > 1e-12 for b in bulges):
        segs = _bulge_segments(pts2d, bulges, closed, ocs, elevation, want_z)
        return _segments_to_curve(segs)
    w = _wcs_points(ocs, pts2d, elevation, want_z)
    # drop consecutive duplicates
    clean = []
    for p in w:
        if not clean or not (_same_xy(clean[-1], p) and clean[-1][2] == p[2]):
            clean.append(p)
    if closed and len(clean) > 1 and not _same_xy(clean[0], clean[-1]):
        clean.append(clean[0])
    if len(clean) < 2:
        return None
    return QgsLineString([_qpt(*p) for p in clean])


def _circle_points(center, radius):
    """Full circle as the standard 5-point CircularString (two half arcs) starting at angle 0:
    QGIS area()/length() and GEOS then measure it correctly (a 3-point closed form has area 0)."""
    cx, cy = center[0], center[1]
    return [(cx + radius, cy), (cx, cy + radius), (cx - radius, cy), (cx, cy - radius),
            (cx + radius, cy)]


def _arc_points_ocs(center, radius, sa_deg, ea_deg):
    """Arc points CCW from sa to ea: [start, mid, end], or the 5-point form for a 360 deg sweep."""
    sweep = (ea_deg - sa_deg) % 360.0
    cx, cy = center[0], center[1]
    if sweep <= 1e-12:
        sweep = 360.0
    if sweep >= 360.0 - 1e-12:
        if abs(sa_deg % 360.0) <= 1e-12:
            return _circle_points(center, radius), 360.0
        steps = (0.0, 0.25, 0.5, 0.75)
    else:
        steps = (0.0, 0.5)
    pts = []
    for f in steps:
        a = math.radians(sa_deg + sweep * f)
        pts.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    pts.append(pts[0] if sweep >= 360.0 else
               (cx + radius * math.cos(math.radians(sa_deg + sweep)),
                cy + radius * math.sin(math.radians(sa_deg + sweep))))
    return pts, sweep


def _flatten_points(entity, tol):
    return [(v.x, v.y, v.z) for v in entity.flattening(tol if tol and tol > 0 else 0.01)]


def _linestring_wcs(points, closed=False):
    pts = []
    for p in points:
        if not pts or not (_same_xy(pts[-1], p) and pts[-1][2] == p[2]):
            pts.append(p)
    if closed and len(pts) > 2 and not _same_xy(pts[0], pts[-1]):
        pts.append(pts[0])
    if len(pts) < 2:
        return None
    want_z = any(p[2] for p in pts)
    return QgsLineString([_qpt(p[0], p[1], p[2] if want_z else None) for p in pts])


# -- HATCH ------------------------------------------------------------------

def _edge_path_segments(path, tol):
    """Hatch edge path -> list of segments in OCS 2D: ('L', p1, p2) | ('A', p1, m, p2) |
    ('P', [points]) for flattened ellipses/splines."""
    segs = []
    for edge in path.edges:
        et = type(edge).__name__
        if et == "LineEdge":
            segs.append(("L", (edge.start.x, edge.start.y), (edge.end.x, edge.end.y)))
        elif et == "ArcEdge":
            apts, _sw = _arc_points_ocs(edge.center, edge.radius, edge.start_angle,
                                        edge.end_angle)
            if not edge.ccw:
                apts = list(reversed(apts))
            segs.append(("A",) + tuple(apts))
        elif et == "EllipseEdge":
            ct = edge.construction_tool()
            pts = [(v.x, v.y) for v in ct.flattening(tol if tol > 0 else 0.01)]
            if not edge.ccw:
                pts.reverse()
            if len(pts) >= 2:
                segs.append(("P", pts))
        elif et == "SplineEdge":
            try:
                ct = edge.construction_tool()
                pts = [(v.x, v.y) for v in ct.flattening(tol if tol > 0 else 0.01)]
            except Exception:
                pts = [(v[0], v[1]) for v in (edge.fit_points or edge.control_points)]
            if len(pts) >= 2:
                segs.append(("P", pts))
    # chain: orient each segment so it starts where the previous one ended
    out = []
    for s in segs:
        if out:
            prev_end = out[-1][-1] if out[-1][0] != "P" else out[-1][1][-1]
            start = s[1] if s[0] != "P" else s[1][0]
            end = s[-1] if s[0] != "P" else s[1][-1]
            d_start = math.hypot(start[0] - prev_end[0], start[1] - prev_end[1])
            d_end = math.hypot(end[0] - prev_end[0], end[1] - prev_end[1])
            if d_end < d_start:
                s = ("P", list(reversed(s[1]))) if s[0] == "P" else (s[0],) + tuple(reversed(s[1:]))
        out.append(s)
    return out


def _hatch_path_curve(path, ocs, elevation, want_z, keep_curves, tol):
    tname = type(path).__name__
    if tname == "PolylinePath":
        verts = list(path.vertices)
        pts = [(v[0], v[1]) for v in verts]
        bulges = [v[2] if len(v) > 2 else 0.0 for v in verts]
        # explicit closing vertex: drop it (closure comes from the ring)
        if len(pts) > 2 and _same_xy(pts[0], pts[-1]):
            pts.pop()
            bulges.pop()
        curve = _polyline_curve(pts, bulges, True, ocs, elevation, keep_curves, tol, want_z)
        return curve
    segs2d = _edge_path_segments(path, tol)
    segs = []
    for s in segs2d:
        if s[0] == "P":
            pts = s[1]
            for i in range(len(pts) - 1):
                if not _same_xy(pts[i], pts[i + 1]):
                    segs.append(("L",) + tuple(_wcs_points(ocs, [pts[i], pts[i + 1]], elevation,
                                                           want_z)))
        else:
            segs.append((s[0],) + tuple(_wcs_points(ocs, s[1:], elevation, want_z)))
    if not segs:
        return None
    # close the ring (exact joints)
    first = segs[0][1]
    last = segs[-1][-1]
    if not _same_xy(first, last):
        segs.append(("L", last, first))
    else:
        segs[-1] = segs[-1][:-1] + (first,)
    for i in range(1, len(segs)):
        segs[i] = (segs[i][0], segs[i - 1][-1]) + segs[i][2:]
    curve = _segments_to_curve(segs)
    if curve is not None and not keep_curves and curve.hasCurvedSegments():
        curve = _segmentize(curve, tol)
    return curve


def _close_curve(curve):
    """Ensure first == last (exact) for ring usage."""
    if curve is None or curve.numPoints() < 3:
        return None
    s = curve.startPoint()
    e = curve.endPoint()
    if s.x() == e.x() and s.y() == e.y():
        return curve
    if isinstance(curve, QgsLineString):
        c = curve.clone()
        c.addVertex(QgsPoint(s))
        return c
    cc = curve.clone() if isinstance(curve, QgsCompoundCurve) else QgsCompoundCurve()
    if not isinstance(curve, QgsCompoundCurve):
        cc.addCurve(curve.clone())
    cc.addCurve(QgsLineString([QgsPoint(e), QgsPoint(s)]))
    return cc


def curves_to_polygon(curves, keep_curves: bool = True) -> Optional[QgsGeometry]:
    """Closed curves -> polygon(s) with holes by nesting parity (even depth = shell,
    odd depth = hole of its parent, islands in holes = extra parts)."""
    rings = []
    for c in curves:
        c = _close_curve(c)
        if c is None:
            continue
        lin = c if not c.hasCurvedSegments() else _segmentize(c, _rel_tol(c))
        flat = QgsPolygon()
        flat.setExteriorRing(lin.clone() if isinstance(lin, QgsLineString) else QgsLineString(
            [lin.pointN(i) for i in range(lin.numPoints())]))
        fg = QgsGeometry(flat)
        area = abs(fg.area())
        if area <= 0:
            continue
        rings.append({"curve": c, "flat": fg, "area": area, "probe": fg.pointOnSurface()})
    if not rings:
        return None
    rings.sort(key=lambda r: -r["area"])
    for i, r in enumerate(rings):
        parent = None
        for j in range(i - 1, -1, -1):  # smallest containing ring first
            o = rings[j]
            if o["area"] <= r["area"]:
                continue
            if o["flat"].boundingBox().contains(r["flat"].boundingBox()) and \
                    o["flat"].contains(r["probe"]):
                parent = j
                break
        r["parent"] = parent
        r["depth"] = 0 if parent is None else rings[parent]["depth"] + 1
    curved = any(r["curve"].hasCurvedSegments() for r in rings)
    shells = {}
    order = []
    for i, r in enumerate(rings):
        if r["depth"] % 2 == 0:
            poly = QgsCurvePolygon() if curved else QgsPolygon()
            ring = r["curve"].clone()
            if curved and not isinstance(ring, QgsCompoundCurve):
                cc = QgsCompoundCurve()
                cc.addCurve(ring)
                ring = cc
            poly.setExteriorRing(ring)
            shells[i] = poly
            order.append(i)
    for i, r in enumerate(rings):
        if r["depth"] % 2 == 1:
            ring = r["curve"].clone()
            if curved and not isinstance(ring, QgsCompoundCurve):
                cc = QgsCompoundCurve()
                cc.addCurve(ring)
                ring = cc
            shells[r["parent"]].addInteriorRing(ring)
    polys = [shells[i] for i in order]
    if len(polys) == 1:
        g = QgsGeometry(polys[0])
    else:
        coll = QgsMultiSurface() if curved else QgsMultiPolygon()
        for p in polys:
            coll.addGeometry(p)
        g = QgsGeometry(coll)
    if not keep_curves and curved:
        g = QgsGeometry(g.constGet().segmentize(_rel_tol(g.constGet()), _max_difference()))
    return g


def _hatch_to_qgs(entity, keep_curves, tol):
    elev = 0.0
    try:
        elev = float(entity.dxf.elevation.z)
    except Exception:
        pass
    ocs = _entity_ocs(entity)
    want_z = bool(elev) or _ocs_tilted(ocs)
    curves = []
    for path in entity.paths:
        if int(getattr(path, "path_type_flags", 0)) & _PATH_TEXTBOX:
            continue
        c = _hatch_path_curve(path, ocs, elev, want_z, True, tol)
        if c is not None:
            curves.append(c)
    g = curves_to_polygon(curves, keep_curves=True)
    if g is not None and not keep_curves and g.constGet().hasCurvedSegments():
        g = QgsGeometry(g.constGet().segmentize(tol if tol > 0 else 0.01, _max_difference()))
    return g


def _face_polygon(pts, want_z):
    clean = []
    for p in pts:
        if not clean or not _same_xy(clean[-1], p):
            clean.append(p)
    if len(clean) > 1 and _same_xy(clean[0], clean[-1]):
        clean.pop()
    if len(clean) < 3:
        return None
    ring = QgsLineString([_qpt(p[0], p[1], p[2] if want_z else None) for p in clean + [clean[0]]])
    poly = QgsPolygon()
    poly.setExteriorRing(ring)
    return poly


def dxf_to_qgs(entity, keep_curves: bool = True, arc_tolerance: float = 0.01) -> Optional[QgsGeometry]:
    """ezdxf entity -> QgsGeometry (None when unsupported / degenerate; see ``last_error``).

    LINE, ARC, CIRCLE, ELLIPSE, LWPOLYLINE (bulges -> CircularString/CompoundCurve),
    POLYLINE 2D/3D/polyface/mesh, SPLINE (flattened), POINT, HATCH/MPOLYGON (all boundary
    paths, edge paths included -> polygon with holes), SOLID/TRACE/3DFACE, and insertion
    points for TEXT/MTEXT/INSERT/ATTDEF, LEADER vertices.
    """
    _set_error("")
    if entity is None:
        _set_error("Entité DXF manquante.")
        return None
    if _ezdxf() is None:
        return None
    from ezdxf.math import Vec3
    tol = arc_tolerance if arc_tolerance and arc_tolerance > 0 else 0.01
    t = entity.dxftype()
    try:
        if t == "POINT":
            p = entity.dxf.location
            return QgsGeometry(_qpt(p.x, p.y, p.z if p.z else None))
        if t == "LINE":
            s, e = entity.dxf.start, entity.dxf.end
            if _same_xy(s, e) and s.z == e.z:
                _set_error("LINE de longueur nulle.")
                return None
            want_z = bool(s.z or e.z)
            return QgsGeometry(QgsLineString([_qpt(s.x, s.y, s.z if want_z else None),
                                              _qpt(e.x, e.y, e.z if want_z else None)]))
        if t in ("ARC", "CIRCLE"):
            c = entity.dxf.center
            r = float(entity.dxf.radius)
            if r <= 0:
                _set_error("%s de rayon nul." % t)
                return None
            ocs = _entity_ocs(entity)
            if t == "CIRCLE":
                pts2 = _circle_points((c.x, c.y), r)
            else:
                pts2, _sw = _arc_points_ocs((c.x, c.y), r, entity.dxf.start_angle,
                                            entity.dxf.end_angle)
            want_z = bool(c.z) or _ocs_tilted(ocs)
            w = _wcs_points(ocs, pts2, c.z, want_z)
            cs = QgsCircularString()
            cs.setPoints([_qpt(*p) for p in w])
            return _finish_curve(cs, keep_curves, tol)
        if t == "LWPOLYLINE":
            raw = list(entity.get_points("xyb"))
            if not raw:
                return None
            pts = [(v[0], v[1]) for v in raw]
            bulges = [v[2] for v in raw]
            closed = bool(entity.closed)
            if closed and len(pts) > 2 and _same_xy(pts[0], pts[-1]):
                pts.pop()
                bulges.pop()
            elev = float(entity.dxf.elevation or 0.0)
            ocs = _entity_ocs(entity)
            want_z = bool(elev) or _ocs_tilted(ocs)
            curve = _polyline_curve(pts, bulges, closed, ocs, elev, keep_curves, tol, want_z)
            if curve is None:
                _set_error("LWPOLYLINE dégénérée.")
                return None
            return QgsGeometry(curve)
        if t == "POLYLINE":
            if entity.is_poly_face_mesh or entity.is_polygon_mesh:
                faces = [e for e in entity.virtual_entities() if e.dxftype() == "3DFACE"]
                parts = QgsMultiPolygon()
                for f in faces:
                    poly = _face_polygon([(v.x, v.y, v.z) for v in f.wcs_vertices()], True)
                    if poly is not None:
                        parts.addGeometry(poly)
                return QgsGeometry(parts) if parts.numGeometries() else None
            verts = [v for v in entity.vertices if not (v.dxf.flags & 16)]  # skip spline frame
            closed = bool(entity.is_closed)
            if entity.is_3d_polyline:
                pts = [(v.dxf.location.x, v.dxf.location.y, v.dxf.location.z) for v in verts]
                if closed and len(pts) > 2 and _same_xy(pts[0], pts[-1]) and pts[0][2] == pts[-1][2]:
                    pts.pop()
                clean = []
                for p in pts:
                    if not clean or clean[-1] != p:
                        clean.append(p)
                if closed and len(clean) > 2:
                    clean.append(clean[0])
                if len(clean) < 2:
                    return None
                return QgsGeometry(QgsLineString([QgsPoint(*p) for p in clean]))
            pts = [(v.dxf.location.x, v.dxf.location.y) for v in verts]
            bulges = [float(v.dxf.bulge or 0.0) for v in verts]
            if closed and len(pts) > 2 and _same_xy(pts[0], pts[-1]):
                pts.pop()
                bulges.pop()
            elev = float(entity.dxf.elevation.z) if entity.dxf.hasattr("elevation") else 0.0
            ocs = _entity_ocs(entity)
            want_z = bool(elev) or _ocs_tilted(ocs)
            curve = _polyline_curve(pts, bulges, closed, ocs, elev, keep_curves, tol, want_z)
            return QgsGeometry(curve) if curve is not None else None
        if t in ("ELLIPSE", "SPLINE"):
            pts = _flatten_points(entity, tol)
            closed = False
            if t == "ELLIPSE":
                sweep = (entity.dxf.end_param - entity.dxf.start_param) % (2 * math.pi)
                closed = sweep <= 1e-9
            else:
                closed = bool(entity.closed)
            ls = _linestring_wcs(pts, closed)
            return QgsGeometry(ls) if ls is not None else None
        if t in ("HATCH", "MPOLYGON"):
            g = _hatch_to_qgs(entity, keep_curves, tol)
            if g is None:
                _set_error("HATCH sans contour exploitable.")
            return g
        if t in ("SOLID", "TRACE", "3DFACE"):
            if t == "3DFACE":
                pts = [(v.x, v.y, v.z) for v in entity.wcs_vertices()]
                want_z = any(p[2] for p in pts)
            else:
                ocs = _entity_ocs(entity)
                raw = [entity.dxf.get(n) for n in ("vtx0", "vtx1", "vtx3", "vtx2")]
                raw = [v for v in raw if v is not None]
                elev = raw[0].z if raw else 0.0
                want_z = bool(elev) or _ocs_tilted(ocs)
                pts = _wcs_points(ocs, [(v.x, v.y) for v in raw], elev, want_z)
                pts = [(p[0], p[1], p[2] if p[2] is not None else 0.0) for p in pts]
            poly = _face_polygon(pts, want_z)
            return QgsGeometry(poly) if poly is not None else None
        if t in ("TEXT", "ATTDEF", "ATTRIB", "INSERT", "SHAPE"):
            ins = entity.dxf.insert
            ocs = _entity_ocs(entity)
            w = ocs.to_wcs(Vec3(ins)) if ocs is not None else Vec3(ins)
            return QgsGeometry(_qpt(w.x, w.y, w.z if w.z else None))
        if t == "MTEXT":
            ins = entity.dxf.insert
            return QgsGeometry(_qpt(ins.x, ins.y, ins.z if ins.z else None))
        if t == "LEADER":
            ls = _linestring_wcs([(v.x, v.y, v.z) for v in entity.vertices])
            return QgsGeometry(ls) if ls is not None else None
        _set_error("Type d'entité DXF non converti en géométrie : %s" % t)
        return None
    except Exception as exc:
        _set_error("Conversion de l'entité %s impossible : %s" % (t, exc))
        return None


# ---------------------------------------------------------------------------
# Topology cleaning / polygonize
# ---------------------------------------------------------------------------

def _linework(abstract, out: List[List[list]]):
    """Collect every linear component of a geometry as [[x, y, z|None], ...]."""
    if abstract is None:
        return
    if isinstance(abstract, QgsGeometryCollection):
        for i in range(abstract.numGeometries()):
            _linework(abstract.geometryN(i), out)
    elif isinstance(abstract, QgsCurvePolygon):
        for ring in _surface_rings(abstract):
            _linework(ring, out)
    elif isinstance(abstract, QgsCurve):
        c = abstract
        if c.hasCurvedSegments():
            c = _segmentize(c, _rel_tol(c))
        z3 = c.is3D()
        out.append([[c.xAt(i), c.yAt(i), c.zAt(i) if z3 else None] for i in range(c.numPoints())])


def _dedupe_consecutive(pts, eps):
    out = []
    for p in pts:
        if not out or abs(out[-1][0] - p[0]) > eps or abs(out[-1][1] - p[1]) > eps:
            out.append(p)
    return out


def _seg_closest(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 <= 0:
        return ax, ay, 0.0, math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / l2
    t = 0.0 if t < 0 else (1.0 if t > 1 else t)
    cx, cy = ax + t * dx, ay + t * dy
    return cx, cy, t, math.hypot(px - cx, py - cy)


def _decimals(p) -> int:
    """Number of decimals needed to write the point (0..10): typed CAD values score low."""
    for k in range(10):
        if all(abs(round(c, k) - c) <= 1e-9 * max(1.0, abs(c)) for c in p):
            return k
    return 10


def _rect(x, y, r):
    return QgsRectangle(x - r, y - r, x + r, y + r)


class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, i):
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def _new_memory_layer(kind: str, name: str, crs, fields=None) -> QgsVectorLayer:
    layer = QgsVectorLayer(kind, name, "memory")
    if crs is not None and crs.isValid():
        layer.setCrs(crs)
    if fields is not None and fields.count():
        layer.dataProvider().addAttributes(fields.toList())
        layer.updateFields()
    return layer


def clean_lines(layer: QgsVectorLayer, tolerance: float, in_place: bool = False
                ) -> Tuple[QgsVectorLayer, dict]:
    """Make CAD linework topologically clean.

    Steps: explode parts (curves linearised, polygon rings used as lines), drop zero-length
    lines, close near-closed rings (gap <= tolerance), snap endpoints together and onto
    nearby segments (QgsSpatialIndex), drop duplicate segments (reversed included), merge
    chains at degree-2 nodes when collinear or from the same feature, drop collinear
    interior vertices.  Returns (layer, stats); a new memory layer unless ``in_place``.
    """
    global last_stats
    _set_error("")
    stats = {"input_features": 0, "input_parts": 0, "snapped": 0, "closed": 0,
             "removed_zero": 0, "removed_dupes": 0, "merged": 0, "collinear_removed": 0,
             "output_features": 0, "polygons": 0}
    if layer is None or not layer.isValid():
        _set_error("Couche de lignes invalide.")
        return layer, stats
    tol = max(float(tolerance or 0.0), 0.0)
    eps = max(tol * 1e-6, 1e-12)
    quantum = max(tol * 1e-3, 1e-9)

    # ---- 1. collect ---------------------------------------------------------
    lines: List[dict] = []
    for f in layer.getFeatures():
        stats["input_features"] += 1
        g = f.geometry()
        if g is None or g.isNull() or g.isEmpty():
            continue
        parts: List[List[list]] = []
        _linework(g.constGet(), parts)
        for pts in parts:
            stats["input_parts"] += 1
            pts = _dedupe_consecutive(pts, 0.0)
            if len(pts) < 2:
                stats["removed_zero"] += 1
                continue
            lines.append({"pts": pts, "fid": f.id(), "attrs": f.attributes()})

    # ---- 2. close near-closed rings ------------------------------------------
    for ln in lines:
        pts = ln["pts"]
        if len(pts) >= 4 or (len(pts) == 3 and not _same_xy(pts[0], pts[2])):
            gap = math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1])
            if 0 < gap <= tol and len(_dedupe_consecutive(pts[:-1], eps)) >= 3:
                pts[-1] = [pts[0][0], pts[0][1], pts[-1][2]]
                stats["closed"] += 1

    def is_ring(ln):
        p = ln["pts"]
        return len(p) >= 4 and p[0][0] == p[-1][0] and p[0][1] == p[-1][1]

    # ---- 3. endpoint <-> endpoint snapping -----------------------------------
    if tol > 0 and lines:
        ends = []  # (line idx, 0|-1)
        for i, ln in enumerate(lines):
            if is_ring(ln):
                continue
            ends.append((i, 0))
            ends.append((i, -1))
        idx = QgsSpatialIndex()
        for k, (i, w) in enumerate(ends):
            p = lines[i]["pts"][w]
            idx.addFeature(k, _rect(p[0], p[1], 0.0))
        uf = _UF(len(ends))
        for k, (i, w) in enumerate(ends):
            p = lines[i]["pts"][w]
            for k2 in idx.intersects(_rect(p[0], p[1], tol)):
                if k2 <= k:
                    continue
                q = lines[ends[k2][0]]["pts"][ends[k2][1]]
                if math.hypot(p[0] - q[0], p[1] - q[1]) <= tol:
                    uf.union(k, k2)
        clusters: Dict[int, List[int]] = {}
        for k in range(len(ends)):
            clusters.setdefault(uf.find(k), []).append(k)
        dangling = set()
        for members in clusters.values():
            if len(members) == 1:
                dangling.add(members[0])
                continue
            # representative = most frequent exact coordinate (keeps existing nodes)
            freq: Dict[Tuple[float, float], int] = {}
            for k in members:
                p = lines[ends[k][0]]["pts"][ends[k][1]]
                freq[(p[0], p[1])] = freq.get((p[0], p[1]), 0) + 1
            # tie -> the "drafted" coordinate (fewest decimals), then first seen
            rep = max(freq.items(), key=lambda kv: (kv[1], -_decimals(kv[0])))[0]
            for k in members:
                p = lines[ends[k][0]]["pts"][ends[k][1]]
                if p[0] != rep[0] or p[1] != rep[1]:
                    p[0], p[1] = rep[0], rep[1]
                    stats["snapped"] += 1

        # ---- 4. dangling endpoint -> nearby segment (undershoot / overshoot) --
        seg_idx = QgsSpatialIndex()
        seg_ref = []
        for i, ln in enumerate(lines):
            pts = ln["pts"]
            for j in range(len(pts) - 1):
                a, b = pts[j], pts[j + 1]
                seg_idx.addFeature(len(seg_ref), QgsRectangle(min(a[0], b[0]), min(a[1], b[1]),
                                                              max(a[0], b[0]), max(a[1], b[1])))
                seg_ref.append((i, j))
        inserts: Dict[Tuple[int, int], List[Tuple[float, list]]] = {}
        for k in dangling:
            i, w = ends[k]
            pts = lines[i]["pts"]
            p = pts[w]
            own = 0 if w == 0 else len(pts) - 2
            best = None
            for s in seg_idx.intersects(_rect(p[0], p[1], tol)):
                li, sj = seg_ref[s]
                if li == i and sj == own:
                    continue
                a, b = lines[li]["pts"][sj], lines[li]["pts"][sj + 1]
                cx, cy, tpar, d = _seg_closest(p[0], p[1], a[0], a[1], b[0], b[1])
                if d <= tol and (best is None or d < best[0]):
                    best = (d, li, sj, cx, cy, tpar)
            if best is None or best[0] <= 0.0:
                continue
            d, li, sj, cx, cy, tpar = best
            p[0], p[1] = cx, cy
            stats["snapped"] += 1
            if 0.0 < tpar < 1.0:
                inserts.setdefault((li, sj), []).append((tpar, [cx, cy, p[2]]))
        # insert the new nodes into the target segments (back to front)
        by_line: Dict[int, List[Tuple[int, List[Tuple[float, list]]]]] = {}
        for (li, sj), items in inserts.items():
            by_line.setdefault(li, []).append((sj, items))
        for li, segs in by_line.items():
            pts = lines[li]["pts"]
            for sj, items in sorted(segs, key=lambda x: -x[0]):
                items.sort(key=lambda x: x[0])
                a, b = pts[sj], pts[sj + 1]
                new = []
                for tpar, q in items:
                    za = a[2] if a[2] is not None else None
                    zb = b[2] if b[2] is not None else None
                    q[2] = za + (zb - za) * tpar if za is not None and zb is not None else za
                    new.append(q)
                pts[sj + 1:sj + 1] = new

    # ---- 5. zero-length after snapping ---------------------------------------
    kept = []
    for ln in lines:
        ln["pts"] = _dedupe_consecutive(ln["pts"], 0.0)
        if len(ln["pts"]) < 2:
            stats["removed_zero"] += 1
        else:
            kept.append(ln)
    lines = kept

    # ---- 6. duplicate segments (reversed included) ---------------------------
    def qkey(p):
        return (round(p[0] / quantum), round(p[1] / quantum))

    seen = set()
    runs: List[dict] = []
    for ln in lines:
        pts = ln["pts"]
        cur: List[list] = []
        for j in range(len(pts) - 1):
            a, b = pts[j], pts[j + 1]
            ka, kb = qkey(a), qkey(b)
            if ka == kb:
                stats["removed_zero"] += 1
                key = None
            else:
                key = (ka, kb) if ka < kb else (kb, ka)
            if key is None or key in seen:
                if key is not None:
                    stats["removed_dupes"] += 1
                if len(cur) >= 2:
                    runs.append({"pts": cur, "fid": ln["fid"], "attrs": ln["attrs"]})
                cur = []
                continue
            seen.add(key)
            if not cur:
                cur = [a]
            cur.append(b)
        if len(cur) >= 2:
            runs.append({"pts": cur, "fid": ln["fid"], "attrs": ln["attrs"]})

    # ---- 7. merge chains at degree-2 nodes -----------------------------------
    def direction(pts, at_start):
        if at_start:
            a, b = pts[0], pts[1]
        else:
            a, b = pts[-1], pts[-2]
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy) or 1.0
        return dx / n, dy / n

    node_runs: Dict[Tuple[int, int], List[Tuple[int, bool]]] = {}
    for r_i, r in enumerate(runs):
        node_runs.setdefault(qkey(r["pts"][0]), []).append((r_i, True))
        node_runs.setdefault(qkey(r["pts"][-1]), []).append((r_i, False))
    alive = [True] * len(runs)
    changed = True
    while changed:
        changed = False
        for node, members in list(node_runs.items()):
            members = [(ri, st) for ri, st in members if alive[ri]]
            node_runs[node] = members
            if len(members) != 2:
                continue
            (r1, s1), (r2, s2) = members
            if r1 == r2:
                continue  # closed loop through this node
            p1, p2 = runs[r1]["pts"], runs[r2]["pts"]
            d1 = direction(p1, s1)
            d2 = direction(p2, s2)
            collinear = (d1[0] * d2[0] + d1[1] * d2[1]) <= -math.cos(math.radians(0.5))
            if not (collinear or runs[r1]["fid"] == runs[r2]["fid"]):
                continue
            # orient: p1 ends at node, p2 starts at node
            a = p1 if not s1 else list(reversed(p1))
            b = p2 if s2 else list(reversed(p2))
            merged_pts = a + b[1:]
            keep = r1 if len(p1) >= len(p2) else r2
            other = r2 if keep == r1 else r1
            runs[keep] = {"pts": merged_pts, "fid": runs[keep]["fid"], "attrs": runs[keep]["attrs"]}
            alive[other] = False
            node_runs[node] = []
            # re-register the far ends of the merged run
            for n_key in (qkey(merged_pts[0]), qkey(merged_pts[-1])):
                lst = [(ri, st) for ri, st in node_runs.get(n_key, []) if ri not in (r1, r2)]
                node_runs[n_key] = lst
            node_runs.setdefault(qkey(merged_pts[0]), []).append((keep, True))
            node_runs.setdefault(qkey(merged_pts[-1]), []).append((keep, False))
            stats["merged"] += 1
            changed = True
    runs = [r for r_i, r in enumerate(runs) if alive[r_i]]

    # ---- 8. drop exactly collinear interior vertices -------------------------
    for r in runs:
        pts = r["pts"]
        out = [pts[0]]
        for j in range(1, len(pts) - 1):
            a, m, b = out[-1], pts[j], pts[j + 1]
            cross = (m[0] - a[0]) * (b[1] - a[1]) - (m[1] - a[1]) * (b[0] - a[0])
            lab = math.hypot(b[0] - a[0], b[1] - a[1])
            dot = (m[0] - a[0]) * (b[0] - a[0]) + (m[1] - a[1]) * (b[1] - a[1])
            if lab > 0 and abs(cross) / lab <= eps and 0 < dot < lab * lab:
                stats["collinear_removed"] += 1
                continue
            out.append(m)
        out.append(pts[-1])
        r["pts"] = out

    # ---- 9. output -----------------------------------------------------------
    has_z = bool(wkb_has_z(layer.wkbType())) if wkb_has_z else False

    def to_geom(pts):
        if has_z:
            return QgsGeometry(QgsLineString([QgsPoint(p[0], p[1], p[2] if p[2] is not None else 0.0)
                                              for p in pts]))
        return QgsGeometry(QgsLineString([QgsPoint(p[0], p[1]) for p in pts]))

    feats = []
    if in_place:
        target = layer
        is_line = True
        if geometry_type is not None:
            is_line = layer.geometryType() == geometry_type("Line")
        if not is_line:
            _set_error("Nettoyage sur place : la couche doit être une couche de lignes.")
            return layer, stats
        multi = bool(wkb_is_multi(layer.wkbType())) if wkb_is_multi else False
        for r in runs:
            f = QgsFeature(layer.fields())
            g = to_geom(r["pts"])
            if multi:
                g.convertToMultiType()
            f.setGeometry(g)
            f.setAttributes(list(r["attrs"]))
            feats.append(f)
        was_editing = layer.isEditable()
        if not was_editing:
            layer.startEditing()
        layer.beginEditCommand("Nettoyage des lignes CAO")
        try:
            pk = layer.dataProvider().pkAttributeIndexes() if layer.dataProvider() else []
            for f in feats:
                for i in pk:
                    f.setAttribute(i, None)
            layer.deleteFeatures([f.id() for f in layer.getFeatures()])
            layer.addFeatures(feats)
            layer.endEditCommand()
        except Exception as exc:
            layer.destroyEditCommand()
            _set_error("Nettoyage sur place impossible : %s" % exc)
            return layer, stats
        if not was_editing:
            layer.commitChanges()
    else:
        kind = "LineStringZ" if has_z else "LineString"
        target = _new_memory_layer(kind, (layer.name() or "lignes") + " (nettoyé)", layer.crs(),
                                   layer.fields())
        for r in runs:
            f = QgsFeature(target.fields())
            f.setGeometry(to_geom(r["pts"]))
            f.setAttributes(list(r["attrs"]))
            feats.append(f)
        target.dataProvider().addFeatures(feats)
        target.updateExtents()
    stats["output_features"] = len(feats)
    last_stats = dict(stats)
    return target, stats


def polygonize(lines_layer: QgsVectorLayer, tolerance: float) -> QgsVectorLayer:
    """Build GIS polygons (e.g. parcels) from CAD linework: clean_lines(tolerance), node the
    linework (unary union) and polygonize with GEOS. Holes are respected (an inner ring
    yields a hole in the outer face plus its own polygon). Stats -> ``last_stats`` and the
    layer custom property ``cad_suite/polygonize_stats``."""
    global last_stats
    import json
    _set_error("")
    cleaned, stats = clean_lines(lines_layer, tolerance, in_place=False)
    crs = lines_layer.crs() if lines_layer is not None else None
    fields = None
    if make_field is not None:
        from qgis.core import QgsFields
        fields = QgsFields()
        fields.append(make_field("poly_id", "int"))
        fields.append(make_field("surface", "double", 20, 4))
        fields.append(make_field("perimetre", "double", 20, 4))
        fields.append(make_field("nb_trous", "int"))
    base = lines_layer.name() if lines_layer is not None else "lignes"
    out = _new_memory_layer("Polygon", base + " (polygones)", crs, fields)
    if cleaned is None or not cleaned.isValid():
        return out
    geoms = []
    for f in cleaned.getFeatures():
        g = QgsGeometry(f.geometry())
        if g.constGet().is3D():
            a = g.get()
            a.dropZValue()
        geoms.append(g)
    polys = []
    if geoms:
        noded = QgsGeometry.unaryUnion(geoms)
        if noded is not None and not noded.isEmpty():
            res = QgsGeometry.polygonize([noded])
            if res is not None and not res.isEmpty():
                for part in _iter_parts(res.constGet()):
                    if isinstance(part, QgsCurvePolygon):
                        pg = QgsGeometry(part.clone())
                        if pg.area() > 0:
                            polys.append(pg)
        if not polys and geoms:
            _set_error("Aucun polygone fermé n'a pu être construit à partir des lignes.")
    feats = []
    for n, pg in enumerate(polys, 1):
        f = QgsFeature(out.fields())
        f.setGeometry(pg)
        if out.fields().count() >= 4:
            f.setAttributes([n, pg.area(), pg.length(), pg.constGet().numInteriorRings()])
        feats.append(f)
    out.dataProvider().addFeatures(feats)
    out.updateExtents()
    stats["polygons"] = len(feats)
    out.setCustomProperty("cad_suite/polygonize_stats", json.dumps(stats))
    last_stats = dict(stats)
    return out
