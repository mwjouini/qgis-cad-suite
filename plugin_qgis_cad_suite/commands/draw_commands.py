# -*- coding: utf-8 -*-
"""
AutoCAD-like drawing commands for QGIS CAD Suite:
RECTANGLE, ARC, POLYGON, ELLIPSE, HATCH.
Fully audited and hardened for CAD drafting precision, coordinate parsing,
dynamic input HUD tooltips, and transactional feature creation.
"""

import math
from typing import List, Optional
from qgis.core import (
    QgsPointXY,
    QgsPoint,
    QgsGeometry,
    QgsVectorLayer,
    QgsCircularString,
    QgsCompoundCurve,
)

from .base_command import CadCommand, GEOM_LINE, GEOM_POLYGON, GEOM_POINT
from ..core.geometry_utils import GeometryUtils


# =============================================================================
# RECTANGLE COMMAND
# =============================================================================
class RectangleCommand(CadCommand):
    """
    AutoCAD 'RECTANGLE' / 'REC' command.
    Supports:
    - 2 diagonal points
    - Dimensions (D): Length & Width
    - Area (A): Area with Length or Width
    - Rotation (R): Arbitrary rotation angle
    """

    NAME = "RECTANGLE"
    DESCRIPTION = "Draw a rectangular polyline"
    ALIASES = ["REC", "RECTANG", "RECTANGLE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.p1: Optional[QgsPointXY] = None
        self.rotation_deg: float = 0.0
        self.mode = "DEFAULT"  # 'DEFAULT', 'DIMENSIONS', 'AREA'
        self.sub_step: int = 0
        self.dim_length: float = 0.0
        self.dim_width: float = 0.0
        self.area_val: float = 0.0
        self.area_calc_mode: str = "LENGTH"
        self._last_cursor_pt: Optional[QgsPointXY] = None

    def start(self):
        super().start()
        self.p1 = None
        self.rotation_deg = 0.0
        self.mode = "DEFAULT"
        self.sub_step = 0
        self.dim_length = 0.0
        self.dim_width = 0.0
        self.area_val = 0.0
        self.area_calc_mode = "LENGTH"
        self._last_cursor_pt = None
        self.init_rubber_band(GEOM_POLYGON)
        self.set_prompt("RECTANG Spécifiez le premier coin ou [Aire/Dimensions/Rotation] :", ["Aire", "Dimensions", "Rotation"])

    def _dims_prompt(self) -> str:
        if self.p1 is None:
            return "Spécifiez le premier coin du rectangle :"
        return "Spécifiez le coin opposé (le quadrant détermine l'orientation) :"

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        if not cmd_text:
            self.cancel()
            return True

        upper_cmd = cmd_text.upper()

        # Step 0: Before first corner point (unless D / A sub-prompts were opened beforehand)
        pending_dims = (
            (self.mode == "DIMENSIONS" and self.sub_step in (1, 2))
            or (self.mode == "AREA" and self.sub_step in (1, 2, 3))
        )
        if self.p1 is None and not pending_dims:
            if upper_cmd in ("A", "AREA", "AIRE"):
                self.mode = "AREA"
                self.sub_step = 1
                self.set_prompt("Spécifiez l'aire du rectangle en unités courantes :")
                return True
            elif upper_cmd in ("D", "DIMENSIONS", "DIM"):
                self.mode = "DIMENSIONS"
                self.sub_step = 1
                self.set_prompt("Spécifiez la longueur du rectangle :")
                return True
            elif upper_cmd in ("R", "ROTATION", "ROT"):
                self.sub_step = 10
                self.set_prompt(f"Spécifiez l'angle de rotation <{self.rotation_deg:.1f}> :")
                return True

            if self.sub_step == 10:
                try:
                    self.rotation_deg = float(cmd_text)
                except ValueError:
                    pass
                self.sub_step = 0
                self.set_prompt("RECTANG Spécifiez le premier coin ou [Aire/Dimensions/Rotation] :", ["Aire", "Dimensions", "Rotation"])
                self.print_to_console(f"Angle de rotation : {self.rotation_deg:.1f}°. Spécifiez le premier coin.")
                return True

            pt = self.parse_coordinate(cmd_text)
            if pt:
                return self.handle_canvas_click(pt)
            self.print_to_console(f"Premier coin invalide « {cmd_text} ».")
            return False

        # Step 1: After first corner point is defined
        if self.mode == "DIMENSIONS":
            if self.sub_step == 1:
                try:
                    val = float(cmd_text)
                    if val <= 0:
                        self.print_to_console("La longueur doit être positive.")
                        return False
                    self.dim_length = val   # metres (ground length)
                    self.sub_step = 2
                    self.set_prompt(f"Spécifiez la largeur du rectangle <{val}> :")
                    return True
                except ValueError:
                    self.print_to_console(f"Longueur invalide « {cmd_text} ».")
                    return False
            elif self.sub_step == 2:
                try:
                    val = float(cmd_text) if cmd_text else self.dim_length
                    if val <= 0:
                        self.print_to_console("La largeur doit être positive.")
                        return False
                    self.dim_width = val
                    self.sub_step = 3
                    self.set_prompt(self._dims_prompt())
                    self.print_to_console(f"Dimensions : {self.dim_length:.2f} x {self.dim_width:.2f}.")
                    return True
                except ValueError:
                    self.print_to_console(f"Largeur invalide « {cmd_text} ».")
                    return False

        elif self.mode == "AREA":
            if self.sub_step == 1:
                try:
                    val = float(cmd_text)
                    if val <= 0:
                        self.print_to_console("L'aire doit être positive.")
                        return False
                    self.area_val = val   # m²
                    self.sub_step = 2
                    self.set_prompt("Calculer les dimensions du rectangle à partir de [Longueur/Largeur] <Longueur> :", ["Longueur", "Largeur"])
                    return True
                except ValueError:
                    self.print_to_console(f"Aire invalide « {cmd_text} ».")
                    return False
            elif self.sub_step == 2:
                if upper_cmd in ("W", "WIDTH", "LARGEUR"):
                    self.area_calc_mode = "WIDTH"
                    self.sub_step = 3
                    self.set_prompt("Entrez la largeur du rectangle :")
                    return True
                else:
                    self.area_calc_mode = "LENGTH"
                    self.sub_step = 3
                    self.set_prompt("Entrez la longueur du rectangle :")
                    return True
            elif self.sub_step == 3:
                try:
                    val = float(cmd_text)
                    if val <= 0:
                        self.print_to_console("La dimension doit être positive.")
                        return False
                    if self.area_calc_mode == "WIDTH":
                        self.dim_width = val
                        self.dim_length = self.area_val / val
                    else:
                        self.dim_length = val
                        self.dim_width = self.area_val / val
                    self.mode = "DIMENSIONS"
                    self.sub_step = 3
                    self.set_prompt(self._dims_prompt())
                    self.print_to_console(f"Dimensions calculées : {self.dim_length:.2f} x {self.dim_width:.2f}.")
                    return True
                except ValueError:
                    self.print_to_console(f"Dimension invalide « {cmd_text} ».")
                    return False

        # Options when first corner is already set
        if upper_cmd in ("D", "DIMENSIONS", "DIM"):
            self.mode = "DIMENSIONS"
            self.sub_step = 1
            self.set_prompt("Spécifiez la longueur du rectangle :")
            return True
        elif upper_cmd in ("A", "AREA", "AIRE"):
            self.mode = "AREA"
            self.sub_step = 1
            self.set_prompt("Spécifiez l'aire du rectangle :")
            return True
        elif upper_cmd in ("R", "ROTATION", "ROT"):
            self.sub_step = 10
            self.set_prompt(f"Spécifiez l'angle de rotation <{self.rotation_deg:.1f}> :")
            return True

        if self.sub_step == 10:
            try:
                self.rotation_deg = float(cmd_text)
            except ValueError:
                pass
            self.sub_step = 0
            self.set_prompt("Spécifiez le coin opposé ou [Aire/Dimensions/Rotation] :", ["Aire", "Dimensions", "Rotation"])
            self.print_to_console(f"Angle de rotation : {self.rotation_deg:.1f}°.")
            return True

        # Standard other corner coordinate
        pt = self.parse_coordinate(cmd_text, self.p1)
        if pt:
            return self.handle_canvas_click(pt)

        self.print_to_console(f"Coin invalide « {cmd_text} ».")
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self._last_cursor_pt = point

        if self.p1 is None:
            self.p1 = point
            if self.mode == "DIMENSIONS" and self.sub_step == 3:
                self.set_prompt(self._dims_prompt())
            else:
                self.set_prompt("Spécifiez le coin opposé ou [Aire/Dimensions/Rotation] :", ["Aire", "Dimensions", "Rotation"])
            self.print_to_console(f"Premier coin : {point.x():.3f}, {point.y():.3f}")
            return True

        res = self._rect_corners(point)
        if res is None:
            self.print_to_console("Rectangle dégénéré (largeur ou hauteur nulle).")
            return False
        c1, c2, c3, c4, L, W = res

        geom = QgsGeometry.fromPolygonXY([[c1, c2, c3, c4, c1]])
        attrs = {
            "Entity_Type": "LWPOLYLINE",
            "Cad_Type": "RECTANGLE",
            "Length": abs(L),
            "Width": abs(W),
            "Rotation": self.rotation_deg,
        }
        if not self.add_geom(geom, "CAD Rectangle", attributes=attrs):
            self.print_to_console("Rectangle non créé : aucun calque modifiable disponible.")
            return self.commit()
        self.print_to_console(f"Rectangle créé ({abs(L):.2f} x {abs(W):.2f}, rotation={self.rotation_deg:.1f}°).")
        return self.commit()

    def _rect_corners(self, point: QgsPointXY):
        """
        Corners (c1..c4) plus signed sides (L, W) for the cursor/click `point`, or None if degenerate.
        With typed D/A dimensions, L and W are ground metres laid out with direction-aware
        east/north factors (true metric rectangle on a geographic canvas); otherwise L and W are
        map units measured from the picked corner.
        """
        p1 = self.p1
        rad = math.radians(self.rotation_deg)
        ux, uy = math.cos(rad), math.sin(rad)
        vx, vy = -math.sin(rad), math.cos(rad)
        dx = point.x() - p1.x()
        dy = point.y() - p1.y()
        if self.mode == "DIMENSIONS" and self.sub_step == 3:
            proj_u = dx * ux + dy * uy
            proj_v = dx * vx + dy * vy
            L = self.dim_length * (1.0 if proj_u >= 0 else -1.0)
            W = self.dim_width * (1.0 if proj_v >= 0 else -1.0)
            if abs(L) < 1e-9 or abs(W) < 1e-9:
                return None
            c2 = self.metric_point(p1, L * ux, L * uy)
            c3 = self.metric_point(p1, L * ux + W * vx, L * uy + W * vy)
            c4 = self.metric_point(p1, W * vx, W * vy)
            return p1, c2, c3, c4, L, W
        L = dx * ux + dy * uy
        W = dx * vx + dy * vy
        if abs(L) < 1e-9 or abs(W) < 1e-9:
            return None
        c2 = QgsPointXY(p1.x() + L * ux, p1.y() + L * uy)
        c3 = QgsPointXY(p1.x() + L * ux + W * vx, p1.y() + L * uy + W * vy)
        c4 = QgsPointXY(p1.x() + W * vx, p1.y() + W * vy)
        return p1, c2, c3, c4, L, W

    def handle_mouse_move(self, point: QgsPointXY):
        self._last_cursor_pt = point
        if not self.p1 or not self.rubber_band:
            return
        res = self._rect_corners(point)
        if res is not None and abs(res[4]) > 1e-6 and abs(res[5]) > 1e-6:
            c1, c2, c3, c4 = res[:4]
            self.rubber_band.setToGeometry(QgsGeometry.fromPolygonXY([[c1, c2, c3, c4, c1]]), None)

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


# =============================================================================
# ARC COMMAND
# =============================================================================
class ArcCommand(CadCommand):
    """
    AutoCAD 'ARC' / 'A' command.
    Supports:
    - 3-point circular arc drafting (Start, 2nd point on arc, End)
    - Start-Center-End (SCE) circular arc drafting
    """

    NAME = "ARC"
    DESCRIPTION = "Draw a circular arc (3 Points or Start-Center-End)"
    ALIASES = ["A", "ARC"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.points: List[QgsPointXY] = []
        self.mode = "3P"  # '3P', 'SCE', 'SER'
        self.center: Optional[QgsPointXY] = None
        self._last_cursor_pt: Optional[QgsPointXY] = None

    def start(self):
        super().start()
        self.points = []
        self.mode = "3P"
        self.center = None
        self._last_cursor_pt = None
        self.init_rubber_band(GEOM_LINE)
        self.set_prompt("ARC Spécifiez le point de départ de l'arc ou [Centre] :", ["Centre"])

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        if not cmd_text:
            self.cancel()
            return True

        upper_cmd = cmd_text.upper()

        if upper_cmd in ("C", "CENTER", "CENTRE", "SCE"):
            self.mode = "SCE"
            if not self.points:
                self.set_prompt("Spécifiez le point de départ de l'arc (départ-centre-fin) :")
            elif len(self.points) == 1:
                self.set_prompt("Spécifiez le centre de l'arc :")
            return True

        if upper_cmd in ("E", "END", "FIN", "SER") and len(self.points) == 1:
            self.mode = "SER"
            self.set_prompt("Spécifiez le point final de l'arc :")
            return True

        if self.mode == "SER" and len(self.points) == 2:
            try:
                r_val = float(cmd_text)
                if r_val > 0:
                    return self._commit_ser(self.points[0], self.points[1], r_val, metric=True)
            except ValueError:
                pass

        last_pt = self.points[-1] if self.points else None
        pt = self.parse_coordinate(cmd_text, last_pt)
        if pt:
            return self.handle_canvas_click(pt)

        self.print_to_console(f"Coordonnée ou option invalide « {cmd_text} ».")
        return False

    def _commit_ser(self, p_start: QgsPointXY, p_end: QgsPointXY, radius: float, metric: bool = False) -> bool:
        """
        Start-End-Radius arc. metric=True: `radius` is a typed length in metres and, on a
        geographic canvas, the arc is built in a local metre frame (true ground radius).
        """
        origin = p_start if (metric and self.is_geographic()) else None
        a_pt, b_pt = (self.to_metric_pt(p_start, origin), self.to_metric_pt(p_end, origin)) if origin else (p_start, p_end)
        d = GeometryUtils.distance(a_pt, b_pt)
        if d < 1e-12:
            self.print_to_console("Les points de départ et de fin doivent être distincts.")
            return False
        if d > 2.0 * radius:
            self.print_to_console(f"La distance entre les extrémités ({d:.2f}) dépasse le diamètre ({2*radius:.2f}).")
            return False
        h = math.sqrt(max(0.0, radius * radius - (d / 2.0) ** 2))
        mid = GeometryUtils.midpoint(a_pt, b_pt)
        dx = (b_pt.x() - a_pt.x()) / d
        dy = (b_pt.y() - a_pt.y()) / d
        nx, ny = -dy, dx
        p_mid = QgsPointXY(mid.x() + (radius - h) * nx, mid.y() + (radius - h) * ny)
        if origin:
            p_mid = self.from_metric_pt(p_mid, origin)
        cs = QgsCircularString()
        cs.setPoints([QgsPoint(p_start), QgsPoint(p_mid), QgsPoint(p_end)])
        geom = QgsGeometry(cs)
        attrs = {"Entity_Type": "ARC", "Cad_Type": "ARC", "Radius": radius}
        self.add_geom(geom, "CAD Arc (Start-End-Radius)", attributes=attrs)
        self.print_to_console(f"Arc créé (départ-fin-rayon, R={radius:.2f}).")
        return self.commit()

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self._last_cursor_pt = point

        if self.mode == "SER":
            self.points.append(point)
            if len(self.points) == 2:
                self.set_prompt("Spécifiez le rayon de l'arc :")
                self.print_to_console(f"Point final : {point.x():.3f}, {point.y():.3f}.")
                return True
            elif len(self.points) >= 3:
                r = GeometryUtils.distance(self.points[1], point)
                if r > 0:
                    return self._commit_ser(self.points[0], self.points[1], r)
            return False

        if self.mode == "SCE":
            if not self.points:
                self.points.append(point)
                self.set_prompt("Spécifiez le centre de l'arc :")
                self.print_to_console(f"Point de départ : {point.x():.3f}, {point.y():.3f}")
                return True
            elif self.center is None:
                if GeometryUtils.distance(self.points[0], point) < 1e-9:
                    self.print_to_console("Le centre doit être distinct du point de départ.")
                    return False
                self.center = point
                self.set_prompt("Spécifiez le point final de l'arc :")
                self.print_to_console(f"Centre : {point.x():.3f}, {point.y():.3f}")
                return True
            else:
                start_pt = self.points[0]
                c = self.center
                r = GeometryUtils.distance(c, start_pt)
                ang_s = math.atan2(start_pt.y() - c.y(), start_pt.x() - c.x())
                ang_e = math.atan2(point.y() - c.y(), point.x() - c.x())
                sweep = (ang_e - ang_s) % (2.0 * math.pi)
                if sweep <= 1e-9:
                    sweep = 2.0 * math.pi
                ang_m = ang_s + sweep / 2.0
                mid_pt = QgsPointXY(c.x() + r * math.cos(ang_m), c.y() + r * math.sin(ang_m))
                end_pt = QgsPointXY(c.x() + r * math.cos(ang_e), c.y() + r * math.sin(ang_e))

                cs = QgsCircularString()
                cs.setPoints([QgsPoint(start_pt), QgsPoint(mid_pt), QgsPoint(end_pt)])
                geom = QgsGeometry(cs)
                attrs = {"Entity_Type": "ARC", "Cad_Type": "ARC", "Radius": r}
                self.add_geom(geom, "CAD Arc (Start-Center-End)", attributes=attrs)
                self.print_to_console(f"Arc créé (départ-centre-fin, R={r:.2f}).")
                return self.commit()

        # 3P Mode
        self.points.append(point)
        idx = len(self.points)
        self.print_to_console(f"Point d'arc {idx} : {point.x():.3f}, {point.y():.3f}")

        if idx == 1:
            self.set_prompt("Spécifiez le deuxième point de l'arc ou [Centre/Fin] :", ["Centre", "Fin"])
            return True
        elif idx == 2:
            self.set_prompt("Spécifiez le point final de l'arc :")
            return True
        elif idx >= 3:
            p1, p2, p3 = self.points[0], self.points[1], self.points[2]
            c = GeometryUtils.circumcenter(p1, p2, p3)
            if c is None:
                self.print_to_console("Points alignés : segment droit créé.")
                geom = QgsGeometry.fromPolylineXY([p1, p3])
            else:
                cs = QgsCircularString()
                cs.setPoints([QgsPoint(p1), QgsPoint(p2), QgsPoint(p3)])
                geom = QgsGeometry(cs)

            attrs = {"Entity_Type": "ARC", "Cad_Type": "ARC"}
            self.add_geom(geom, "CAD 3-Point Arc", attributes=attrs)
            self.print_to_console("Arc créé.")
            return self.commit()

        return False

    def handle_mouse_move(self, point: QgsPointXY):
        self._last_cursor_pt = point
        if not self.rubber_band:
            return

        if self.mode == "SCE" and len(self.points) == 1 and self.center is not None:
            start_pt = self.points[0]
            c = self.center
            r = GeometryUtils.distance(c, start_pt)
            ang_s = math.atan2(start_pt.y() - c.y(), start_pt.x() - c.x())
            ang_e = math.atan2(point.y() - c.y(), point.x() - c.x())
            sweep = (ang_e - ang_s) % (2.0 * math.pi)
            if sweep > 1e-4:
                ang_m = ang_s + sweep / 2.0
                mid_pt = QgsPointXY(c.x() + r * math.cos(ang_m), c.y() + r * math.sin(ang_m))
                end_pt = QgsPointXY(c.x() + r * math.cos(ang_e), c.y() + r * math.sin(ang_e))
                cs = QgsCircularString()
                cs.setPoints([QgsPoint(start_pt), QgsPoint(mid_pt), QgsPoint(end_pt)])
                try:
                    self.rubber_band.setToGeometry(QgsGeometry(cs.curveToLine()), None)
                except Exception:
                    self.rubber_band.setToGeometry(QgsGeometry(cs), None)
            return

        if len(self.points) == 1:
            self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([self.points[0], point]), None)
        elif len(self.points) == 2:
            p1, p2 = self.points[0], self.points[1]
            c = GeometryUtils.circumcenter(p1, p2, point)
            if c is not None:
                cs = QgsCircularString()
                cs.setPoints([QgsPoint(p1), QgsPoint(p2), QgsPoint(point)])
                try:
                    self.rubber_band.setToGeometry(QgsGeometry(cs.curveToLine()), None)
                except Exception:
                    self.rubber_band.setToGeometry(QgsGeometry(cs), None)
            else:
                self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([p1, point]), None)

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


