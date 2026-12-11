# -*- coding: utf-8 -*-
"""
Core CAD Engine for QGIS CAD Suite.
Encapsulates primitive generation, topological transformations and AutoCAD-like modifications:
Lines, Polylines, Circles, Arcs, Rectangles, Fillets, Chamfers, Offsets, Trims, Extends, Mirrors,
Rotations, Scalings, and Arrays.
"""

import math
from typing import List, Optional, Tuple, Union
from qgis.core import (
    QgsGeometry,
    QgsPointXY,
    QgsPoint,
    QgsCircularString,
    QgsMessageLog,
    QgsWkbTypes,
    Qgis,
)

from .geometry_utils import GeometryUtils


class CadEngine:
    """
    High-level CAD geometric engine bridging AutoCAD vector operations
    with QGIS geometry representations (QgsGeometry / QgsCurve).
    """

    LOG_TAG = "QGIS CAD Suite :: CadEngine"

    def __init__(self):
        """Initialize the CAD Engine."""
        self._last_error = None

    @property
    def last_error(self) -> Optional[str]:
        """Return the last logged engine error message."""
        return self._last_error

    def _log_info(self, message: str):
        QgsMessageLog.logMessage(message, self.LOG_TAG, Qgis.Info)

    def _log_warning(self, message: str):
        self._last_error = message
        QgsMessageLog.logMessage(message, self.LOG_TAG, Qgis.Warning)

    # -------------------------------------------------------------------------
    # 1. Primitives Creation
    # -------------------------------------------------------------------------

    def create_line(self, p1: QgsPointXY, p2: QgsPointXY) -> QgsGeometry:
        """
        Create a 2D line segment between p1 and p2.
        Equivalent to AutoCAD 'LINE' command segment.
        """
        return QgsGeometry.fromPolylineXY([p1, p2])

    def create_polyline(self, points: List[QgsPointXY], closed: bool = False) -> QgsGeometry:
        """
        Create a 2D polyline or closed polygon from a list of vertices.
        Equivalent to AutoCAD 'PLINE' command.
        """
        if len(points) < 2:
            self._log_warning("Polyline requires at least 2 vertices.")
            return QgsGeometry()

        pts = list(points)
        if closed and (pts[0] != pts[-1]):
            pts.append(pts[0])

        return QgsGeometry.fromPolylineXY(pts)

    def create_circle(
        self, center: QgsPointXY, radius_or_point: Union[float, QgsPointXY], segments: int = 72
    ) -> QgsGeometry:
        """
        Create a circular polygon or boundary.
        Supports center-radius or center-perimeter point.
        """
        if isinstance(radius_or_point, QgsPointXY):
            radius = GeometryUtils.distance(center, radius_or_point)
        else:
            radius = float(radius_or_point)

        if radius <= 0:
            self._log_warning(f"Invalid circle radius: {radius}")
            return QgsGeometry()

        pts = []
        for i in range(segments):
            angle = (2.0 * math.pi * i) / segments
            x = center.x() + radius * math.cos(angle)
            y = center.y() + radius * math.sin(angle)
            pts.append(QgsPointXY(x, y))
        pts.append(pts[0])  # Close ring

        # Return as polyline ring representation standard for CAD curve drafting
        return QgsGeometry.fromPolylineXY(pts)

    def create_arc_3_points(self, p1: QgsPointXY, p2: QgsPointXY, p3: QgsPointXY) -> QgsGeometry:
        """
        Create a true circular arc from 3 points (start, intermediate point on arc, end).
        Equivalent to AutoCAD 'ARC' 3-point mode.
        """
        if GeometryUtils.circumcenter(p1, p2, p3) is None:
            self._log_warning("Arc: the three points are collinear; creating a straight segment.")
            return QgsGeometry.fromPolylineXY([p1, p3])
        arc = QgsCircularString()
        arc.setPoints([QgsPoint(p1), QgsPoint(p2), QgsPoint(p3)])
        return QgsGeometry(arc)

    def create_rectangle(self, p1: QgsPointXY, p2: QgsPointXY) -> QgsGeometry:
        """
        Create an axis-aligned rectangle from two diagonally opposite corners.
        Equivalent to AutoCAD 'RECTANG' command.
        """
        pts = [
            p1,
            QgsPointXY(p2.x(), p1.y()),
            p2,
            QgsPointXY(p1.x(), p2.y()),
            p1
        ]
        return QgsGeometry.fromPolylineXY(pts)

    # -------------------------------------------------------------------------
    # 2. Geometric Transformations (AutoCAD-like editing)
    # -------------------------------------------------------------------------

    # ---- small helpers ------------------------------------------------------

    @staticmethod
    def _straight(geometry: QgsGeometry) -> QgsGeometry:
        """Return a copy with curved segments replaced by straight ones."""
        g = QgsGeometry(geometry)
        try:
            if QgsWkbTypes.isCurvedType(g.wkbType()):
                g.convertToStraightSegment()   # in place
        except Exception:
            pass
        return g

    @staticmethod
    def _line_kind(geometry: QgsGeometry) -> bool:
        return geometry is not None and not geometry.isNull() and geometry.type() == Qgis.GeometryType.Line

    @classmethod
    def _polyline_of(cls, geometry: QgsGeometry) -> List[QgsPointXY]:
        """Vertices of a single-part line geometry ([] for anything else / multi-part)."""
        if not cls._line_kind(geometry) or geometry.isEmpty():
            return []
        g = cls._straight(geometry)
        if g.isMultipart():
            parts = g.asMultiPolyline()
            return list(parts[0]) if len(parts) == 1 else []
        return list(g.asPolyline())

    @staticmethod
    def _points_of(geometry: QgsGeometry) -> List[QgsPointXY]:
        """All point locations of an intersection result (points, or line-part end points)."""
        out: List[QgsPointXY] = []
        if geometry is None or geometry.isNull() or geometry.isEmpty():
            return out
        for part in geometry.asGeometryCollection():
            if part.type() == Qgis.GeometryType.Point:
                if part.isMultipart():
                    out.extend(part.asMultiPoint())
                else:
                    out.append(part.asPoint())
            elif part.type() == Qgis.GeometryType.Line:
                lines = part.asMultiPolyline() if part.isMultipart() else [part.asPolyline()]
                for pl in lines:
                    if pl:
                        out.append(pl[0])
                        out.append(pl[-1])
        return out

    @staticmethod
    def _as_boundary(geometry: QgsGeometry) -> QgsGeometry:
        """Polygons act as their boundary lines when used as cutting / extension edges."""
        if geometry is not None and not geometry.isNull() and geometry.type() == Qgis.GeometryType.Polygon:
            b = geometry.convertToType(Qgis.GeometryType.Line, True)
            if b is not None and not b.isNull():
                return b
        return geometry

    @staticmethod
    def _map_vertices(geometry: QgsGeometry, fn) -> QgsGeometry:
        """Apply fn(x, y) -> (x, y) to every vertex of any geometry, preserving type, Z and M."""
        g = QgsGeometry(geometry)
        verts = list(g.vertices())
        for idx, v in enumerate(verts):
            nx, ny = fn(v.x(), v.y())
            g.moveVertex(QgsPoint(nx, ny, v.z(), v.m()), idx)
        return g

    def offset(
        self, geometry: QgsGeometry, distance: float, side_point: Optional[QgsPointXY] = None
    ) -> QgsGeometry:
        """
        Parallel offset of a curve or polyline (or inward/outward offset of a polygon)
        by specified distance. side_point selects the side. Equivalent to 'OFFSET'.
        """
        if geometry is None or geometry.isNull() or geometry.isEmpty():
            return QgsGeometry()

        dist = abs(distance)
        if dist <= 0.0:
            return QgsGeometry()

        if geometry.type() == Qgis.GeometryType.Polygon:
            inside = side_point is not None and geometry.contains(QgsGeometry.fromPointXY(side_point))
            res = self._buffer_mitre(geometry, -dist if inside else dist)
            return res if res is not None else QgsGeometry()

        if geometry.type() != Qgis.GeometryType.Line:
            self._log_warning("Offset: points cannot be offset.")
            return QgsGeometry()

        base = self._straight(geometry)
        join = getattr(getattr(Qgis, "JoinStyle", None), "Miter", None)
        if join is None:
            join = getattr(QgsGeometry, "JoinStyleMiter", 2)
        offset_pos = base.offsetCurve(dist, 8, join, 5.0)
        offset_neg = base.offsetCurve(-dist, 8, join, 5.0)

        pos_ok = offset_pos is not None and not offset_pos.isNull() and not offset_pos.isEmpty()
        neg_ok = offset_neg is not None and not offset_neg.isNull() and not offset_neg.isEmpty()
        if not pos_ok and not neg_ok:
            return QgsGeometry()
        if side_point is None or not neg_ok:
            return offset_pos if pos_ok else offset_neg
        if not pos_ok:
            return offset_neg

        # Choose the offset closest to the side selection point
        pg = QgsGeometry.fromPointXY(side_point)
        return offset_pos if offset_pos.distance(pg) <= offset_neg.distance(pg) else offset_neg

    @staticmethod
    def _buffer_mitre(geometry: QgsGeometry, distance: float) -> Optional[QgsGeometry]:
        try:
            cap = getattr(getattr(Qgis, "EndCapStyle", None), "Flat", None)
            join = getattr(getattr(Qgis, "JoinStyle", None), "Miter", None)
            if cap is None or join is None:
                cap = getattr(QgsGeometry, "CapFlat", 2)
                join = getattr(QgsGeometry, "JoinStyleMiter", 2)
            res = geometry.buffer(distance, 8, cap, join, 5.0)
        except Exception:
            res = geometry.buffer(distance, 8)
        if res is None or res.isNull() or res.isEmpty():
            return None
        return res

    # ---- corner operations (FILLET / CHAMFER) --------------------------------

    def _corner_side(self, verts, pick, corner):
        """
        For polyline `verts`, find the segment nearest to `pick` and decide which side of the
        corner is kept. Returns dict(k, keep_end, u, avail) or None.
        """
        if len(verts) < 2:
            return None
        if pick is None:
            pick = verts[-1]
        best_k, best_d = None, None
        for k in range(len(verts) - 1):
            if GeometryUtils.distance(verts[k], verts[k + 1]) == 0.0:
                continue
            proj, _ = GeometryUtils.project_point_on_segment(pick, verts[k], verts[k + 1])
            d = GeometryUtils.distance(proj, pick)
            if best_d is None or d < best_d:
                best_k, best_d = k, d
        if best_k is None:
            return None
        a, b = verts[best_k], verts[best_k + 1]
        dx, dy = b.x() - a.x(), b.y() - a.y()
        length = math.hypot(dx, dy)
        ux, uy = dx / length, dy / length
        tc = (corner.x() - a.x()) * ux + (corner.y() - a.y()) * uy      # corner position along a->b
        tp = (pick.x() - a.x()) * ux + (pick.y() - a.y()) * uy          # pick position along a->b
        keep_end = tp >= tc
        sgn = 1.0 if keep_end else -1.0
        u = (sgn * ux, sgn * uy)
        kept_pt = b if keep_end else a
        avail = (kept_pt.x() - corner.x()) * u[0] + (kept_pt.y() - corner.y()) * u[1]
        return {"k": best_k, "keep_end": keep_end, "u": u, "avail": avail}

    @staticmethod
    def _cut_to(verts, info, new_pt):
        """Polyline vertices with the corner side of the picked segment replaced by new_pt."""
        k = info["k"]
        if info["keep_end"]:
            return [new_pt] + list(verts[k + 1:])
        return list(verts[:k + 1]) + [new_pt]

    @staticmethod
    def _arc_points(center, radius, a_start, a_end):
        """Arc polyline from a_start to a_end following the SHORT way round (< 180 degrees)."""
        delta = (a_end - a_start + math.pi) % (2.0 * math.pi) - math.pi
        steps = max(4, int(math.ceil(abs(delta) / math.radians(5.0))))
        return [
            QgsPointXY(
                center.x() + radius * math.cos(a_start + delta * i / steps),
                center.y() + radius * math.sin(a_start + delta * i / steps),
            )
            for i in range(steps + 1)
        ]

    def _corner_setup(self, geom1, geom2, pick1, pick2, same_feature):
        """Common analysis for FILLET / CHAMFER. Returns a dict or None (error logged)."""
        v1 = self._polyline_of(geom1)
        v2 = self._polyline_of(geom2)
        if len(v1) < 2 or len(v2) < 2:
            self._log_warning("Corner: both objects must be single-part lines or polylines.")
            return None

        if same_feature:
            # corner between two ADJACENT segments of one polyline
            p = pick1 or v1[0]
            q = pick2 or v1[-1]

            def nearest_seg(pt):
                best, bd = None, None
                for k in range(len(v1) - 1):
                    proj, _ = GeometryUtils.project_point_on_segment(pt, v1[k], v1[k + 1])
                    d = GeometryUtils.distance(proj, pt)
                    if bd is None or d < bd:
                        best, bd = k, d
                return best

            ka, kb = nearest_seg(p), nearest_seg(q)
            if ka is None or kb is None or ka == kb:
                self._log_warning("Corner: pick two different segments of the polyline.")
                return None
            if ka > kb:
                ka, kb = kb, ka
            is_closed = len(v1) >= 4 and GeometryUtils.distance(v1[0], v1[-1]) <= 1e-9
            if kb == ka + 1:
                corner = v1[kb]
                return {
                    "same": True, "closing": False, "v1": v1, "ka": ka, "kb": kb, "corner": corner,
                    "p1": v1[ka], "p2": v1[kb + 1],
                    "avail1": GeometryUtils.distance(corner, v1[ka]),
                    "avail2": GeometryUtils.distance(corner, v1[kb + 1]),
                }
            if is_closed and ka == 0 and kb == len(v1) - 2:
                corner = v1[0]
                return {
                    "same": True, "closing": True, "v1": v1, "ka": ka, "kb": kb, "corner": corner,
                    "p1": v1[kb], "p2": v1[1],
                    "avail1": GeometryUtils.distance(corner, v1[kb]),
                    "avail2": GeometryUtils.distance(corner, v1[1]),
                }
            self._log_warning("Corner: the two segments are not adjacent.")
            return None

        # two different objects: corner = intersection of the two picked segments' supporting lines
        def nearest_segment(verts, pick):
            pick = pick or verts[-1]
            best, bd = None, None
            for k in range(len(verts) - 1):
                if GeometryUtils.distance(verts[k], verts[k + 1]) == 0.0:
                    continue
                proj, _ = GeometryUtils.project_point_on_segment(pick, verts[k], verts[k + 1])
                d = GeometryUtils.distance(proj, pick)
                if bd is None or d < bd:
                    best, bd = k, d
            return best

        k1, k2 = nearest_segment(v1, pick1), nearest_segment(v2, pick2)
        if k1 is None or k2 is None:
            self._log_warning("Corner: degenerate segments.")
            return None
        corner = GeometryUtils.intersect_infinite_lines(v1[k1], v1[k1 + 1], v2[k2], v2[k2 + 1])
        if corner is None:
            self._log_warning("Corner: the selected objects are parallel.")
            return None
        s1 = self._corner_side(v1, pick1, corner)
        s2 = self._corner_side(v2, pick2, corner)
        if s1 is None or s2 is None:
            self._log_warning("Corner: could not resolve the picked sides.")
            return None
        return {
            "same": False, "v1": v1, "v2": v2, "corner": corner, "s1": s1, "s2": s2,
            "p1": QgsPointXY(corner.x() + s1["u"][0], corner.y() + s1["u"][1]),
            "p2": QgsPointXY(corner.x() + s2["u"][0], corner.y() + s2["u"][1]),
            "avail1": s1["avail"], "avail2": s2["avail"],
        }

    def _corner_result(self, setup, t1, t2, middle):
        """Build resulting geometries. middle = list of vertices between t1 and t2 (arc / chamfer)."""
        if setup["same"]:
            v = setup["v1"]
            ka, kb = setup["ka"], setup["kb"]
            if setup.get("closing"):
                pts = [t2] + list(v[1:kb + 1]) + [t1] + list(middle) + [t2]
            else:
                pts = list(v[:ka + 1]) + [t1] + list(middle) + [t2] + list(v[kb + 1:])
            # remove consecutive duplicate / near-duplicate vertices (floating-point tolerance)
            clean = [pts[0]]
            for p in pts[1:]:
                if GeometryUtils.distance(p, clean[-1]) > 1e-9:
                    clean.append(p)
            if setup.get("closing") and len(clean) >= 2 and GeometryUtils.distance(clean[0], clean[-1]) > 1e-9:
                clean.append(clean[0])
            return {"geom1": QgsGeometry.fromPolylineXY(clean), "geom2": None, "extra": None}
        n1 = self._cut_to(setup["v1"], setup["s1"], t1)
        n2 = self._cut_to(setup["v2"], setup["s2"], t2)
        extra = QgsGeometry.fromPolylineXY(list(middle)) if len(middle) >= 2 else None
        return {
            "geom1": QgsGeometry.fromPolylineXY(n1),
            "geom2": QgsGeometry.fromPolylineXY(n2),
            "extra": extra,
        }

    def fillet_lines(
        self, geom1, geom2, radius, pick1=None, pick2=None, same_feature=False
    ) -> Optional[dict]:
        """
        FILLET two lines (or two adjacent segments of one polyline).
        Returns {"geom1", "geom2", "extra"}: trimmed/extended geometries plus the arc polyline
        ("extra", None for radius 0 or same-feature polylines where the arc is integrated).
        Returns None (with last_error set) when the fillet cannot be built.
        """
        if radius is None or radius < 0:
            self._log_warning("Fillet radius must be >= 0.")
            return None
        setup = self._corner_setup(geom1, geom2, pick1, pick2, same_feature)
        if setup is None:
            return None
        corner = setup["corner"]

        if radius == 0:
            res = self._corner_result(setup, corner, corner, [])
            res["extra"] = None
            return res

        arc = GeometryUtils.compute_fillet_arc(setup["p1"], corner, setup["p2"], radius)
        if arc is None:
            self._log_warning("Fillet: lines are collinear or radius invalid.")
            return None
        center, t1, t2, a0, a1 = arc
        tan_d = GeometryUtils.distance(corner, t1)
        if tan_d > setup["avail1"] + 1e-9 * (1.0 + tan_d) or tan_d > setup["avail2"] + 1e-9 * (1.0 + tan_d):
            self._log_warning("Fillet: radius too large for the selected segments.")
            return None
        arc_pts = self._arc_points(center, radius, a0, a1)
        res = self._corner_result(setup, t1, t2, arc_pts)
        if setup["same"]:
            res["extra"] = None
        return res

    def chamfer_lines(
        self, geom1, geom2, dist1, dist2, pick1=None, pick2=None, same_feature=False
    ) -> Optional[dict]:
        """CHAMFER two lines (see fillet_lines). 'extra' is the chamfer segment."""
        if dist1 is None or dist2 is None or dist1 < 0 or dist2 < 0:
            self._log_warning("Chamfer distances must be >= 0.")
            return None
        setup = self._corner_setup(geom1, geom2, pick1, pick2, same_feature)
        if setup is None:
            return None
        corner = setup["corner"]
        if dist1 > setup["avail1"] + 1e-9 * (1.0 + dist1) or dist2 > setup["avail2"] + 1e-9 * (1.0 + dist2):
            self._log_warning("Chamfer: distance too large for the selected segments.")
            return None
        d1 = GeometryUtils.distance(corner, setup["p1"]) or 1.0
        d2 = GeometryUtils.distance(corner, setup["p2"]) or 1.0
        c1 = QgsPointXY(corner.x() + (setup["p1"].x() - corner.x()) / d1 * dist1,
                        corner.y() + (setup["p1"].y() - corner.y()) / d1 * dist1)
        c2 = QgsPointXY(corner.x() + (setup["p2"].x() - corner.x()) / d2 * dist2,
                        corner.y() + (setup["p2"].y() - corner.y()) / d2 * dist2)
        res = self._corner_result(setup, c1, c2, [])
        if not setup["same"] and GeometryUtils.distance(c1, c2) > 0.0:
            res["extra"] = QgsGeometry.fromPolylineXY([c1, c2])
        else:
            res["extra"] = None
        return res

    def fillet(
        self,
        geom1: QgsGeometry,
        geom2: QgsGeometry,
        radius: float,
        pick1: Optional[QgsPointXY] = None,
        pick2: Optional[QgsPointXY] = None
    ) -> Tuple[QgsGeometry, Optional[QgsGeometry]]:
        """
        Backward compatible wrapper: returns (fillet_arc_geom, modified_lines_geom).
        The arc is empty when radius is 0 or the fillet cannot be computed.
        """
        res = self.fillet_lines(geom1, geom2, radius, pick1, pick2)
        if res is None:
            return QgsGeometry(), None
        return (res["extra"] or QgsGeometry()), res["geom1"]

    def chamfer(
        self, geom1: QgsGeometry, geom2: QgsGeometry, dist1: float, dist2: float,
        pick1: Optional[QgsPointXY] = None, pick2: Optional[QgsPointXY] = None
    ) -> QgsGeometry:
        """Backward compatible wrapper: returns the chamfer segment geometry (empty on failure)."""
        res = self.chamfer_lines(geom1, geom2, dist1, dist2, pick1, pick2)
        if res is None:
            return QgsGeometry()
        return res["extra"] or QgsGeometry()

    # ---- TRIM / EXTEND --------------------------------------------------------

    def trim(
        self, target_geom: QgsGeometry, cutting_geom: QgsGeometry, pick_point: QgsPointXY
    ) -> Optional[QgsGeometry]:
        """
        Remove the portion of target_geom (line) lying between the two cutting-edge crossings
        that surround pick_point (or from the nearest crossing to the line end).
        Returns the remaining geometry (possibly multipart), an EMPTY geometry if nothing is
        left, or None if there is nothing to trim. Equivalent to AutoCAD 'TRIM'.
        """
        if not self._line_kind(target_geom) or target_geom.isEmpty():
            self._log_warning("Trim: the target must be a line.")
            return None
        target = self._straight(target_geom)
        other_parts: List[QgsGeometry] = []
        if target.isMultipart():
            parts = list(target.asGeometryCollection())
            if not parts:
                return None
            pg = QgsGeometry.fromPointXY(pick_point)
            best_idx = min(range(len(parts)), key=lambda idx: parts[idx].distance(pg))
            other_parts = [p for idx, p in enumerate(parts) if idx != best_idx]
            target = parts[best_idx]
        cutter = self._as_boundary(cutting_geom)
        if cutter is None or cutter.isNull() or cutter.isEmpty() or not target.intersects(cutter):
            self._log_warning("Trim: Target and cutting geometries do not intersect.")
            return None

        total = target.length()
        pts = self._points_of(target.intersection(cutter))
        locs = sorted({round(target.lineLocatePoint(QgsGeometry.fromPointXY(p)), 14) for p in pts})
        eps = 1e-9 * max(total, 1e-12)
        locs = [d for d in locs if d > eps and d < total - eps]
        if not locs:
            self._log_warning("Trim: no crossing inside the object (only touches at its ends).")
            return None

        d_pick = target.lineLocatePoint(QgsGeometry.fromPointXY(pick_point))
        lo = max([d for d in locs if d <= d_pick], default=0.0)
        hi = min([d for d in locs if d > d_pick], default=total)

        kept = []
        verts = self._polyline_of(target)
        if lo > eps:
            kept.append(self._substring(verts, 0.0, lo))
        if hi < total - eps:
            kept.append(self._substring(verts, hi, total))
        kept = [k for k in kept if k is not None and not k.isNull() and not k.isEmpty()]
        all_kept = other_parts + kept
        if not all_kept:
            return QgsGeometry()
        if len(all_kept) == 1:
            return all_kept[0]
        return QgsGeometry.collectGeometry(all_kept)

    @staticmethod
    def _substring(verts, d0: float, d1: float) -> QgsGeometry:
        """Part of the polyline between curvilinear abscissae d0 and d1."""
        out: List[QgsPointXY] = []
        acc = 0.0
        for i in range(len(verts) - 1):
            a, b = verts[i], verts[i + 1]
            seg = GeometryUtils.distance(a, b)
            if seg == 0.0:
                continue
            s0, s1 = acc, acc + seg
            lo, hi = max(d0, s0), min(d1, s1)
            if hi > lo:
                t0, t1 = (lo - s0) / seg, (hi - s0) / seg
                pa = QgsPointXY(a.x() + (b.x() - a.x()) * t0, a.y() + (b.y() - a.y()) * t0)
                pb = QgsPointXY(a.x() + (b.x() - a.x()) * t1, a.y() + (b.y() - a.y()) * t1)
                if not out or GeometryUtils.distance(out[-1], pa) > 0.0:
                    out.append(pa)
                out.append(pb)
            acc = s1
        if len(out) < 2:
            return QgsGeometry()
        return QgsGeometry.fromPolylineXY(out)

    def extend(
        self, target_geom: QgsGeometry, boundary_geom: QgsGeometry, pick_point: QgsPointXY
    ) -> Optional[QgsGeometry]:
        """
        Extend the end of target_geom nearest to pick_point along its last segment until it
        reaches boundary_geom. Returns the new geometry, or None if no boundary is hit.
        Equivalent to AutoCAD 'EXTEND'.
        """
        pts = self._polyline_of(target_geom)
        if len(pts) < 2:
            self._log_warning("Extend: the target must be a single-part line.")
            return None

        d_start = GeometryUtils.distance(pts[0], pick_point)
        d_end = GeometryUtils.distance(pts[-1], pick_point)
        extend_end = d_end <= d_start
        seq = pts if extend_end else list(reversed(pts))
        tip = seq[-1]
        prev = None
        for p in reversed(seq[:-1]):
            if GeometryUtils.distance(p, tip) > 0.0:
                prev = p
                break
        if prev is None:
            return None

        boundary = self._as_boundary(boundary_geom)
        if boundary is None or boundary.isNull() or boundary.isEmpty():
            return None
        bb = boundary.boundingBox()
        bb.combineExtentWith(tip.x(), tip.y())
        reach = 2.0 * math.hypot(bb.width(), bb.height()) + 1.0 * GeometryUtils.distance(prev, tip)
        ux = (tip.x() - prev.x()) / GeometryUtils.distance(prev, tip)
        uy = (tip.y() - prev.y()) / GeometryUtils.distance(prev, tip)
        far = QgsPointXY(tip.x() + ux * reach, tip.y() + uy * reach)
        ray = QgsGeometry.fromPolylineXY([tip, far])

        hits = self._points_of(ray.intersection(boundary))
        min_d = 1e-9 * max(reach, 1e-12)
        best, best_d = None, None
        for p in hits:
            d = GeometryUtils.distance(tip, p)
            if d > min_d and (best_d is None or d < best_d):
                best, best_d = p, d
        if best is None:
            self._log_warning("Extend: No intersection found with boundary.")
            return None

        new_seq = list(seq[:-1]) + [best]
        if not extend_end:
            new_seq.reverse()
        return QgsGeometry.fromPolylineXY(new_seq)

    # ---- MIRROR / ROTATE / SCALE / ARRAY -----------------------------------------

    def mirror(
        self, geometry: QgsGeometry, axis_p1: QgsPointXY, axis_p2: QgsPointXY
    ) -> QgsGeometry:
        """
        Mirror any geometry across axis line axis_p1->axis_p2 (all vertices reflected; Z/M kept).
        Equivalent to AutoCAD 'MIRROR' command.
        """
        if geometry is None or geometry.isNull() or geometry.isEmpty():
            return QgsGeometry()
        if GeometryUtils.distance(axis_p1, axis_p2) == 0.0:
            self._log_warning("Mirror: the two axis points coincide.")
            return QgsGeometry()

        def fn(x, y):
            m = GeometryUtils.mirror_point(QgsPointXY(x, y), axis_p1, axis_p2)
            return m.x(), m.y()

        res = self._map_vertices(geometry, fn)
        # reflection reverses ring orientation: let GEOS/QGIS normalise polygons
        if res.type() == Qgis.GeometryType.Polygon:
            try:
                fixed = res.forceRHR()
                if fixed is not None and not fixed.isNull():
                    res = fixed
            except Exception:
                pass
        return res

    def rotate(self, geometry: QgsGeometry, base_point: QgsPointXY, angle_deg: float) -> QgsGeometry:
        """
        Rotate geometry around base_point by angle_deg, COUNTER-CLOCKWISE (AutoCAD convention).
        Note: QgsGeometry.rotate() is clockwise, hence the sign flip.
        """
        geom_copy = QgsGeometry(geometry)
        geom_copy.rotate(-angle_deg, base_point)
        return geom_copy

    def scale(self, geometry: QgsGeometry, base_point: QgsPointXY, factor: float) -> QgsGeometry:
        """
        Scale any geometry (points, lines, polygons, multi-part, curves) from base_point.
        Equivalent to AutoCAD 'SCALE' command.
        """
        if factor is None or not math.isfinite(factor) or abs(factor) < 1e-12:
            self._log_warning("Scale factor cannot be zero.")
            return QgsGeometry(geometry)

        def fn(x, y):
            return (base_point.x() + (x - base_point.x()) * factor,
                    base_point.y() + (y - base_point.y()) * factor)

        return self._map_vertices(geometry, fn)

    def array_rectangular(
        self, geometry: QgsGeometry, rows: int, cols: int, row_spacing: float, col_spacing: float
    ) -> List[QgsGeometry]:
        """
        Generate a rectangular array of geometries.
        Equivalent to AutoCAD 'ARRAYRECT' command.
        """
        results = []
        for r in range(rows):
            for c in range(cols):
                dx = c * col_spacing
                dy = r * row_spacing
                item = QgsGeometry(geometry)
                item.translate(dx, dy)
                results.append(item)
        return results

    def array_polar(
        self, geometry: QgsGeometry, center: QgsPointXY, count: int, total_angle_deg: float = 360.0
    ) -> List[QgsGeometry]:
        """
        Generate a circular/polar array of geometries rotated around center.
        A full 360 degree array spreads items evenly around the circle; a partial arc places
        the last item at the end angle. Equivalent to AutoCAD 'ARRAYPOLAR' command.
        """
        if count <= 0:
            return []

        results = []
        if abs(total_angle_deg) >= 360.0 or count == 1:
            step_angle = total_angle_deg / float(count)
        else:
            step_angle = total_angle_deg / float(count - 1)
        for i in range(count):
            angle = i * step_angle
            item = self.rotate(geometry, center, angle)
            results.append(item)
        return results

    # -------------------------------------------------------------------------
    # 3. Annotation Primitives (Leaders, Arrows with Notes)
    # -------------------------------------------------------------------------

    def create_leader(
        self,
        target_point: QgsPointXY,
        elbow_point: QgsPointXY,
        landing_length: Optional[float] = None,
        arrow_size: Optional[float] = None,
        text: str = "",
        unit_scale: float = 1.0,
    ) -> Tuple[QgsGeometry, dict]:
        """
        Create an AutoCAD-style Multileader (MLEADER) annotation geometry and attributes.
        Composed of:
        1. Arrowhead at target_point pointing directly at target_point.
        2. Leader line from target_point to elbow_point.
        3. Horizontal shoulder/landing line from elbow_point.
        Returns:
            (QgsGeometry [MultiLineString], dict of standard CAD attributes)
        """
        # unit_scale converts the metre-based defaults into map units (1/111320 on a degree CRS)
        us = unit_scale if unit_scale and unit_scale > 0 else 1.0
        dist = GeometryUtils.distance(target_point, elbow_point)
        if dist <= 1e-6 * us:
            dist = 10.0 * us

        if arrow_size is None or arrow_size <= 0:
            arrow_size = max(1.5 * us, min(dist * 0.15, 12.0 * us))

        if landing_length is None or landing_length <= 0:
            landing_length = max(5.0 * us, min(dist * 0.3, 25.0 * us))

        # Horizontal landing direction based on elbow position relative to target
        landing_dir = 1.0 if elbow_point.x() >= target_point.x() else -1.0
        landing_end = QgsPointXY(elbow_point.x() + landing_dir * landing_length, elbow_point.y())

        # Main leader polyline: [target_point, elbow_point, landing_end]
        leader_pts = [target_point, elbow_point, landing_end]

        # Arrowhead calculation at target_point pointing towards target_point:
        dx = target_point.x() - elbow_point.x()
        dy = target_point.y() - elbow_point.y()
        angle = math.atan2(dy, dx)

        arrow_half_angle = math.radians(16.0)
        back_angle1 = angle + math.pi - arrow_half_angle
        back_angle2 = angle + math.pi + arrow_half_angle

        wing1 = QgsPointXY(
            target_point.x() + arrow_size * math.cos(back_angle1),
            target_point.y() + arrow_size * math.sin(back_angle1),
        )
        wing2 = QgsPointXY(
            target_point.x() + arrow_size * math.cos(back_angle2),
            target_point.y() + arrow_size * math.sin(back_angle2),
        )

        # Closed arrowhead triangle: [target_point, wing1, wing2, target_point]
        arrow_head = [target_point, wing1, wing2, target_point]

        # MultiLineString containing leader path and closed arrowhead
        geom = QgsGeometry.fromMultiPolylineXY([leader_pts, arrow_head])

        note_val = text or "Note CAO"
        attributes = {
            "Entity_Type": "MLEADER",
            "Cad_Type": "MLEADER",
            "Text": note_val,
            "Note": note_val,
            "Arrowhead": "ClosedFilled",
            "Layer": "ANNO_LEADERS",
            "Color": "#00e5ff",
            "Lineweight": 0.25,
            "Length_m": round((dist + landing_length) / us, 3),
            "Text_X": round(landing_end.x(), 3 if us >= 1.0 else 9),
            "Text_Y": round(landing_end.y(), 3 if us >= 1.0 else 9),
        }
        return geom, attributes

