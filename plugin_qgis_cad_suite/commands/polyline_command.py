# -*- coding: utf-8 -*-
"""
AutoCAD-like 'PLINE' / 'PL' command for QGIS CAD Suite.
Creates a continuous 2D polyline or polygon feature supporting:
- Sequential line segments and arc segments (tangent arc, 2nd point, center)
- Width / half-width options
- Close 'C' and Undo 'U' options
- Ortho / polar snapping and dynamic preview
"""

import math
from typing import List, Optional, Dict, Any
from qgis.core import (
    QgsPointXY,
    QgsPoint,
    QgsGeometry,
    QgsCompoundCurve,
    QgsLineString,
    QgsCircularString,
)

from .base_command import CadCommand, GEOM_LINE
from ..core.geometry_utils import GeometryUtils


class PolylineCommand(CadCommand):
    """
    AutoCAD 'PLINE' command implementation.
    Supports mixed line and arc segments, variable width, close, undo,
    and relative / polar coordinate parsing.
    """

    NAME = "PLINE"
    DESCRIPTION = "Draw continuous 2D polyline with line and arc segments"
    ALIASES = ["PL", "PLINE", "POLYLINE", "POLYLIGNE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.vertices: List[QgsPointXY] = []
        self.segments: List[Dict[str, Any]] = []
        self.closed: bool = False
        self.mode: str = "LINE"  # 'LINE' or 'ARC'
        self.arc_submode: Optional[str] = None  # None, 'SECOND', 'SECOND_END', 'CENTER', 'CENTER_END', 'RADIUS'
        self.arc_temp_pt: Optional[QgsPointXY] = None
        self.arc_temp_radius: float = 0.0
        self.current_width: float = 0.0
        self.start_width: float = 0.0
        self.end_width: float = 0.0
        self.width_step: int = 0  # 0: idle, 1: asking start width, 2: asking end width
        self._width_is_half: bool = False
        self._length_step: bool = False
        self._last_cursor_pt: Optional[QgsPointXY] = None

    @property
    def points(self) -> List[QgsPointXY]:
        """Alias for vertices so CadMapTool detects anchor for ortho/polar snapping."""
        return self.vertices

    def start(self):
        super().start()
        self.vertices = []
        self.segments = []
        self.closed = False
        self.mode = "LINE"
        self.arc_submode = None
        self.arc_temp_pt = None
        self.arc_temp_radius = 0.0
        self.width_step = 0
        self._width_is_half = False
        self._length_step = False
        self._last_cursor_pt = None
        self.init_rubber_band(GEOM_LINE)
        self.set_prompt("PLINE Spécifiez le point de départ :")

    def _update_prompt(self):
        if not self.vertices:
            self.set_prompt("PLINE Spécifiez le point de départ :")
            return

        has_close = len(self.vertices) >= 2
        if self.mode == "LINE":
            opts = ["Arc", "Clore", "Demi-largeur", "Longueur", "Annuler", "Largeur"] if has_close else ["Arc", "Demi-largeur", "Longueur", "Annuler", "Largeur"]
            self.set_prompt(f"Spécifiez le point suivant ou [{'/'.join(opts)}] :", opts)
        else:
            opts = ["Ligne", "Clore", "CEntre", "Rayon", "Second point", "Annuler", "Largeur"] if has_close else ["Ligne", "CEntre", "Rayon", "Second point", "Annuler", "Largeur"]
            self.set_prompt(f"Spécifiez le point final de l'arc ou [{'/'.join(opts)}] :", opts)

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()

        # Handle pending width / halfwidth prompt
        if self.width_step == 1:
            mult = 2.0 if self._width_is_half else 1.0
            try:
                self.start_width = max(0.0, float(cmd_text)) * mult
            except ValueError:
                self.start_width = self.current_width
            self.width_step = 2
            disp = self.start_width / mult
            label = "demi-largeur" if self._width_is_half else "largeur"
            self.set_prompt(f"Spécifiez la {label} finale <{disp:.4f}> :")
            return True
        elif self.width_step == 2:
            mult = 2.0 if self._width_is_half else 1.0
            try:
                self.end_width = (max(0.0, float(cmd_text)) * mult) if cmd_text else self.start_width
            except ValueError:
                self.end_width = self.start_width
            self.current_width = (self.start_width + self.end_width) / 2.0
            self.width_step = 0
            self._width_is_half = False
            self.print_to_console(f"Largeur de la polyligne : {self.current_width:.4f}.")
            self._update_prompt()
            return True

        # Handle pending Length prompt (extends along previous segment direction)
        if self._length_step:
            self._length_step = False
            try:
                dist = float(cmd_text)
                if dist > 0.0 and self.vertices:
                    p0 = self.vertices[-1]
                    ang = self._get_incoming_tangent_angle(p0)
                    pt = QgsPointXY(p0.x() + dist * math.cos(ang), p0.y() + dist * math.sin(ang))
                    return self.handle_canvas_click(pt)
            except ValueError:
                pass
            self.print_to_console(f"Longueur invalide « {cmd_text} ».")
            self._update_prompt()
            return False

        if not cmd_text:
            if len(self.vertices) >= 2:
                return self.commit()
            else:
                self.cancel()
                return True

        upper_cmd = cmd_text.upper()

        # Global command options
        if upper_cmd in ("U", "UNDO", "ANNULER"):
            return self._undo_vertex()
        elif upper_cmd in ("C", "CLOSE", "CLORE", "FERMER"):
            return self._close_polyline()
        elif upper_cmd in ("A", "ARC"):
            self.mode = "ARC"
            self.arc_submode = None
            self.print_to_console("Segments en arc.")
            self._update_prompt()
            return True
        elif upper_cmd in ("L", "LENGTH", "LEN", "LONGUEUR") and self.mode == "LINE" and self.vertices:
            self._length_step = True
            self.set_prompt("Spécifiez la longueur du segment :")
            return True
        elif upper_cmd in ("L", "LINE", "LIGNE"):
            self.mode = "LINE"
            self.arc_submode = None
            self.print_to_console("Segments droits.")
            self._update_prompt()
            return True
        elif upper_cmd in ("W", "WIDTH", "LARGEUR"):
            self._width_is_half = False
            self.width_step = 1
            self.set_prompt(f"Spécifiez la largeur de départ <{self.current_width:.4f}> :")
            return True
        elif upper_cmd in ("H", "HALFWIDTH", "DEMI-LARGEUR"):
            self._width_is_half = True
            self.width_step = 1
            self.set_prompt(f"Spécifiez la demi-largeur de départ <{self.current_width / 2.0:.4f}> :")
            return True

        # Arc sub-options
        if self.mode == "ARC":
            if upper_cmd in ("S", "SECOND", "SECOND PT", "SECOND POINT", "2ND"):
                self.arc_submode = "SECOND"
                self.set_prompt("Spécifiez le deuxième point de l'arc :")
                return True
            elif upper_cmd in ("CE", "CENTER", "CENTRE"):
                self.arc_submode = "CENTER"
                self.set_prompt("Spécifiez le centre de l'arc :")
                return True
            elif upper_cmd in ("R", "RADIUS", "RAYON"):
                self.arc_submode = "RADIUS"
                self.set_prompt("Spécifiez le rayon de l'arc :")
                return True

            if self.arc_submode == "SECOND":
                pt = self.parse_coordinate(cmd_text, self.vertices[-1] if self.vertices else None)
                if pt:
                    self.arc_temp_pt = pt
                    self.arc_submode = "SECOND_END"
                    self.set_prompt("Spécifiez le point final de l'arc :")
                    return True
                self.print_to_console(f"Deuxième point invalide « {cmd_text} ».")
                return False
            elif self.arc_submode == "SECOND_END":
                pt = self.parse_coordinate(cmd_text, self.arc_temp_pt)
                if pt and self.vertices and self.arc_temp_pt:
                    self._add_arc_3p(self.vertices[-1], self.arc_temp_pt, pt)
                    self.arc_submode = None
                    self.arc_temp_pt = None
                    return True
                self.print_to_console(f"Point final invalide « {cmd_text} ».")
                return False
            elif self.arc_submode == "CENTER":
                pt = self.parse_coordinate(cmd_text, self.vertices[-1] if self.vertices else None)
                if pt:
                    self.arc_temp_pt = pt
                    self.arc_submode = "CENTER_END"
                    self.set_prompt("Spécifiez le point final de l'arc :")
                    return True
                self.print_to_console(f"Centre invalide « {cmd_text} ».")
                return False
            elif self.arc_submode == "CENTER_END":
                pt = self.parse_coordinate(cmd_text, self.arc_temp_pt)
                if pt and self.vertices and self.arc_temp_pt:
                    self._add_arc_center(self.vertices[-1], self.arc_temp_pt, pt)
                    self.arc_submode = None
                    self.arc_temp_pt = None
                    return True
                self.print_to_console(f"Point final invalide « {cmd_text} ».")
                return False
            elif self.arc_submode == "RADIUS":
                try:
                    r = float(cmd_text)
                    if r > 0:
                        self.arc_temp_radius = r
                        self.arc_submode = "RADIUS_END"
                        self.set_prompt("Spécifiez le point final de l'arc :")
                        return True
                except ValueError:
                    pass
                self.print_to_console("Le rayon doit être un nombre positif.")
                return False
            elif self.arc_submode == "RADIUS_END":
                pt = self.parse_coordinate(cmd_text, self.vertices[-1] if self.vertices else None)
                if pt and self.vertices:
                    self._add_arc_radius(self.vertices[-1], pt, self.arc_temp_radius)
                    self.arc_submode = None
                    return True
                self.print_to_console(f"Point final invalide « {cmd_text} ».")
                return False

        # Direct distance entry: typing single float when at least 1 vertex exists in LINE mode
        if self.vertices and self.mode == "LINE":
            dde_pt = self.resolve_direct_distance(cmd_text, self.vertices[-1], self._last_cursor_pt)
            if dde_pt is not None:
                return self.handle_canvas_click(dde_pt)

        # Standard coordinate input
        last_pt = self.vertices[-1] if self.vertices else None
        pt = self.parse_coordinate(cmd_text, last_pt)
        if pt:
            return self.handle_canvas_click(pt)

        self.print_to_console(f"Point ou option invalide « {cmd_text} ».")
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self._last_cursor_pt = point

        if not self.vertices:
            self.vertices.append(point)
            self.print_to_console(f"Point de départ : {point.x():.3f}, {point.y():.3f}")
            self._update_prompt()
            return True

        if self.mode == "LINE":
            p0 = self.vertices[-1]
            if GeometryUtils.distance(p0, point) < 1e-12:
                return True
            self.segments.append({"type": "LINE", "p0": p0, "p1": point})
            self.vertices.append(point)
            self.print_to_console(f"Sommet {len(self.vertices)} (ligne) : {point.x():.3f}, {point.y():.3f}")
            self._update_prompt()
            return True
        else:
            # ARC mode: handle active submodes before falling back to tangent arc
            p0 = self.vertices[-1]
            if self.arc_submode == "SECOND":
                self.arc_temp_pt = point
                self.arc_submode = "SECOND_END"
                self.set_prompt("Spécifiez le point final de l'arc :")
                return True
            elif self.arc_submode == "SECOND_END" and self.arc_temp_pt is not None:
                self._add_arc_3p(p0, self.arc_temp_pt, point)
                self.arc_submode = None
                self.arc_temp_pt = None
                return True
            elif self.arc_submode == "CENTER":
                self.arc_temp_pt = point
                self.arc_submode = "CENTER_END"
                self.set_prompt("Spécifiez le point final de l'arc :")
                return True
            elif self.arc_submode == "CENTER_END" and self.arc_temp_pt is not None:
                self._add_arc_center(p0, self.arc_temp_pt, point)
                self.arc_submode = None
                self.arc_temp_pt = None
                return True
            elif self.arc_submode == "RADIUS_END":
                self._add_arc_radius(p0, point, self.arc_temp_radius)
                self.arc_submode = None
                return True
            if GeometryUtils.distance(p0, point) < 1e-12:
                return True
            self._add_tangent_arc(p0, point)
            self._update_prompt()
            return True

    def _get_incoming_tangent_angle(self, p0: QgsPointXY) -> float:
        """Calculate the tangent angle at the end of the previous segment."""
        if self.segments:
            last_seg = self.segments[-1]
            if last_seg["type"] == "LINE":
                return math.atan2(last_seg["p1"].y() - last_seg["p0"].y(), last_seg["p1"].x() - last_seg["p0"].x())
            elif last_seg["type"] == "ARC":
                c = last_seg["center"]
                p1 = last_seg["p1"]
                rx, ry = p1.x() - c.x(), p1.y() - c.y()
                # Tangent is perpendicular to radius vector in direction of sweep
                if last_seg.get("ccw", True):
                    return math.atan2(rx, -ry)
                else:
                    return math.atan2(-rx, ry)
        if self._last_cursor_pt and (self._last_cursor_pt.x() != p0.x() or self._last_cursor_pt.y() != p0.y()):
            return math.atan2(self._last_cursor_pt.y() - p0.y(), self._last_cursor_pt.x() - p0.x())
        return 0.0

    def _add_tangent_arc(self, p0: QgsPointXY, p1: QgsPointXY):
        theta = self._get_incoming_tangent_angle(p0)
        n = (-math.sin(theta), math.cos(theta))
        dx, dy = p1.x() - p0.x(), p1.y() - p0.y()
        d_dot_n = dx * n[0] + dy * n[1]

        if abs(d_dot_n) < 1e-9:
            # Collinear with tangent direction: fallback to line segment
            self.segments.append({"type": "LINE", "p0": p0, "p1": p1})
            self.vertices.append(p1)
            self.print_to_console(f"Arc colinéaire remplacé par un segment droit : {p1.x():.3f}, {p1.y():.3f}")
            return

        r_signed = (dx * dx + dy * dy) / (2.0 * d_dot_n)
        cx = p0.x() + r_signed * n[0]
        cy = p0.y() + r_signed * n[1]
        c = QgsPointXY(cx, cy)
        radius = abs(r_signed)
        ccw = r_signed > 0.0

        ang0 = math.atan2(p0.y() - cy, p0.x() - cx)
        ang1 = math.atan2(p1.y() - cy, p1.x() - cx)
        sweep = (ang1 - ang0) % (2.0 * math.pi) if ccw else (ang0 - ang1) % (2.0 * math.pi)
        if sweep <= 1e-9:
            sweep = 2.0 * math.pi
        mid_ang = (ang0 + sweep / 2.0) if ccw else (ang0 - sweep / 2.0)
        p_mid = QgsPointXY(cx + radius * math.cos(mid_ang), cy + radius * math.sin(mid_ang))

        self.segments.append({
            "type": "ARC",
            "p0": p0,
            "mid": p_mid,
            "p1": p1,
            "center": c,
            "radius": radius,
            "ccw": ccw,
        })
        self.vertices.append(p1)
        self.print_to_console(f"Sommet {len(self.vertices)} (arc, R={radius:.2f}) : {p1.x():.3f}, {p1.y():.3f}")

    def _add_arc_3p(self, p0: QgsPointXY, p_mid: QgsPointXY, p1: QgsPointXY):
        c = GeometryUtils.circumcenter(p0, p_mid, p1)
        if c is None:
            self.segments.append({"type": "LINE", "p0": p0, "p1": p1})
            self.vertices.append(p1)
            self.print_to_console("3 points alignés : segment droit ajouté.")
            return

        radius = GeometryUtils.distance(c, p0)
        # Determine CCW orientation via 2D cross product
        cross = (p_mid.x() - p0.x()) * (p1.y() - p0.y()) - (p_mid.y() - p0.y()) * (p1.x() - p0.x())
        ccw = cross > 0

        self.segments.append({
            "type": "ARC",
            "p0": p0,
            "mid": p_mid,
            "p1": p1,
            "center": c,
            "radius": radius,
            "ccw": ccw,
        })
        self.vertices.append(p1)
        self.print_to_console(f"Sommet {len(self.vertices)} (arc 3P) : {p1.x():.3f}, {p1.y():.3f}")
        self._update_prompt()

    def _add_arc_center(self, p0: QgsPointXY, c: QgsPointXY, p1: QgsPointXY):
        radius = GeometryUtils.distance(c, p0)
        ang0 = math.atan2(p0.y() - c.y(), p0.x() - c.x())
        ang1 = math.atan2(p1.y() - c.y(), p1.x() - c.x())
        sweep = (ang1 - ang0) % (2.0 * math.pi)
        mid_ang = ang0 + sweep / 2.0
        p_mid = QgsPointXY(c.x() + radius * math.cos(mid_ang), c.y() + radius * math.sin(mid_ang))
        # Project endpoint onto circle radius
        p1_on_circle = QgsPointXY(c.x() + radius * math.cos(ang1), c.y() + radius * math.sin(ang1))

        self.segments.append({
            "type": "ARC",
            "p0": p0,
            "mid": p_mid,
            "p1": p1_on_circle,
            "center": c,
            "radius": radius,
            "ccw": True,
        })
        self.vertices.append(p1_on_circle)
        self.print_to_console(f"Sommet {len(self.vertices)} (arc centre) : {p1_on_circle.x():.3f}, {p1_on_circle.y():.3f}")
        self._update_prompt()

    def _add_arc_radius(self, p0: QgsPointXY, p1: QgsPointXY, radius: float):
        d = GeometryUtils.distance(p0, p1)
        if d < 1e-12:
            self.print_to_console("Les points de départ et de fin de l'arc doivent être distincts.")
            return
        if d > 2.0 * radius:
            self.print_to_console(f"La distance entre les points ({d:.2f}) dépasse le diamètre ({2*radius:.2f}).")
            return
        h = math.sqrt(max(0.0, radius * radius - (d / 2.0) ** 2))
        mid = GeometryUtils.midpoint(p0, p1)
        dx, dy = (p1.x() - p0.x()) / d, (p1.y() - p0.y()) / d
        c = QgsPointXY(mid.x() - dy * h, mid.y() + dx * h)

        ang0 = math.atan2(p0.y() - c.y(), p0.x() - c.x())
        ang1 = math.atan2(p1.y() - c.y(), p1.x() - c.x())
        sweep = (ang1 - ang0) % (2.0 * math.pi)
        p_mid = QgsPointXY(c.x() + radius * math.cos(ang0 + sweep / 2.0), c.y() + radius * math.sin(ang0 + sweep / 2.0))

        self.segments.append({
            "type": "ARC",
            "p0": p0,
            "mid": p_mid,
            "p1": p1,
            "center": c,
            "radius": radius,
            "ccw": True,
        })
        self.vertices.append(p1)
        self.print_to_console(f"Sommet {len(self.vertices)} (arc rayon) : {p1.x():.3f}, {p1.y():.3f}")
        self._update_prompt()

    def handle_mouse_move(self, point: QgsPointXY):
        self._last_cursor_pt = point
        if not self.vertices or not self.rubber_band:
            return

        p0 = self.vertices[-1]
        preview_curve = QgsCompoundCurve()

        # Add existing committed segments
        for seg in self.segments:
            if seg["type"] == "LINE":
                preview_curve.addCurve(QgsLineString([QgsPoint(seg["p0"]), QgsPoint(seg["p1"])]))
            elif seg["type"] == "ARC":
                cs = QgsCircularString()
                cs.setPoints([QgsPoint(seg["p0"]), QgsPoint(seg["mid"]), QgsPoint(seg["p1"])])
                preview_curve.addCurve(cs)

        # Dynamic rubberband preview segment to cursor
        if GeometryUtils.distance(p0, point) > 1e-4:
            if self.mode == "LINE":
                preview_curve.addCurve(QgsLineString([QgsPoint(p0), QgsPoint(point)]))
            else:
                theta = self._get_incoming_tangent_angle(p0)
                n = (-math.sin(theta), math.cos(theta))
                dx, dy = point.x() - p0.x(), point.y() - p0.y()
                d_dot_n = dx * n[0] + dy * n[1]
                if abs(d_dot_n) > 1e-6:
                    r_signed = (dx * dx + dy * dy) / (2.0 * d_dot_n)
                    cx = p0.x() + r_signed * n[0]
                    cy = p0.y() + r_signed * n[1]
                    radius = abs(r_signed)
                    ccw = r_signed > 0.0
                    ang0 = math.atan2(p0.y() - cy, p0.x() - cx)
                    ang1 = math.atan2(point.y() - cy, point.x() - cx)
                    sweep = (ang1 - ang0) % (2.0 * math.pi) if ccw else (ang0 - ang1) % (2.0 * math.pi)
                    mid_ang = (ang0 + sweep / 2.0) if ccw else (ang0 - sweep / 2.0)
                    p_mid = QgsPointXY(cx + radius * math.cos(mid_ang), cy + radius * math.sin(mid_ang))
                    cs = QgsCircularString()
                    cs.setPoints([QgsPoint(p0), QgsPoint(p_mid), QgsPoint(point)])
                    preview_curve.addCurve(cs)
                else:
                    preview_curve.addCurve(QgsLineString([QgsPoint(p0), QgsPoint(point)]))

        try:
            line_rep = preview_curve.curveToLine()
            self.rubber_band.setToGeometry(QgsGeometry(line_rep), None)
        except Exception:
            # Fallback to simple polyline preview
            preview_pts = list(self.vertices) + [point]
            self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY(preview_pts), None)

    def _undo_vertex(self) -> bool:
        self.arc_submode = None
        self.arc_temp_pt = None
        self._length_step = False
        self.width_step = 0
        if self.segments:
            self.segments.pop()
            removed_pt = self.vertices.pop()
            self.print_to_console(f"Sommet supprimé en {removed_pt.x():.3f}, {removed_pt.y():.3f}")
            self._update_prompt()
            if self._last_cursor_pt and self.rubber_band:
                self.handle_mouse_move(self._last_cursor_pt)
            return True
        elif self.vertices:
            self.vertices.pop()
            self.clear_rubber_band()
            self.init_rubber_band(GEOM_LINE)
            self.set_prompt("PLINE Spécifiez le point de départ :")
            return True
        return False

    def _close_polyline(self) -> bool:
        if len(self.vertices) >= 2:
            self.closed = True
            return self.commit()
        self.print_to_console("Au moins 2 sommets sont nécessaires pour clore la polyligne.")
        return False

    def commit(self) -> bool:
        if len(self.vertices) < 2:
            self.cancel()
            return False

        has_arcs = any(seg.get("type") == "ARC" for seg in self.segments)

        if has_arcs:
            c = QgsCompoundCurve()
            for seg in self.segments:
                if seg["type"] == "LINE":
                    c.addCurve(QgsLineString([QgsPoint(seg["p0"]), QgsPoint(seg["p1"])]))
                elif seg["type"] == "ARC":
                    cs = QgsCircularString()
                    cs.setPoints([QgsPoint(seg["p0"]), QgsPoint(seg["mid"]), QgsPoint(seg["p1"])])
                    c.addCurve(cs)
            if self.closed:
                c.addCurve(QgsLineString([QgsPoint(self.vertices[-1]), QgsPoint(self.vertices[0])]))
            geom = QgsGeometry(c)
        else:
            pts = list(self.vertices)
            if self.closed and (pts[0] != pts[-1]):
                pts.append(pts[0])
            geom = QgsGeometry.fromPolylineXY(pts)

        attrs = {
            "Entity_Type": "LWPOLYLINE",
            "Cad_Type": "LWPOLYLINE",
            "Text": "",
            "Note": "",
            "Arrowhead": "None",
            "Width": self.current_width,
            "Start_Width": self.start_width,
            "End_Width": self.end_width,
            "Closed": 1 if self.closed else 0,
        }
        self.add_geom(geom, "CAD Polyline", attributes=attrs)

        self.clear_rubber_band()
        self.is_active = False
        self.print_to_console(f"PLINE terminée ({len(self.vertices)} sommets, largeur={self.current_width:.2f}).")
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True