# =============================================================================
# POLYGON COMMAND
# =============================================================================
class PolygonCommand(CadCommand):
    """
    AutoCAD 'POLYGON' command.
    Supports:
    - Inscribed in circle (I)
    - Circumscribed about circle (C)
    - Edge mode (E)
    """

    NAME = "POLYGON"
    DESCRIPTION = "Draw an equilateral regular polygon (Inscribed, Circumscribed, or Edge)"
    ALIASES = ["POL", "POLYGON"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.num_sides = 6
        self.center: Optional[QgsPointXY] = None
        self.mode = "INSCRIBED"  # 'INSCRIBED', 'CIRCUMSCRIBED', 'EDGE'
        self.edge_pts: List[QgsPointXY] = []
        self._last_cursor_pt: Optional[QgsPointXY] = None

    def start(self):
        super().start()
        self.center = None
        self.mode = "INSCRIBED"
        self.edge_pts = []
        self._last_cursor_pt = None
        self.init_rubber_band(GEOM_POLYGON)
        self.set_prompt(f"POLYGONE Entrez le nombre de côtés <{self.num_sides}> :")

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        upper_cmd = cmd_text.upper()

        if self.center is None and not self.edge_pts:
            if upper_cmd in ("E", "EDGE", "ARÊTE", "ARETE", "COTE", "CÔTÉ"):
                self.mode = "EDGE"
                self.edge_pts = []
                self.set_prompt("Spécifiez la première extrémité du côté :")
                return True
            if upper_cmd in ("I", "INSCRIBED", "INSCRIT"):
                self.mode = "INSCRIBED"
                self.print_to_console("Mode : inscrit dans un cercle.")
                return True
            elif upper_cmd in ("C", "CIRCUMSCRIBED", "CIRCONSCRIT"):
                self.mode = "CIRCUMSCRIBED"
                self.print_to_console("Mode : circonscrit à un cercle.")
                return True

            if cmd_text.isdigit() and 3 <= int(cmd_text) <= 1024:
                self.num_sides = int(cmd_text)
                self.set_prompt("Spécifiez le centre du polygone ou [Côté] :", ["Côté"])
                return True

            pt = self.parse_coordinate(cmd_text)
            if pt:
                return self.handle_canvas_click(pt)

            self.set_prompt("Spécifiez le centre du polygone ou [Côté] :", ["Côté"])
            return True

        if self.mode == "EDGE":
            last_pt = self.edge_pts[-1] if self.edge_pts else None
            pt = self.parse_coordinate(cmd_text, last_pt)
            if pt:
                return self.handle_canvas_click(pt)
            return False

        if self.center is not None:
            if upper_cmd in ("I", "INSCRIBED", "INSCRIT"):
                self.mode = "INSCRIBED"
                self.set_prompt("Spécifiez le rayon du cercle :")
                self.print_to_console("Inscrit dans un cercle.")
                return True
            elif upper_cmd in ("C", "CIRCUMSCRIBED", "CIRCONSCRIT"):
                self.mode = "CIRCUMSCRIBED"
                self.set_prompt("Spécifiez le rayon du cercle :")
                self.print_to_console("Circonscrit à un cercle.")
                return True

            try:
                r_val = float(cmd_text)
                if r_val > 0:
                    return self._commit_typed_radius(r_val)
            except ValueError:
                pass

            pt = self.parse_coordinate(cmd_text, self.center)
            if pt:
                return self.handle_canvas_click(pt)

        return False

    def _commit_typed_radius(self, r_m: float) -> bool:
        """Regular polygon from a typed radius in metres (true metric polygon on a geographic canvas)."""
        c = self.center
        r_vertex = r_m / math.cos(math.pi / self.num_sides) if self.mode == "CIRCUMSCRIBED" else r_m
        pts = []
        for i in range(self.num_sides):
            ang = (2.0 * math.pi * i) / self.num_sides
            pts.append(self.metric_point(c, r_vertex * math.cos(ang), r_vertex * math.sin(ang)))
        pts.append(pts[0])
        geom = QgsGeometry.fromPolygonXY([pts])
        attrs = {"Entity_Type": "LWPOLYLINE", "Cad_Type": "POLYGON", "Sides": self.num_sides, "Mode": self.mode}
        self.add_geom(geom, f"CAD Polygon ({self.num_sides} sides)", attributes=attrs)
        self.print_to_console(f"Polygone créé ({self.num_sides} côtés, {self.mode}, rayon={r_m:.2f}).")
        return self.commit()

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self._last_cursor_pt = point

        if self.mode == "EDGE":
            self.edge_pts.append(point)
            if len(self.edge_pts) == 1:
                self.set_prompt("Spécifiez la seconde extrémité du côté :")
                self.print_to_console(f"Extrémité 1 : {point.x():.3f}, {point.y():.3f}")
                return True
            elif len(self.edge_pts) >= 2:
                e1, e2 = self.edge_pts[0], self.edge_pts[1]
                s = GeometryUtils.distance(e1, e2)
                if s < 1e-9:
                    self.print_to_console("La longueur du côté ne peut pas être nulle.")
                    self.edge_pts.pop()
                    return False
                alpha = 2.0 * math.pi / self.num_sides
                beta = math.atan2(e2.y() - e1.y(), e2.x() - e1.x())
                pts = [e1, e2]
                curr = e2
                for i in range(1, self.num_sides - 1):
                    turn = beta + i * alpha
                    curr = QgsPointXY(curr.x() + s * math.cos(turn), curr.y() + s * math.sin(turn))
                    pts.append(curr)
                pts.append(pts[0])
                geom = QgsGeometry.fromPolygonXY([pts])
                attrs = {"Entity_Type": "LWPOLYLINE", "Cad_Type": "POLYGON", "Sides": self.num_sides, "Mode": "EDGE"}
                self.add_geom(geom, f"CAD Polygon ({self.num_sides} sides, Edge)", attributes=attrs)
                self.print_to_console(f"Polygone créé (mode côté, {self.num_sides} côtés).")
                return self.commit()

        if self.center is None:
            self.center = point
            self.set_prompt("Entrez une option [Inscrit/Circonscrit] <Inscrit> :", ["Inscrit", "Circonscrit"])
            self.print_to_console(f"Centre : {point.x():.3f}, {point.y():.3f}.")
            return True

        c = self.center
        dist = GeometryUtils.distance(c, point)
        if dist < 1e-9:
            self.print_to_console("Rayon nul : choisissez un point différent du centre.")
            return False

        base_angle = math.atan2(point.y() - c.y(), point.x() - c.x())
        if self.mode == "CIRCUMSCRIBED":
            r_vertex = dist / math.cos(math.pi / self.num_sides)
        else:
            r_vertex = dist

        pts = []
        for i in range(self.num_sides):
            ang = base_angle + (2.0 * math.pi * i) / self.num_sides
            pts.append(QgsPointXY(c.x() + r_vertex * math.cos(ang), c.y() + r_vertex * math.sin(ang)))
        pts.append(pts[0])

        geom = QgsGeometry.fromPolygonXY([pts])
        attrs = {"Entity_Type": "LWPOLYLINE", "Cad_Type": "POLYGON", "Sides": self.num_sides, "Mode": self.mode}
        self.add_geom(geom, f"CAD Polygon ({self.num_sides} sides)", attributes=attrs)
        self.print_to_console(f"Polygone créé ({self.num_sides} côtés, {self.mode}, rayon={dist:.2f}).")
        return self.commit()

    def handle_mouse_move(self, point: QgsPointXY):
        self._last_cursor_pt = point
        if not self.rubber_band:
            return

        if self.mode == "EDGE" and len(self.edge_pts) == 1:
            e1 = self.edge_pts[0]
            e2 = point
            s = GeometryUtils.distance(e1, e2)
            if s > 1e-4:
                alpha = 2.0 * math.pi / self.num_sides
                beta = math.atan2(e2.y() - e1.y(), e2.x() - e1.x())
                pts = [e1, e2]
                curr = e2
                for i in range(1, self.num_sides - 1):
                    turn = beta + i * alpha
                    curr = QgsPointXY(curr.x() + s * math.cos(turn), curr.y() + s * math.sin(turn))
                    pts.append(curr)
                pts.append(pts[0])
                self.rubber_band.setToGeometry(QgsGeometry.fromPolygonXY([pts]), None)
            return

        if self.center is not None:
            c = self.center
            dist = GeometryUtils.distance(c, point)
            if dist > 1e-4:
                base_angle = math.atan2(point.y() - c.y(), point.x() - c.x())
                r_vertex = dist / math.cos(math.pi / self.num_sides) if self.mode == "CIRCUMSCRIBED" else dist
                pts = []
                for i in range(self.num_sides):
                    ang = base_angle + (2.0 * math.pi * i) / self.num_sides
                    pts.append(QgsPointXY(c.x() + r_vertex * math.cos(ang), c.y() + r_vertex * math.sin(ang)))
                pts.append(pts[0])
                self.rubber_band.setToGeometry(QgsGeometry.fromPolygonXY([pts]), None)

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


# =============================================================================
# ELLIPSE COMMAND
# =============================================================================
class EllipseCommand(CadCommand):
    """
    AutoCAD 'ELLIPSE' / 'EL' command.
    Supports:
    - Axis endpoints mode (default)
    - Center and 2 axes mode (C)
    """

    NAME = "ELLIPSE"
    DESCRIPTION = "Draw an ellipse (Axis Endpoints or Center)"
    ALIASES = ["EL", "ELLIPSE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.mode = "AXIS_ENDPOINTS"  # 'AXIS_ENDPOINTS', 'CENTER', or 'ARC'
        self.is_arc: bool = False
        self.start_ang: float = 0.0
        self.end_ang: float = 360.0
        self.arc_step: int = 0
        self.pending_c: Optional[QgsPointXY] = None
        self.pending_m: Optional[QgsPointXY] = None
        self.pending_rmajor: float = 0.0
        self.pending_rminor: float = 0.0
        self.pts: List[QgsPointXY] = []
        self._last_cursor_pt: Optional[QgsPointXY] = None

    def start(self):
        super().start()
        self.mode = "AXIS_ENDPOINTS"
        self.is_arc = False
        self.start_ang = 0.0
        self.end_ang = 360.0
        self.arc_step = 0
        self.pending_c = None
        self.pending_m = None
        self.pending_rmajor = 0.0
        self.pending_rminor = 0.0
        self.pts = []
        self._last_cursor_pt = None
        self.init_rubber_band(GEOM_POLYGON)
        self.set_prompt("ELLIPSE Spécifiez l'extrémité de l'axe de l'ellipse ou [Arc/Centre] :", ["Arc", "Centre"])

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        upper_cmd = cmd_text.upper()

        if self.arc_step == 1:
            try:
                self.start_ang = float(cmd_text) if cmd_text else 0.0
            except ValueError:
                self.start_ang = 0.0
            self.arc_step = 2
            self.set_prompt("Spécifiez l'angle final <360.0> :")
            return True
        elif self.arc_step == 2:
            try:
                self.end_ang = float(cmd_text) if cmd_text else 360.0
            except ValueError:
                self.end_ang = 360.0
            self.arc_step = 3
            return self._commit_ellipse(self.pending_c, self.pending_m, self.pending_rmajor, self.pending_rminor)

        if not cmd_text:
            self.cancel()
            return True

        if not self.pts and upper_cmd in ("A", "ARC"):
            self.is_arc = True
            self.set_prompt("Spécifiez l'extrémité de l'axe de l'arc elliptique ou [Centre] :", ["Centre"])
            return True

        if not self.pts and upper_cmd in ("C", "CENTER", "CENTRE"):
            self.mode = "CENTER"
            self.set_prompt("Spécifiez le centre de l'ellipse :")
            return True

        last_pt = self.pts[-1] if self.pts else None
        pt = self.parse_coordinate(cmd_text, last_pt)
        if pt:
            return self.handle_canvas_click(pt)

        # In step 3 (distance to second axis), numeric distance may be given directly
        if (self.mode == "AXIS_ENDPOINTS" and len(self.pts) == 2) or (self.mode == "CENTER" and len(self.pts) == 2):
            try:
                r_minor = float(cmd_text)
                if r_minor > 0:
                    return self._commit_ellipse_with_minor(r_minor)
            except ValueError:
                pass

        self.print_to_console(f"Coordonnée ou option invalide « {cmd_text} ».")
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self._last_cursor_pt = point
        if self.arc_step in (1, 2) and self.pending_c is not None:
            # start / end angle of an elliptical arc picked on screen (relative to the major axis)
            rot = math.atan2(self.pending_m.y() - self.pending_c.y(), self.pending_m.x() - self.pending_c.x())
            ang = math.degrees(math.atan2(point.y() - self.pending_c.y(), point.x() - self.pending_c.x()) - rot) % 360.0
            return self.handle_input(f"{ang:.6f}")
        self.pts.append(point)

        if self.mode == "CENTER":
            if len(self.pts) == 1:
                self.set_prompt("Spécifiez l'extrémité de l'axe :")
                self.print_to_console(f"Centre : {point.x():.3f}, {point.y():.3f}")
                return True
            elif len(self.pts) == 2:
                self.set_prompt("Spécifiez la distance à l'autre axe :")
                self.print_to_console(f"Extrémité du grand axe : {point.x():.3f}, {point.y():.3f}")
                return True
            elif len(self.pts) >= 3:
                c = self.pts[0]
                m = self.pts[1]
                r_major = GeometryUtils.distance(c, m)
                r_minor = GeometryUtils.distance(c, point) or (r_major * 0.5)
                return self._commit_ellipse(c, m, r_major, r_minor)

        else:  # AXIS_ENDPOINTS
            if len(self.pts) == 1:
                self.set_prompt("Spécifiez l'autre extrémité de l'axe :")
                self.print_to_console(f"Extrémité d'axe 1 : {point.x():.3f}, {point.y():.3f}")
                return True
            elif len(self.pts) == 2:
                self.set_prompt("Spécifiez la distance à l'autre axe :")
                self.print_to_console(f"Extrémité d'axe 2 : {point.x():.3f}, {point.y():.3f}")
                return True
            elif len(self.pts) >= 3:
                p1, p2 = self.pts[0], self.pts[1]
                c = GeometryUtils.midpoint(p1, p2)
                r_major = GeometryUtils.distance(p1, p2) / 2.0
                # Distance from axis line to point 3
                res = GeometryUtils.project_point_on_segment(point, p1, p2)
                proj = res[0] if isinstance(res, tuple) else res
                r_minor = GeometryUtils.distance(point, proj) if proj else GeometryUtils.distance(c, point)
                if r_minor < 1e-9:
                    r_minor = r_major * 0.5
                return self._commit_ellipse(c, p2, r_major, r_minor)

        return False

    def _commit_ellipse_with_minor(self, r_minor: float) -> bool:
        if self.mode == "CENTER" and len(self.pts) == 2:
            c = self.pts[0]
            m = self.pts[1]
            r_major = GeometryUtils.distance(c, m)
            return self._commit_ellipse(c, m, r_major, r_minor)
        elif self.mode == "AXIS_ENDPOINTS" and len(self.pts) == 2:
            p1, p2 = self.pts[0], self.pts[1]
            c = GeometryUtils.midpoint(p1, p2)
            r_major = GeometryUtils.distance(p1, p2) / 2.0
            return self._commit_ellipse(c, p2, r_major, r_minor)
        return False

    def _commit_ellipse(self, c: QgsPointXY, m: QgsPointXY, r_major: float, r_minor: float) -> bool:
        if r_major < 1e-9 or r_minor < 1e-9:
            self.print_to_console("Ellipse dégénérée (rayon nul).")
            self.cancel()
            return False

        if self.is_arc and self.arc_step == 0:
            self.pending_c = c
            self.pending_m = m
            self.pending_rmajor = r_major
            self.pending_rminor = r_minor
            self.arc_step = 1
            self.set_prompt("Spécifiez l'angle de départ <0.0> :")
            return True

        rot = math.atan2(m.y() - c.y(), m.x() - c.x())
        pts = []
        if self.is_arc:
            a_start = math.radians(self.start_ang)
            a_end = math.radians(self.end_ang)
            sweep = (a_end - a_start) % (2.0 * math.pi)
            if sweep <= 1e-9:
                sweep = 2.0 * math.pi
            steps = max(12, int(72 * (sweep / (2.0 * math.pi))))
            for i in range(steps + 1):
                ang = a_start + (sweep * i) / steps
                lx = r_major * math.cos(ang)
                ly = r_minor * math.sin(ang)
                x = c.x() + lx * math.cos(rot) - ly * math.sin(rot)
                y = c.y() + lx * math.sin(rot) + ly * math.cos(rot)
                pts.append(QgsPointXY(x, y))
            geom = QgsGeometry.fromPolylineXY(pts)
            attrs = {
                "Entity_Type": "ELLIPSE",
                "Cad_Type": "ELLIPSE",
                "Is_Arc": 1,
                "Center_X": c.x(),
                "Center_Y": c.y(),
                "Major_R": r_major,
                "Minor_R": r_minor,
                "Start_Angle": self.start_ang,
                "End_Angle": self.end_ang,
                "Rotation": math.degrees(rot),
            }
            self.add_geom(geom, "CAD Elliptical Arc", attributes=attrs)
            self.print_to_console(f"Arc elliptique créé ({self.start_ang:.1f}° à {self.end_ang:.1f}°).")
            return self.commit()
        else:
            segments = 72
            for i in range(segments):
                ang = (2.0 * math.pi * i) / segments
                lx = r_major * math.cos(ang)
                ly = r_minor * math.sin(ang)
                x = c.x() + lx * math.cos(rot) - ly * math.sin(rot)
                y = c.y() + lx * math.sin(rot) + ly * math.cos(rot)
                pts.append(QgsPointXY(x, y))
            pts.append(pts[0])

            geom = QgsGeometry.fromPolygonXY([pts])
            attrs = {
                "Entity_Type": "ELLIPSE",
                "Cad_Type": "ELLIPSE",
                "Center_X": c.x(),
                "Center_Y": c.y(),
                "Major_R": r_major,
                "Minor_R": r_minor,
                "Rotation": math.degrees(rot),
            }
            self.add_geom(geom, "CAD Ellipse", attributes=attrs)
            self.print_to_console(f"Ellipse créée (grand axe={r_major:.2f}, petit axe={r_minor:.2f}).")
            return self.commit()

    def handle_mouse_move(self, point: QgsPointXY):
        self._last_cursor_pt = point
        if not self.rubber_band:
            return

        if len(self.pts) == 1:
            self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([self.pts[0], point]), None)
            return

        if len(self.pts) == 2:
            if self.mode == "CENTER":
                c = self.pts[0]
                m = self.pts[1]
                r_major = GeometryUtils.distance(c, m)
                r_minor = GeometryUtils.distance(c, point) or (r_major * 0.5)
            else:
                p1, p2 = self.pts[0], self.pts[1]
                c = GeometryUtils.midpoint(p1, p2)
                r_major = GeometryUtils.distance(p1, p2) / 2.0
                res = GeometryUtils.project_point_on_segment(point, p1, p2)
                proj = res[0] if isinstance(res, tuple) else res
                r_minor = GeometryUtils.distance(point, proj) if proj else GeometryUtils.distance(c, point)
                if r_minor < 1e-9:
                    r_minor = r_major * 0.5

            if r_major > 1e-4 and r_minor > 1e-4:
                rot = math.atan2(self.pts[1].y() - c.y(), self.pts[1].x() - c.x())
                pts = []
                segments = 48
                for i in range(segments):
                    ang = (2.0 * math.pi * i) / segments
                    lx = r_major * math.cos(ang)
                    ly = r_minor * math.sin(ang)
                    x = c.x() + lx * math.cos(rot) - ly * math.sin(rot)
                    y = c.y() + lx * math.sin(rot) + ly * math.cos(rot)
                    pts.append(QgsPointXY(x, y))
                pts.append(pts[0])
                self.rubber_band.setToGeometry(QgsGeometry.fromPolygonXY([pts]), None)

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


# =============================================================================
# HATCH COMMAND
# =============================================================================
class HatchCommand(CadCommand):
    """
    AutoCAD 'HATCH' / 'H' command.
    Supports:
    - Pre-selected entities hatching
    - Interactive boundary picking inside closed polygons / polylines
    - Associative hatching attributes
    - Vector patterns (ANSI31, ANSI32, ANSI37, GRID, HORIZONTAL, VERTICAL) and SOLID fill
    - Interactive pattern, scale, and angle adjustment
    """

    NAME = "HATCH"
    DESCRIPTION = "Fill an enclosed area or selected objects with a hatch pattern"
    ALIASES = ["H", "HATCH", "BHATCH"]

    PATTERN_SPECS = {
        "SOLID": {"type": "solid"},
        "ANSI31": {"type": "line", "angle": 45.0, "distance": 3.0, "width": 0.3},
        "ANSI32": {"type": "line", "angle": 45.0, "distance": 2.0, "width": 0.3, "double": True},
        "ANSI37": {"type": "cross", "angle": 45.0, "distance": 4.0, "width": 0.25},
        "GRID": {"type": "cross", "angle": 0.0, "distance": 5.0, "width": 0.25},
        "HORIZONTAL": {"type": "line", "angle": 0.0, "distance": 3.0, "width": 0.3},
        "VERTICAL": {"type": "line", "angle": 90.0, "distance": 3.0, "width": 0.3},
    }

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.pattern_name = "ANSI31"
        self.scale = 5.0
        self.angle_offset = 0.0

    def _build_hatch_lines(self, boundary_canvas: QgsGeometry) -> List[QgsGeometry]:
        """Vector hatch line generator for compatibility with tests and callers."""
        return self._make_lines(boundary_canvas)

    @staticmethod
    def _boundary_polygon(geom: QgsGeometry) -> Optional[QgsGeometry]:
        """Convert geometry to a polygon usable as hatch boundary."""
        if geom is None or geom.isNull() or geom.isEmpty():
            return None
        if geom.type() == GEOM_POLYGON:
            return geom
        if geom.type() == GEOM_LINE:
            lines = geom.asMultiPolyline() if geom.isMultipart() else [geom.asPolyline()]
            rings = [pl for pl in lines if len(pl) >= 4 and pl[0] == pl[-1]]
            if not rings:
                return None
            polys = [QgsGeometry.fromPolygonXY([r]) for r in rings]
            polys = [p for p in polys if p is not None and not p.isNull()]
            if not polys:
                return None
            return polys[0] if len(polys) == 1 else QgsGeometry.collectGeometry(polys)
        return None

    def _make_lines(self, boundary_canvas: QgsGeometry) -> List[QgsGeometry]:
        """Generate vector hatch lines clipped to boundary in canvas CRS."""
        from ..styles_layout.hatch_styles import CadHatchManager
        # Geographic canvas: hatch in a local metre frame so spacing and angles are true on the ground
        origin = boundary_canvas.boundingBox().center()
        geom = self.to_metric_geom(boundary_canvas, origin)

        bbox = geom.boundingBox()
        pat = CadHatchManager.PATTERNS.get(self.pattern_name.upper(), CadHatchManager.PATTERNS["ANSI31"])
        spacing = max(1.0, pat.get("distance", 3.0) * max(0.2, self.scale))
        diag = math.hypot(bbox.width(), bbox.height())
        scale = self.scale
        if diag / spacing > 1500:
            scale = self.scale * (diag / spacing) / 1500.0

        lines = CadHatchManager.generate_hatch_lines(geom, pattern_name=self.pattern_name, scale=scale, angle_offset=self.angle_offset)
        if not self.is_geographic():
            return lines
        return [self.from_metric_geom(QgsGeometry(ln), origin) for ln in lines]

    def _hatch_boundaries(self, boundaries: List[QgsGeometry]) -> int:
        """Create hatch features for the boundaries in the target or CAD layer."""
        attrs = {
            "Entity_Type": "HATCH",
            "Cad_Type": "HATCH",
            "Layer": "HATCH",
            "Color": "#888888",
            "Pattern": self.pattern_name.upper(),
            "Scale": self.scale,
            "Angle": self.angle_offset,
            "Associative": 1,
        }
        count = 0
        mgr = getattr(self.plugin, "transaction_manager", None)
        if mgr is None:
            return 0

        if self.pattern_name.upper() == "SOLID":
            poly_layer = mgr.get_or_create_cad_layer("Polygon", preferred=self.get_target_layer())
            if poly_layer is None:
                return 0
            with self.edit_group([poly_layer], "CAD Hatch Pattern (SOLID)"):
                for b in boundaries:
                    if self.add_geom(b, "CAD Hatch Pattern (SOLID)", attributes=attrs, layer=poly_layer):
                        count += 1
            return count

        line_layer = mgr.get_or_create_cad_layer("LineString", preferred=self.get_target_layer())
        if line_layer is None:
            return 0
        with self.edit_group([line_layer], f"CAD Hatch Pattern ({self.pattern_name})"):
            for b in boundaries:
                for line_geom in self._make_lines(b):
                    if self.add_geom(line_geom, f"CAD Hatch Pattern ({self.pattern_name})", attributes=attrs, layer=line_layer):
                        count += 1
        return count

    def start(self):
        super().start()
        layer = self.get_target_layer()

        # Check for pre-selected features to hatch immediately
        if layer and layer.selectedFeatureCount() > 0:
            selected = layer.selectedFeatures()
            boundaries = []
            for f in selected:
                b = self._boundary_polygon(self.geom_to_canvas(layer, f.geometry()))
                if b is not None:
                    boundaries.append(b)
            count = self._hatch_boundaries(boundaries) if boundaries else 0
            if count:
                self.print_to_console(f"Hachures {self.pattern_name} générées sur {len(boundaries)} entité(s) ({count} éléments).")
            else:
                self.print_to_console("Aucune entité fermée (polygone ou contour fermé) dans la sélection.")
            return self.commit()

        self._update_prompt()
        self.print_to_console(f"HATCH ({self.pattern_name}, échelle={self.scale:.1f}). Cliquez dans une zone fermée ou sélectionnez un contour.")

    def _update_prompt(self):
        opts = ["Motif", "Échelle", "Angle"]
        self.set_prompt(f"HACHURES Spécifiez un point interne ou [Motif/Échelle/Angle] <{self.pattern_name}> :", opts)

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        if not t:
            return self.commit()

        upper_t = t.upper()
        from ..styles_layout.hatch_styles import CadHatchManager
        available_patterns = CadHatchManager.list_available_patterns()

        if upper_t in available_patterns:
            self.pattern_name = upper_t
            self.print_to_console(f"Motif de hachures défini à '{self.pattern_name}'. Cliquez dans un contour fermé:")
            self._update_prompt()
            return True

        if upper_t in ("P", "PATTERN", "MOTIF"):
            self.print_to_console(f"Motifs disponibles : {', '.join(available_patterns)}. Tapez le nom du motif :")
            self.set_prompt(f"HACHURES Entrez le nom du motif <{self.pattern_name}> :")
            return True

        if upper_t.startswith("S=") or upper_t in ("S", "SCALE", "ÉCHELLE", "ECHELLE"):
            parts = t.split("=")
            if len(parts) == 2:
                try:
                    self.scale = max(0.1, float(parts[1]))
                    self.print_to_console(f"Échelle des hachures définie à {self.scale:.2f}.")
                    self._update_prompt()
                    return True
                except ValueError:
                    pass
            self.print_to_console("Format d'échelle : S=10 ou entrez la valeur.")
            return True

        if upper_t.startswith("A=") or upper_t in ("A", "ANGLE"):
            parts = t.split("=")
            if len(parts) == 2:
                try:
                    self.angle_offset = float(parts[1])
                    self.print_to_console(f"Angle des hachures défini à {self.angle_offset:.1f}°.")
                    self._update_prompt()
                    return True
                except ValueError:
                    pass
            self.print_to_console("Format d'angle : A=45.")
            return True

        pt = self.parse_coordinate(t)
        if pt:
            return self.handle_canvas_click(pt)

        self.print_to_console(f"Option ou point invalide « {t} ». Entrée pour terminer.")
        return False

    def _find_boundary(self, point: QgsPointXY) -> Optional[QgsGeometry]:
        """Find the smallest closed boundary containing point."""
        layers: List[QgsVectorLayer] = []
        target = self.get_target_layer()
        if target is not None:
            layers.append(target)
        try:
            for lyr in (self.canvas.layers() if self.canvas else []):
                if isinstance(lyr, QgsVectorLayer) and lyr.isValid() and lyr is not target:
                    layers.append(lyr)
        except Exception:
            pass

        tol = self.pick_tolerance(5.0)
        best, best_area = None, None

        for lyr in layers:
            if lyr.geometryType() == GEOM_POINT:
                continue
            lp = self.point_to_layer(lyr, point)
            pg = QgsGeometry.fromPointXY(lp)
            rect = pg.boundingBox()
            rect.grow(tol if lyr.crs() == self.canvas_crs() else max(tol, 1e-9))
            for f in lyr.getFeatures(rect):
                b = self._boundary_polygon(self.geom_to_canvas(lyr, f.geometry()))
                if b is None:
                    continue
                cp = QgsGeometry.fromPointXY(point)
                if b.contains(cp) or b.intersects(cp):
                    a = b.area()
                    if best is None or a < best_area:
                        best, best_area = b, a
            if best is not None and lyr is target:
                break

        return best

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        boundary = self._find_boundary(point)
        if boundary is None:
            self.print_to_console("Aucun contour fermé trouvé au point cliqué. Cliquez à l'intérieur d'un polygone.")
            return False

        count = self._hatch_boundaries([boundary])
        if count:
            self.print_to_console(f"Hachures {self.pattern_name} créées ({count} éléments).")
            return self.commit()

        self.print_to_console("Impossible de générer des lignes de hachures sur ce contour.")
        return False

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


# =============================================================================
# REVCLOUD COMMAND
# =============================================================================
class RevcloudCommand(CadCommand):
    """
    AutoCAD 'REVCLOUD' command.
    Generates a continuous revision cloud consisting of sequential arc segments.
    Supports:
    - Polygonal guide vertices (clicking points, Enter or C to finish)
    - Rectangular bounding box cloud (R / Rectangular)
    - Minimum and maximum arc length configuration (A / Arc length)
    """

    NAME = "REVCLOUD"
    DESCRIPTION = "Creates a revision cloud consisting of continuous arcs"
    ALIASES = ["REVCLOUD", "REV"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.points: List[QgsPointXY] = []
        self.arc_length: float = 15.0
        self.mode: str = "POLYGONAL"  # 'POLYGONAL', 'RECTANGULAR', 'ARCLENGTH'
        self.rec_p1: Optional[QgsPointXY] = None
        self._last_cursor_pt: Optional[QgsPointXY] = None

    def start(self):
        super().start()
        self.points = []
        self.mode = "POLYGONAL"
        self.rec_p1 = None
        self._last_cursor_pt = None
        self.init_rubber_band(GEOM_LINE)
        # Adapt default arc length to canvas scale
        try:
            if self.canvas:
                mupp = float(self.canvas.mapUnitsPerPixel())
                if math.isfinite(mupp) and mupp > 0:
                    self.arc_length = max(1.0, mupp * 15.0)
        except Exception:
            pass
        self._update_prompt()
        self.print_to_console(f"NUAGE (longueur d'arc={self.arc_length:.1f}).")

    def _update_prompt(self):
        if not self.points:
            self.set_prompt(f"REVCLOUD Spécifiez le point de départ ou [Longueur d'arc/Rectangulaire] <{self.arc_length:.1f}> :", ["Longueur d'arc", "Rectangulaire"])
        else:
            self.set_prompt(f"Spécifiez le point suivant ou [Annuler/Clore] ({len(self.points)} points, Entrée pour fermer) :", ["Annuler", "Clore"])

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        upper_cmd = cmd_text.upper()

        if not cmd_text:
            if len(self.points) >= 3:
                return self._finish_cloud()
            elif len(self.points) >= 1:
                self.print_to_console("Au moins 3 sommets requis pour fermer le nuage de révision.")
                return False
            self.cancel()
            return True

        if upper_cmd in ("C", "CLOSE", "CLORE", "FERMER"):
            if len(self.points) >= 3:
                return self._finish_cloud()
            self.print_to_console("Au moins 3 sommets requis pour fermer le nuage de révision.")
            return False

        if upper_cmd in ("U", "UNDO", "ANNULER"):
            if self.points:
                removed = self.points.pop()
                self.print_to_console(f"Sommet supprimé à {removed.x():.3f}, {removed.y():.3f}")
                self._update_prompt()
                return True
            return False

        if not self.points:
            if upper_cmd in ("A", "ARCLENGTH", "ARC", "LONGUEUR D'ARC", "LONGUEUR"):
                self.mode = "ARCLENGTH"
                self.set_prompt(f"Spécifiez la longueur minimale d'arc <{self.arc_length:.2f}> :")
                return True
            elif upper_cmd in ("R", "RECTANGULAR", "REC", "RECTANGULAIRE"):
                self.mode = "RECTANGULAR"
                self.rec_p1 = None
                self.set_prompt("Spécifiez le premier coin du rectangle de révision :")
                return True

        if self.mode == "ARCLENGTH":
            try:
                val = float(cmd_text)
                if val > 0:
                    self.arc_length = val
                    self.print_to_console(f"Longueur d'arc définie à {self.arc_length:.2f}.")
                    self.mode = "POLYGONAL"
                    self._update_prompt()
                    return True
            except ValueError:
                pass
            self.mode = "POLYGONAL"
            self._update_prompt()
            return True

        if self.mode == "RECTANGULAR":
            last_pt = self.rec_p1
            pt = self.parse_coordinate(cmd_text, last_pt)
            if pt:
                return self.handle_canvas_click(pt)
            return False

        last_pt = self.points[-1] if self.points else None
        pt = self.parse_coordinate(cmd_text, last_pt)
        if pt:
            return self.handle_canvas_click(pt)

        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self._last_cursor_pt = point

        if self.mode == "RECTANGULAR":
            if self.rec_p1 is None:
                self.rec_p1 = point
                self.set_prompt("Spécifiez le coin opposé :")
                self.print_to_console(f"Premier coin: {point.x():.3f}, {point.y():.3f}")
                return True
            else:
                p1 = self.rec_p1
                p2 = point
                self.points = [
                    p1,
                    QgsPointXY(p2.x(), p1.y()),
                    p2,
                    QgsPointXY(p1.x(), p2.y()),
                ]
                return self._finish_cloud()

        self.points.append(point)
        self.print_to_console(f"Sommet {len(self.points)} : {point.x():.3f}, {point.y():.3f}")
        self._update_prompt()
        return True

    def _generate_arc_segments(self, ring_pts: List[QgsPointXY]) -> QgsCompoundCurve:
        """Alias for arc curve generation matching verification test protocol."""
        return self._generate_cloud_curve(ring_pts)

    def _generate_cloud_curve(self, ring_pts: List[QgsPointXY]) -> QgsCompoundCurve:
        curve = QgsCompoundCurve()
        n = len(ring_pts)
        # bulge outwards: for a counter-clockwise ring the outside is on the right-hand side
        area2 = sum(
            ring_pts[i].x() * ring_pts[(i + 1) % n].y() - ring_pts[(i + 1) % n].x() * ring_pts[i].y()
            for i in range(n)
        )
        side = -1.0 if area2 > 0 else 1.0
        for i in range(n):
            p_a = ring_pts[i]
            p_b = ring_pts[(i + 1) % n]
            dist = GeometryUtils.distance(p_a, p_b)
            if dist < 1e-6:
                continue
            m = max(1, int(round(dist / max(0.1, self.arc_length))))
            dx = (p_b.x() - p_a.x()) / dist
            dy = (p_b.y() - p_a.y()) / dist
            # Outward normal
            nx, ny = -dy * side, dx * side
            step_len = dist / m
            for j in range(m):
                sub_a = QgsPointXY(p_a.x() + j * step_len * dx, p_a.y() + j * step_len * dy)
                sub_b = QgsPointXY(p_a.x() + (j + 1) * step_len * dx, p_a.y() + (j + 1) * step_len * dy)
                sub_d = GeometryUtils.distance(sub_a, sub_b)
                h = sub_d * 0.28
                mid = GeometryUtils.midpoint(sub_a, sub_b)
                p_arc = QgsPointXY(mid.x() + h * nx, mid.y() + h * ny)
                cs = QgsCircularString()
                cs.setPoints([QgsPoint(sub_a), QgsPoint(p_arc), QgsPoint(sub_b)])
                curve.addCurve(cs)
        return curve

    def _finish_cloud(self) -> bool:
        if len(self.points) < 3:
            self.cancel()
            return False

        curve = self._generate_cloud_curve(self.points)
        geom = QgsGeometry(curve)
        attrs = {
            "Entity_Type": "REVCLOUD",
            "Cad_Type": "REVCLOUD",
            "Arc_Length": self.arc_length,
            "Vertices": len(self.points),
        }
        self.add_geom(geom, f"CAD Revision Cloud (Arc={self.arc_length:.1f})", attributes=attrs)
        self.print_to_console(f"Nuage de révision créé ({len(self.points)} sommets guides, arc={self.arc_length:.1f}).")
        return self.commit()

    def handle_mouse_move(self, point: QgsPointXY):
        self._last_cursor_pt = point
        if not self.rubber_band:
            return

        if self.mode == "RECTANGULAR" and self.rec_p1 is not None:
            p1 = self.rec_p1
            p2 = point
            rect_pts = [p1, QgsPointXY(p2.x(), p1.y()), p2, QgsPointXY(p1.x(), p2.y())]
            curve = self._generate_cloud_curve(rect_pts)
            try:
                self.rubber_band.setToGeometry(QgsGeometry(curve.curveToLine()), None)
            except Exception:
                self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY(rect_pts + [rect_pts[0]]), None)
            return

        if self.points:
            pts = list(self.points) + [point]
            if len(pts) >= 2:
                curve = self._generate_cloud_curve(pts)
                try:
                    self.rubber_band.setToGeometry(QgsGeometry(curve.curveToLine()), None)
                except Exception:
                    self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY(pts), None)

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


