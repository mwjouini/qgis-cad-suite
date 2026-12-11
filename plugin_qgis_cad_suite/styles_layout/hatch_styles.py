# -*- coding: utf-8 -*-
"""
AutoCAD-like Hatch patterns and QGIS symbology mapping for QGIS CAD Suite:
ANSI31 (45° iron lines), ANSI37, SOLID, GRID, and custom CAD patterns.
"""

import math
from typing import Dict, Any, Optional, List
from qgis.core import (
    QgsFillSymbol,
    QgsLinePatternFillSymbolLayer,
    QgsSimpleFillSymbolLayer,
    QgsGeometry,
    QgsPointXY,
)
from ..compat import QColor


class CadHatchManager:
    """Manages CAD hatch pattern definitions and creates corresponding QGIS fill symbols."""

    PATTERNS: Dict[str, Dict[str, Any]] = {
        "SOLID": {"type": "solid"},
        "ANSI31": {"type": "line", "angle": 45.0, "distance": 3.0, "width": 0.3},
        "ANSI32": {"type": "line", "angle": 45.0, "distance": 2.0, "width": 0.3, "double": True},
        "ANSI37": {"type": "cross", "angle": 45.0, "distance": 4.0, "width": 0.25},
        "GRID": {"type": "cross", "angle": 0.0, "distance": 5.0, "width": 0.25},
        "HORIZONTAL": {"type": "line", "angle": 0.0, "distance": 3.0, "width": 0.3},
        "VERTICAL": {"type": "line", "angle": 90.0, "distance": 3.0, "width": 0.3},
    }

    @classmethod
    def create_hatch_symbol(
        cls,
        pattern_name: str = "ANSI31",
        color: Optional[QColor] = None,
        scale: float = 1.0,
        angle_offset: float = 0.0,
    ) -> QgsFillSymbol:
        """
        Create a QgsFillSymbol configured to mimic the requested AutoCAD hatch pattern.
        """
        pat_def = cls.PATTERNS.get(pattern_name.upper(), cls.PATTERNS["ANSI31"])
        symbol = QgsFillSymbol.createSimple({})
        c = color or QColor(60, 60, 60, 255)

        if pat_def["type"] == "solid":
            simple_fill = QgsSimpleFillSymbolLayer(c)
            symbol.changeSymbolLayer(0, simple_fill)
            return symbol

        # Line pattern fill layer
        line_pat = QgsLinePatternFillSymbolLayer()
        total_angle = (pat_def.get("angle", 45.0) + angle_offset) % 360.0
        line_pat.setLineAngle(total_angle)
        dist = pat_def.get("distance", 3.0) * max(0.1, scale)
        line_pat.setDistance(dist)
        line_pat.setColor(c)

        symbol.changeSymbolLayer(0, line_pat)

        if pat_def.get("type") == "cross":
            # Add secondary orthogonal line pattern
            cross_pat = QgsLinePatternFillSymbolLayer()
            cross_pat.setLineAngle((total_angle + 90.0) % 360.0)
            cross_pat.setDistance(dist)
            cross_pat.setColor(c)
            symbol.appendSymbolLayer(cross_pat)

        return symbol

    @classmethod
    def list_available_patterns(cls):
        """List registered AutoCAD hatch patterns."""
        return list(cls.PATTERNS.keys())

    @classmethod
    def generate_hatch_lines(
        cls,
        polygon_geom: QgsGeometry,
        pattern_name: str = "ANSI31",
        scale: float = 1.0,
        angle_offset: float = 0.0,
    ) -> List[QgsGeometry]:
        """
        Generate geometric line entities representing the hatch pattern clipped to a polygon boundary.
        Enables true vector CAD hatching on line and multiline drafting layers.
        """
        if not polygon_geom or polygon_geom.isEmpty():
            return []

        bbox = polygon_geom.boundingBox()
        if bbox.isEmpty():
            return []

        pat_def = cls.PATTERNS.get(pattern_name.upper(), cls.PATTERNS["ANSI31"])
        spacing = max(1e-6, pat_def.get("distance", 3.0) * max(1e-4, scale))
        base_angle = (pat_def.get("angle", 45.0) + angle_offset) % 360.0

        angles = [base_angle]
        if pat_def.get("type") == "cross":
            angles.append((base_angle + 90.0) % 360.0)

        cx = bbox.center().x()
        cy = bbox.center().y()
        radius = math.hypot(bbox.width(), bbox.height()) * 0.75 + spacing

        # Guard against UI freezes on huge polygons (cap to 250 steps each side = <=501 lines/angle)
        max_steps = 250
        if radius / spacing > max_steps:
            spacing = radius / float(max_steps)

        hatch_lines: List[QgsGeometry] = []

        for ang_deg in angles:
            rad = math.radians(ang_deg)
            # Normal vector (stepping direction across pattern)
            nx = -math.sin(rad)
            ny = math.cos(rad)
            # Parallel vector (along hatch line)
            lx = math.cos(rad)
            ly = math.sin(rad)

            n_steps = int(radius / spacing) + 1
            for i in range(-n_steps, n_steps + 1):
                offset = i * spacing
                p_center_x = cx + offset * nx
                p_center_y = cy + offset * ny

                p1 = QgsPointXY(p_center_x - radius * lx, p_center_y - radius * ly)
                p2 = QgsPointXY(p_center_x + radius * lx, p_center_y + radius * ly)

                raw_line = QgsGeometry.fromPolylineXY([p1, p2])
                clipped = raw_line.intersection(polygon_geom)
                if clipped and not clipped.isEmpty():
                    hatch_lines.append(clipped)

        return hatch_lines
