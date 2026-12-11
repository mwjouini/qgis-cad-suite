# -*- coding: utf-8 -*-
"""
AutoCAD-like dimensioning styles and geometry generators for QGIS CAD Suite:
DIMLINEAR, DIMALIGNED, DIMANGULAR, leader lines, arrowheads, and extension lines.
"""

from dataclasses import dataclass
from typing import Tuple, List, Optional
import math
from qgis.core import QgsPointXY, QgsGeometry

from ..core.geometry_utils import GeometryUtils


@dataclass
class DimensionStyle:
    """Style configuration for CAD dimensions."""
    name: str = "Standard"
    text_height: float = 2.5
    arrow_size: float = 2.5
    arrow_type: str = "CLOSED_FILLED"  # 'CLOSED_FILLED', 'TICK', 'DOT'
    extension_offset: float = 1.25
    extension_overshoot: float = 1.25
    linear_unit: str = "Meters"
    precision: int = 2
    prefix: str = ""
    suffix: str = ""


class CadDimensionManager:
    """Generates CAD dimension lines, extension lines, arrowheads and text positions."""

    @staticmethod
    def create_aligned_dimension(
        p1: QgsPointXY, p2: QgsPointXY, offset_dist: float, style: Optional[DimensionStyle] = None
    ) -> Tuple[List[QgsGeometry], QgsPointXY, str]:
        """
        Generate geometric parts for an aligned dimension between p1 and p2:
        - Dimension line
        - Extension line 1 (from p1)
        - Extension line 2 (from p2)
        - Text midpoint position
        - Formatted dimension label
        """
        st = style or DimensionStyle()
        raw_dist = GeometryUtils.distance(p1, p2)
        angle = GeometryUtils.angle_rad(p1, p2)
        normal = angle + math.pi / 2.0

        # Offset points
        dim_p1 = GeometryUtils.point_at_distance_and_angle(p1, offset_dist, normal)
        dim_p2 = GeometryUtils.point_at_distance_and_angle(p2, offset_dist, normal)

        # Dimension line
        dim_line = QgsGeometry.fromPolylineXY([dim_p1, dim_p2])

        # Extension lines (with offset from origin and overshoot beyond dim line)
        ext_dir = 1.0 if offset_dist >= 0 else -1.0
        ext_off = min(st.extension_offset, abs(offset_dist)) * ext_dir
        ext_over = st.extension_overshoot * ext_dir

        ext1_start = GeometryUtils.point_at_distance_and_angle(p1, ext_off, normal)
        ext1_end = GeometryUtils.point_at_distance_and_angle(dim_p1, ext_over, normal)
        ext1_line = QgsGeometry.fromPolylineXY([ext1_start, ext1_end])

        ext2_start = GeometryUtils.point_at_distance_and_angle(p2, ext_off, normal)
        ext2_end = GeometryUtils.point_at_distance_and_angle(dim_p2, ext_over, normal)
        ext2_line = QgsGeometry.fromPolylineXY([ext2_start, ext2_end])

        text_pos = GeometryUtils.midpoint(dim_p1, dim_p2)
        formatted_text = f"{st.prefix}{raw_dist:.{st.precision}f}{st.suffix}"

        return [dim_line, ext1_line, ext2_line], text_pos, formatted_text