# =============================================================================
# POINT COMMAND
# =============================================================================
class PointCommand(CadCommand):
    """AutoCAD 'POINT' / 'PO' command: creates point entities at clicked or typed coordinates."""

    NAME = "POINT"
    DESCRIPTION = "Creates a point object at specified coordinates"
    ALIASES = ["PO", "POINT"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.count: int = 0

    def start(self):
        super().start()
        self.count = 0
        self.set_prompt("POINT Spécifiez un point (ou Entrée pour terminer) :")

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        if not cmd_text:
            return self.commit()
        pt = self.parse_coordinate(cmd_text)
        if pt is not None:
            return self.handle_canvas_click(pt)
        self.print_to_console(f"Point invalide « {cmd_text} ». Format : X,Y")
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        geom = QgsGeometry.fromPointXY(point)
        attrs = {
            "Entity_Type": "POINT",
            "Cad_Type": "POINT",
            "Layer": "0",
        }
        mgr = getattr(self.plugin, "transaction_manager", None)
        layer = self.get_target_layer()
        if mgr is not None:
            pt_layer = mgr.get_or_create_cad_layer("Point", preferred=layer)
            self.add_geom(geom, "CAD Point", attributes=attrs, layer=pt_layer)
        else:
            self.add_geom(geom, "CAD Point", attributes=attrs)
        self.count += 1
        self.print_to_console(f"Point {self.count} : ({point.x():.3f}, {point.y():.3f})")
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


# Re-export SplineCommand so it is discoverable from draw_commands
from .utility_commands import SplineCommand  # noqa: E402,F401  (compat re-export)
