# -*- coding: utf-8 -*-
"""
AutoCAD-like 'CIRCLE' / 'C' command for QGIS CAD Suite.
Supports:
- Center-Radius (C,R)
- Center-Diameter (C,D)
- 2P (2 points defining diameter)
- 3P (3 points defining circumcircle)
- TTR (Tangent, Tangent, Radius)
Interactive dynamic rubberband preview and full coordinate parsing.
"""

from typing import Optional, List, Tuple
from qgis.core import QgsPointXY, QgsVectorLayer

from .base_command import CadCommand, GEOM_LINE
from ..core.geometry_utils import GeometryUtils


class CircleCommand(CadCommand):
    """
    AutoCAD 'CIRCLE' command implementation.
    """

    NAME = "CIRCLE"
    DESCRIPTION = "Draw circles using center and radius/diameter, 2P, 3P, or TTR"
    ALIASES = ["C", "CIRCLE", "CERCLE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.center: Optional[QgsPointXY] = None
        self.radius: float = 0.0
        self.radius_m: Optional[float] = None   # typed ground radius in metres (None = map units)
        self.mode = "RADIUS"  # 'RADIUS', 'DIAMETER', '2P', '3P', 'TTR'
        self.points_collected: List[QgsPointXY] = []
        self.ttr_step: int = 0  # 0: tan1, 1: tan2, 2: radius
        self.tan1_pt: Optional[QgsPointXY] = None
        self.tan1_seg: Optional[Tuple[QgsPointXY, QgsPointXY]] = None
        self.tan2_pt: Optional[QgsPointXY] = None
        self.tan2_seg: Optional[Tuple[QgsPointXY, QgsPointXY]] = None
        self._last_cursor_pt: Optional[QgsPointXY] = None

    def start(self):
        super().start()
        self.center = None
        self.radius = 0.0
        self.radius_m = None
        self.mode = "RADIUS"
        self.points_collected = []
        self.ttr_step = 0
        self.tan1_pt = None
        self.tan1_seg = None
        self.tan2_pt = None
        self.tan2_seg = None
        self._last_cursor_pt = None
        self.init_rubber_band(GEOM_LINE)
        self.set_prompt("CERCLE Spécifiez le centre du cercle ou [3P/2P/TTR (tangente tangente rayon)] :", ["3P", "2P", "TTR"])
        
    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        if not cmd_text:
            self.cancel()
            return True

        upper_cmd = cmd_text.upper()

        # Step 0: Mode selection before center point is placed
        if self.center is None and not self.points_collected and self.mode == "RADIUS":
            if upper_cmd in ("2P", "2"):
                self.mode = "2P"
                self.points_collected = []
                self.set_prompt("CERCLE Spécifiez la première extrémité du diamètre du cercle :")
                self.print_to_console("Mode 2P (2 points) : spécifiez la première extrémité.")
                return True
            elif upper_cmd in ("3P", "3"):
                self.mode = "3P"
                self.points_collected = []
                self.set_prompt("CERCLE Spécifiez le premier point du cercle :")
                self.print_to_console("Mode 3P (3 points) : spécifiez le premier point.")
                return True
            elif upper_cmd in ("TTR", "T", "TAN"):
                self.mode = "TTR"
                self.ttr_step = 0
                self.set_prompt("Spécifiez un point sur l'objet pour la première tangente :")
                self.print_to_console("Mode TTR (tangente, tangente, rayon) : spécifiez la première tangente.")
                return True

        # TTR radius input step
        if self.mode == "TTR" and self.ttr_step == 2:
            try:
                r_val = float(cmd_text)
                if r_val > 0:
                    return self._solve_and_commit_ttr(r_val, metric=True)
                self.print_to_console("Le rayon doit être positif.")
                return False
            except ValueError:
                # User may click or give two points for distance
                pt = self.parse_coordinate(cmd_text, self.tan2_pt)
                if pt and self.tan2_pt:
                    r_val = GeometryUtils.distance(self.tan2_pt, pt)
                    if r_val > 0:
                        return self._solve_and_commit_ttr(r_val)
            self.print_to_console(f"Rayon invalide « {cmd_text} ».")
            return False

        # Center-Diameter toggle
        if self.center is not None and self.mode in ("RADIUS", "DIAMETER"):
            if upper_cmd in ("D", "DIAMETER", "DIAMÈTRE", "DIAMETRE"):
                self.mode = "DIAMETER"
                self.set_prompt("Spécifiez le diamètre du cercle :")
                self.print_to_console("Mode diamètre activé.")
                return True
            elif upper_cmd in ("R", "RADIUS", "RAYON"):
                self.mode = "RADIUS"
                self.set_prompt("Spécifiez le rayon du cercle ou [Diamètre] :", ["Diamètre"])
                self.print_to_console("Mode rayon activé.")
                return True

            # Radius or Diameter numeric entry
            try:
                val = float(cmd_text)
                if val <= 0:
                    self.print_to_console("Le rayon / diamètre doit être positif.")
                    return False
                # typed in metres: kept as a true ground radius (metric circle on a geographic canvas)
                r_m = val if self.mode == "RADIUS" else (val / 2.0)
                kx, ky = self.local_scales(self.center)
                self.radius_m = r_m
                self.radius = r_m * (ky if self.is_geographic() else 1.0)
                return self.commit()
            except ValueError:
                pt = self.parse_coordinate(cmd_text, self.center)
                if pt:
                    self.radius_m = None
                    dist = GeometryUtils.distance(self.center, pt)
                    self.radius = dist if self.mode == "RADIUS" else (dist / 2.0)
                    return self.commit()

        # Coordinate input for 2P, 3P, TTR, or Center
        last_pt = self.points_collected[-1] if self.points_collected else None
        pt = self.parse_coordinate(cmd_text, last_pt)
        if pt:
            return self.handle_canvas_click(pt)

        self.print_to_console(f"Saisie invalide « {cmd_text} ».")
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self._last_cursor_pt = point

        if self.mode == "RADIUS" and self.center is None:
            self.center = point
            self.set_prompt("Spécifiez le rayon du cercle ou [Diamètre] :", ["Diamètre"])
            self.print_to_console(f"Centre : {point.x():.3f}, {point.y():.3f}")
            return True
        elif self.mode in ("RADIUS", "DIAMETER") and self.center is not None:
            dist = GeometryUtils.distance(self.center, point)
            if dist <= 1e-12:
                self.print_to_console("Le point doit être distinct du centre.")
                return False
            self.radius_m = None
            self.radius = dist if self.mode == "RADIUS" else (dist / 2.0)
            return self.commit()

        elif self.mode == "2P":
            self.points_collected.append(point)
            if len(self.points_collected) == 1:
                self.set_prompt("Spécifiez la seconde extrémité du diamètre du cercle :")
                self.print_to_console(f"2P point 1 : {point.x():.3f}, {point.y():.3f}")
                return True
            elif len(self.points_collected) >= 2:
                p1, p2 = self.points_collected[0], self.points_collected[1]
                if GeometryUtils.distance(p1, p2) <= 1e-12:
                    self.print_to_console("Les points doivent être distincts.")
                    self.points_collected.pop()
                    return False
                self.center = GeometryUtils.midpoint(p1, p2)
                self.radius = GeometryUtils.distance(p1, p2) / 2.0
                return self.commit()

        elif self.mode == "3P":
            self.points_collected.append(point)
            idx = len(self.points_collected)
            self.print_to_console(f"3P point {idx} : {point.x():.3f}, {point.y():.3f}")
            if idx == 1:
                self.set_prompt("Spécifiez le deuxième point du cercle :")
                return True
            elif idx == 2:
                self.set_prompt("Spécifiez le troisième point du cercle :")
                return True
            elif idx >= 3:
                p1, p2, p3 = self.points_collected[0], self.points_collected[1], self.points_collected[2]
                c = GeometryUtils.circumcenter(p1, p2, p3)
                if c is None:
                    self.print_to_console("3P : les trois points sont alignés. Spécifiez à nouveau le troisième point :")
                    self.points_collected.pop()
                    return False
                self.center = c
                self.radius = GeometryUtils.distance(c, p1)
                return self.commit()

        elif self.mode == "TTR":
            if self.ttr_step == 0:
                self.tan1_pt = point
                self.tan1_seg = self._find_tangent_segment(point)
                self.ttr_step = 1
                self.set_prompt("Spécifiez un point sur l'objet pour la seconde tangente :")
                self.print_to_console(f"Première tangente choisie près de ({point.x():.3f}, {point.y():.3f}).")
                return True
            elif self.ttr_step == 1:
                self.tan2_pt = point
                self.tan2_seg = self._find_tangent_segment(point)
                self.ttr_step = 2
                self.set_prompt("Spécifiez le rayon du cercle :")
                self.print_to_console(f"Seconde tangente choisie près de ({point.x():.3f}, {point.y():.3f}). Spécifiez le rayon.")
                return True

        return False

    def _find_tangent_segment(self, point: QgsPointXY) -> Tuple[QgsPointXY, QgsPointXY]:
        """Find the nearest line segment on existing layers to serve as tangent constraint."""
        best_seg = None
        best_d = float("inf")

        layers: List[QgsVectorLayer] = []
        tgt = self.get_target_layer()
        if tgt is not None:
            layers.append(tgt)
        if self.canvas is not None:
            for lyr in self.canvas.layers():
                if isinstance(lyr, QgsVectorLayer) and lyr.isValid() and lyr not in layers:
                    layers.append(lyr)

        for lyr in layers:
            f = self.pick_feature(lyr, point, pixels=15.0)
            if f is not None and f.hasGeometry():
                g = self.geom_to_canvas(lyr, f.geometry())
                verts = list(g.vertices())
                for i in range(len(verts) - 1):
                    p_a = QgsPointXY(verts[i].x(), verts[i].y())
                    p_b = QgsPointXY(verts[i+1].x(), verts[i+1].y())
                    res = GeometryUtils.project_point_on_segment(point, p_a, p_b)
                    if res is not None:
                        proj_pt = res[0] if isinstance(res, tuple) else res
                        d = GeometryUtils.distance(point, proj_pt)
                        if d < best_d:
                            best_d = d
                            best_seg = (p_a, p_b)
            if best_seg is not None and lyr is tgt:
                break

        if best_seg is not None:
            return best_seg

        # Fallback: infinite horizontal line through the click point
        return (QgsPointXY(point.x() - 1000.0, point.y()), QgsPointXY(point.x() + 1000.0, point.y()))

    def _solve_and_commit_ttr(self, radius: float, metric: bool = False) -> bool:
        """
        Solve for circle center tangent to both segments with given radius.
        metric=True: `radius` is a typed length in metres; on a geographic canvas the whole
        construction is solved in a local metre frame so the circle is metric on the ground.
        """
        if not self.tan1_seg or not self.tan2_seg or not self.tan1_pt or not self.tan2_pt:
            self.print_to_console("Tangentes manquantes.")
            self.cancel()
            return False

        origin = None
        t1_pt, t2_pt = self.tan1_pt, self.tan2_pt
        p1_a, p1_b = self.tan1_seg
        p2_a, p2_b = self.tan2_seg
        radius_m = radius if metric else None
        if metric and self.is_geographic():
            origin = self.tan1_pt
            conv = lambda q: self.to_metric_pt(q, origin)  # noqa: E731
            p1_a, p1_b, p2_a, p2_b = conv(p1_a), conv(p1_b), conv(p2_a), conv(p2_b)
            t1_pt, t2_pt = conv(t1_pt), conv(t2_pt)

        d1 = GeometryUtils.distance(p1_a, p1_b)
        d2 = GeometryUtils.distance(p2_a, p2_b)
        if d1 < 1e-9 or d2 < 1e-9:
            self.print_to_console("Longueur de segment tangent invalide.")
            return False

        u1 = ((p1_b.x() - p1_a.x()) / d1, (p1_b.y() - p1_a.y()) / d1)
        n1 = (-u1[1], u1[0])

        u2 = ((p2_b.x() - p2_a.x()) / d2, (p2_b.y() - p2_a.y()) / d2)
        n2 = (-u2[1], u2[0])

        best_center = None
        best_score = float("inf")

        for s1 in (+1.0, -1.0):
            for s2 in (+1.0, -1.0):
                off1_a = QgsPointXY(p1_a.x() + s1 * radius * n1[0], p1_a.y() + s1 * radius * n1[1])
                off1_b = QgsPointXY(p1_b.x() + s1 * radius * n1[0], p1_b.y() + s1 * radius * n1[1])

                off2_a = QgsPointXY(p2_a.x() + s2 * radius * n2[0], p2_a.y() + s2 * radius * n2[1])
                off2_b = QgsPointXY(p2_b.x() + s2 * radius * n2[0], p2_b.y() + s2 * radius * n2[1])

                inter = GeometryUtils.intersect_infinite_lines(off1_a, off1_b, off2_a, off2_b)
                if inter is not None:
                    # Score by proximity to user pick points
                    score = (
                        GeometryUtils.distance(inter, t1_pt) ** 2 +
                        GeometryUtils.distance(inter, t2_pt) ** 2
                    )
                    if score < best_score:
                        best_score = score
                        best_center = inter

        if best_center is not None:
            if origin is not None:
                best_center = self.from_metric_pt(best_center, origin)
            self.center = best_center
            self.radius_m = radius_m
            self.radius = radius_m * self.local_scales(best_center)[1] if (origin is not None) else radius
            self.print_to_console(f"Cercle TTR résolu : centre ({best_center.x():.3f}, {best_center.y():.3f}), R={radius:.3f}.")
            return self.commit()

        self.print_to_console("Aucun cercle n'existe pour ce rayon et ces tangentes.")
        return False

    def handle_mouse_move(self, point: QgsPointXY):
        self._last_cursor_pt = point
        if not self.rubber_band or not self.engine:
            return

        if self.mode in ("RADIUS", "DIAMETER") and self.center is not None:
            dist = GeometryUtils.distance(self.center, point)
            r = dist if self.mode == "RADIUS" else (dist / 2.0)
            if r > 1e-6:
                preview = self.engine.create_circle(self.center, r)
                self.rubber_band.setToGeometry(preview, None)

        elif self.mode == "2P" and len(self.points_collected) == 1:
            p1 = self.points_collected[0]
            r = GeometryUtils.distance(p1, point) / 2.0
            if r > 1e-6:
                mid = GeometryUtils.midpoint(p1, point)
                preview = self.engine.create_circle(mid, r)
                self.rubber_band.setToGeometry(preview, None)

        elif self.mode == "3P" and len(self.points_collected) == 2:
            p1, p2 = self.points_collected[0], self.points_collected[1]
            c = GeometryUtils.circumcenter(p1, p2, point)
            if c is not None:
                r = GeometryUtils.distance(c, p1)
                if r > 1e-6:
                    preview = self.engine.create_circle(c, r)
                    self.rubber_band.setToGeometry(preview, None)

    def commit(self) -> bool:
        if not self.center or self.radius <= 0:
            self.cancel()
            return False

        if self.radius_m is not None and self.is_geographic():
            circle_geom = self.metric_circle(self.center, self.radius_m)
        else:
            circle_geom = self.engine.create_circle(self.center, self.radius)
        shown_r = self.radius_m if self.radius_m is not None else self.radius
        attrs = {
            "Entity_Type": "CIRCLE",
            "Cad_Type": "CIRCLE",
            "Text": "",
            "Note": "",
            "Arrowhead": "None",
            "Radius": shown_r,
        }
        self.add_geom(circle_geom, f"CAD Circle (R={shown_r:.2f})", attributes=attrs)

        self.clear_rubber_band()
        self.is_active = False
        self.print_to_console(f"CERCLE terminé (centre : {self.center.x():.3f}, {self.center.y():.3f}, rayon : {shown_r:.3f}).")
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True
