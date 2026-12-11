# -*- coding: utf-8 -*-
"""
CRS and Unit Conversion management for QGIS CAD Suite.
Bridges CAD drawing units (mm, cm, m, inches, feet, architectural/engineering)
with GIS projected coordinate reference systems (Lambert-93, UTM, Web Mercator, etc.).
"""

from typing import Dict, Optional
from qgis.core import (
    QgsProject,
    QgsCoordinateReferenceSystem,
    QgsDistanceArea,
    QgsUnitTypes,
)


class CadCrsUnitsManager:
    """
    Manages CAD drawing units, project coordinate systems, scale factors,
    and conversions between drawing units and map coordinates.
    """

    # AutoCAD $INSUNITS standard mapping
    AUTOCAD_INSUNITS_MAP: Dict[int, str] = {
        0: "Unitless",
        1: "Inches",
        2: "Feet",
        3: "Miles",
        4: "Millimeters",
        5: "Centimeters",
        6: "Meters",
        7: "Kilometers",
        8: "Microinches",
        9: "Mils",
        10: "Yards",
        11: "Angstroms",
        12: "Nanometers",
        13: "Microns",
        14: "Decimeters",
        15: "Decameters",
        16: "Hectometers",
        17: "Gigameters",
        18: "AstronomicalUnits",
        19: "LightYears",
        20: "Parsecs",
    }

    # Factor to convert a given unit to Meters
    UNIT_TO_METER_FACTOR: Dict[str, float] = {
        "Millimeters": 0.001,
        "Centimeters": 0.01,
        "Decimeters": 0.1,
        "Meters": 1.0,
        "Kilometers": 1000.0,
        "Inches": 0.0254,
        "Feet": 0.3048,
        "Yards": 0.9144,
        "Unitless": 1.0,
    }

    def __init__(self, project: Optional[QgsProject] = None):
        self.project = project or QgsProject.instance()
        self.distance_area = QgsDistanceArea()
        self._update_calculator()

    def _update_calculator(self):
        crs = self.get_project_crs()
        self.distance_area.setSourceCrs(crs, self.project.transformContext())
        self.distance_area.setEllipsoid(self.project.ellipsoid())

    def get_project_crs(self) -> QgsCoordinateReferenceSystem:
        """Retrieve current QGIS project CRS."""
        return self.project.crs()

    def is_projected(self) -> bool:
        """Check if project CRS is a projected coordinate system (e.g. metric)."""
        crs = self.get_project_crs()
        return not crs.isGeographic()

    def get_map_distance_units(self) -> QgsUnitTypes.DistanceUnit:
        """Get distance units defined by project CRS (usually meters or feet)."""
        return self.get_project_crs().mapUnits()

    def get_scale_factor_to_map_units(self, drawing_unit: str = "Millimeters") -> float:
        """
        Calculate multiplication factor to convert from drawing units to map units.
        For example: CAD drawing in mm into a Lambert-93 map (Meters) -> factor = 0.001.
        """
        unit_to_meter = self.UNIT_TO_METER_FACTOR.get(drawing_unit, 1.0)
        map_unit = self.get_map_distance_units()

        if map_unit == QgsUnitTypes.DistanceUnit.DistanceMeters:
            return unit_to_meter
        elif map_unit == QgsUnitTypes.DistanceUnit.DistanceFeet:
            return unit_to_meter / 0.3048
        elif map_unit == QgsUnitTypes.DistanceUnit.DistanceKilometers:
            return unit_to_meter / 1000.0

        # Fallback 1.0
        return unit_to_meter

    def convert_drawing_to_map(self, drawing_distance: float, drawing_unit: str = "Millimeters") -> float:
        """Convert a CAD user distance (e.g. 5000 mm) to project map units."""
        factor = self.get_scale_factor_to_map_units(drawing_unit)
        return drawing_distance * factor

    def convert_map_to_drawing(self, map_distance: float, drawing_unit: str = "Millimeters") -> float:
        """Convert project map distance to CAD drawing units."""
        factor = self.get_scale_factor_to_map_units(drawing_unit)
        if abs(factor) < 1e-15:
            return map_distance
        return map_distance / factor

    def decode_insunits(self, code: int) -> str:
        """Decode AutoCAD $INSUNITS integer code to human-readable unit name."""
        return self.AUTOCAD_INSUNITS_MAP.get(code, "Unitless")
