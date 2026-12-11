# -*- coding: utf-8 -*-
"""
Geometry utility routines for AutoCAD-like CAD calculations:
fillet arcs, chamfers, parallel offsets, intersections, angular snaps.
"""

import math
from typing import Optional, Tuple
from qgis.core import QgsPointXY, QgsProject, QgsDistanceArea


def make_distance_area(crs) -> QgsDistanceArea:
    """QgsDistanceArea with a real ellipsoid (the project one is often 'NONE' => planar degrees)."""
    da = QgsDistanceArea()
    da.setSourceCrs(crs, QgsProject.instance().transformContext())
    ell = QgsProject.instance().ellipsoid()
    if not ell or ell.upper() == "NONE":
        ell = crs.ellipsoidAcronym() or "WGS84"
        if not ell or ell.upper() == "NONE":
            ell = "WGS84"
    da.setEllipsoid(ell)
    return da


class GeometryUtils:
    """Helper class offering analytical geometry methods for CAD operations."""

    @staticmethod
    def distance(p1: QgsPointXY, p2: QgsPointXY) -> float:
        """Euclidean distance between two 2D points."""
        return math.hypot(p2.x() - p1.x(), p2.y() - p1.y())

    @staticmethod
    def angle_rad(p1: QgsPointXY, p2: QgsPointXY) -> float:
        """Angle in radians of vector p1->p2 with positive X-axis."""
        return math.atan2(p2.y() - p1.y(), p2.x() - p1.x())

    @staticmethod
    def angle_deg(p1: QgsPointXY, p2: QgsPointXY) -> float:
        """Angle in degrees (0-360) of vector p1->p2."""
        deg = math.degrees(GeometryUtils.angle_rad(p1, p2))
        return deg % 360.0

    @staticmethod
    def point_at_distance_and_angle(p: QgsPointXY, distance: float, angle_rad: float) -> QgsPointXY:
        """Calculate coordinates of a point given origin, distance and angle (radians)."""
        return QgsPointXY(
            p.x() + distance * math.cos(angle_rad),
            p.y() + distance * math.sin(angle_rad)
        )

    @staticmethod
    def midpoint(p1: QgsPointXY, p2: QgsPointXY) -> QgsPointXY:
        """Midpoint of a segment."""
        return QgsPointXY((p1.x() + p2.x()) / 2.0, (p1.y() + p2.y()) / 2.0)

    @staticmethod
    def circumcenter(a: QgsPointXY, b: QgsPointXY, c: QgsPointXY) -> Optional[QgsPointXY]:
        """Center of the circle through three points, or None when they are collinear."""
        bx, by = b.x() - a.x(), b.y() - a.y()
        cx, cy = c.x() - a.x(), c.y() - a.y()
        d = 2.0 * (bx * cy - by * cx)
        # relative collinearity test (works for degrees as well as projected metres)
        if abs(d) <= 1e-12 * max(bx * bx + by * by, cx * cx + cy * cy):
            return None
        b2 = bx * bx + by * by
        c2 = cx * cx + cy * cy
        ux = (cy * b2 - by * c2) / d
        uy = (bx * c2 - cx * b2) / d
        return QgsPointXY(a.x() + ux, a.y() + uy)

    @staticmethod
    def intersect_infinite_lines(
        p1: QgsPointXY, p2: QgsPointXY, p3: QgsPointXY, p4: QgsPointXY
    ) -> Optional[QgsPointXY]:
        """
        Compute analytical intersection of two infinite 2D lines (p1-p2) and (p3-p4).
        Returns None if lines are parallel or coincident.
        """
        denom = (p1.x() - p2.x()) * (p3.y() - p4.y()) - (p1.y() - p2.y()) * (p3.x() - p4.x())
        l1 = math.hypot(p1.x() - p2.x(), p1.y() - p2.y())
        l2 = math.hypot(p3.x() - p4.x(), p3.y() - p4.y())
        # relative parallel test: absolute thresholds break for geographic (degree) coordinates
        if l1 == 0.0 or l2 == 0.0 or abs(denom) <= 1e-12 * l1 * l2:
            return None

        t = ((p1.x() - p3.x()) * (p3.y() - p4.y()) - (p1.y() - p3.y()) * (p3.x() - p4.x())) / denom
        return QgsPointXY(
            p1.x() + t * (p2.x() - p1.x()),
            p1.y() + t * (p2.y() - p1.y())
        )

    @staticmethod
    def project_point_on_segment(
        pt: QgsPointXY, seg_start: QgsPointXY, seg_end: QgsPointXY
    ) -> Tuple[QgsPointXY, float]:
        """
        Orthogonal projection of pt on segment seg_start->seg_end.
        Returns (projected_point, clamped_t) where clamped_t in [0, 1].
        """
        dx = seg_end.x() - seg_start.x()
        dy = seg_end.y() - seg_start.y()
        seg_len_sq = dx * dx + dy * dy
        if seg_len_sq == 0.0:
            return seg_start, 0.0

        t = ((pt.x() - seg_start.x()) * dx + (pt.y() - seg_start.y()) * dy) / seg_len_sq
        t_clamped = max(0.0, min(1.0, t))
        proj = QgsPointXY(seg_start.x() + t_clamped * dx, seg_start.y() + t_clamped * dy)
        return proj, t_clamped

    @staticmethod
    def rotate_point(pt: QgsPointXY, center: QgsPointXY, angle_deg: float) -> QgsPointXY:
        """Rotate pt around center by angle_deg in counter-clockwise direction."""
        rad = math.radians(angle_deg)
        cos_a = math.cos(rad)
        sin_a = math.sin(rad)
        dx = pt.x() - center.x()
        dy = pt.y() - center.y()
        return QgsPointXY(
            center.x() + dx * cos_a - dy * sin_a,
            center.y() + dx * sin_a + dy * cos_a
        )

    @staticmethod
    def scale_point(pt: QgsPointXY, base_point: QgsPointXY, factor: float) -> QgsPointXY:
        """Scale pt relative to base_point by factor."""
        return QgsPointXY(
            base_point.x() + (pt.x() - base_point.x()) * factor,
            base_point.y() + (pt.y() - base_point.y()) * factor
        )

    @staticmethod
    def mirror_point(pt: QgsPointXY, axis_p1: QgsPointXY, axis_p2: QgsPointXY) -> QgsPointXY:
        """Reflect pt across the infinite line axis_p1->axis_p2."""
        dx = axis_p2.x() - axis_p1.x()
        dy = axis_p2.y() - axis_p1.y()
        line_len_sq = dx * dx + dy * dy
        if line_len_sq == 0.0:
            return pt

        u = ((pt.x() - axis_p1.x()) * dx + (pt.y() - axis_p1.y()) * dy) / line_len_sq
        proj_x = axis_p1.x() + u * dx
        proj_y = axis_p1.y() + u * dy
        return QgsPointXY(2.0 * proj_x - pt.x(), 2.0 * proj_y - pt.y())

    @staticmethod
    def compute_fillet_arc(
        p1: QgsPointXY, corner: QgsPointXY, p2: QgsPointXY, radius: float
    ) -> Optional[Tuple[QgsPointXY, QgsPointXY, QgsPointXY, float, float]]:
        """
        Compute circular fillet arc connecting two rays originating at 'corner' towards p1 and p2.
        Returns:
            (arc_center, tangent_p1, tangent_p2, start_angle_rad, end_angle_rad)
            or None if lines are collinear or radius invalid.
        """
        if radius <= 0:
            return None

        v1 = (p1.x() - corner.x(), p1.y() - corner.y())
        v2 = (p2.x() - corner.x(), p2.y() - corner.y())
        len1 = math.hypot(v1[0], v1[1])
        len2 = math.hypot(v2[0], v2[1])
        if len1 == 0.0 or len2 == 0.0:
            return None

        u1 = (v1[0] / len1, v1[1] / len1)
        u2 = (v2[0] / len2, v2[1] / len2)

        dot = u1[0] * u2[0] + u1[1] * u2[1]
        dot = max(-1.0, min(1.0, dot))
        interior_angle = math.acos(dot)

        # Collinear rays cannot be filleted with standard corner arc
        if interior_angle < 1e-6 or abs(interior_angle - math.pi) < 1e-6:
            return None

        # Distance from corner to tangent points
        tan_dist = radius / math.tan(interior_angle / 2.0)
        t1 = QgsPointXY(corner.x() + tan_dist * u1[0], corner.y() + tan_dist * u1[1])
        t2 = QgsPointXY(corner.x() + tan_dist * u2[0], corner.y() + tan_dist * u2[1])

        # Bisector unit vector
        bx = u1[0] + u2[0]
        by = u1[1] + u2[1]
        blen = math.hypot(bx, by)
        if blen == 0.0:
            return None
        bu = (bx / blen, by / blen)

        # Distance to center along bisector
        center_dist = radius / math.sin(interior_angle / 2.0)
        center = QgsPointXY(corner.x() + center_dist * bu[0], corner.y() + center_dist * bu[1])

        start_angle = math.atan2(t1.y() - center.y(), t1.x() - center.x())
        end_angle = math.atan2(t2.y() - center.y(), t2.x() - center.x())

        return (center, t1, t2, start_angle, end_angle)
