# -*- coding: utf-8 -*-
"""
AutoCAD-like 'LINE' / 'L' command for QGIS CAD Suite.
Supports interactive multi-segment drafting with rubberband preview,
relative and polar coordinate entry, direct distance entry, undo and close options.
"""

from typing import List, Optional
from qgis.core import QgsPointXY, QgsGeometry

from .base_command import CadCommand, GEOM_LINE
from ..core.geometry_utils import GeometryUtils


class LineCommand(CadCommand):
    """
    AutoCAD 'LINE' command implementation.
    Allows continuous drafting of line segments until Enter or Esc is pressed.
    """

    NAME = "LINE"
    DESCRIPTION = "Draw straight line segments"
    ALIASES = ["L", "LINE", "LIGNE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.points: List[QgsPointXY] = []
        self._segment_layers: list = []   # layer of each committed segment (for U/undo)
        self._last_cursor_pt: Optional[QgsPointXY] = None

    def start(self):
        super().start()
        self.points = []
        self._segment_layers = []
        self._last_cursor_pt = None
        self.init_rubber_band(GEOM_LINE)
        self.set_prompt("LIGNE Spécifiez le premier point :")

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        if not cmd_text:
            # Enter on empty input commits line or exits
            if len(self.points) >= 2:
                return self.commit()
            else:
                self.cancel()
                return True

        upper_cmd = cmd_text.upper()
        if upper_cmd in ("U", "UNDO", "A", "ANNULER"):
            return self._handle_undo()
        elif upper_cmd in ("C", "CLOSE", "CLORE", "FERMER"):
            return self._handle_close()

        # Direct distance entry: typing single float when at least 1 point exists
        if self.points:
            dde_pt = self.resolve_direct_distance(cmd_text, self.points[-1], self._last_cursor_pt)
            if dde_pt is not None:
                self._add_point(dde_pt)
                return True

        # Parse coordinates (absolute, relative @dx,dy, or polar dist<ang)
        last_pt = self.points[-1] if self.points else None
        pt = self.parse_coordinate(cmd_text, last_pt)
        if pt:
            self._add_point(pt)
            return True

        self.print_to_console(f"Point invalide « {cmd_text} ». Format : X,Y ou @dX,dY ou Dist<Angle")
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self._last_cursor_pt = point
        self._add_point(point)
        return True

    def handle_mouse_move(self, point: QgsPointXY) -> bool:
        self._last_cursor_pt = point
        if not self.points:
            return True
        if self.rubber_band:
            preview_geom = QgsGeometry.fromPolylineXY([self.points[-1], point])
            self.rubber_band.setToGeometry(preview_geom, None)
        return True

    def _add_point(self, pt: QgsPointXY):
        self.points.append(pt)
        self.print_to_console(f"Point {len(self.points)} : {pt.x():.3f}, {pt.y():.3f}")

        # When we have at least 2 points, commit intermediate segment
        if len(self.points) >= 2:
            self._commit_segment(self.points[-2], self.points[-1])
            self.set_prompt("Spécifiez le point suivant ou [Annuler/Clore] :", ["Annuler", "Clore"])
        else:
            self.set_prompt("Spécifiez le point suivant ou [Annuler] :", ["Annuler"])

    def _handle_undo(self) -> bool:
        if len(self.points) > 1:
            removed = self.points.pop()
            self._undo_last_segment()
            self.print_to_console(f"Point supprimé en {removed.x():.3f}, {removed.y():.3f}")
            if len(self.points) == 1:
                self.set_prompt("Spécifiez le point suivant ou [Annuler] :", ["Annuler"])
            else:
                self.set_prompt("Spécifiez le point suivant ou [Annuler/Clore] :", ["Annuler", "Clore"])
            if self._last_cursor_pt and self.rubber_band:
                self.handle_mouse_move(self._last_cursor_pt)
            return True
        elif len(self.points) == 1:
            self.points.clear()
            self.clear_rubber_band()
            self.init_rubber_band(GEOM_LINE)
            self.set_prompt("LIGNE Spécifiez le premier point :")
            return True
        return False

    def _undo_last_segment(self):
        """Undo the most recently committed segment so U really removes it from the layer."""
        if self._segment_layers:
            lyr = self._segment_layers.pop()
            mgr = getattr(self.plugin, "transaction_manager", None)
            if lyr is not None and mgr is not None and hasattr(mgr, "undo_last"):
                mgr.undo_last(lyr)

    def _handle_close(self) -> bool:
        if len(self.points) >= 3:
            self._commit_segment(self.points[-1], self.points[0])
            self.points.append(self.points[0])
            self.print_to_console("Ligne fermée.")
            return self.commit()
        self.print_to_console("Au moins 3 points sont nécessaires pour clore.")
        return False

    def _commit_segment(self, p1: QgsPointXY, p2: QgsPointXY):
        """Send segment to transaction manager with explicit LINE entity type."""
        if hasattr(self.plugin, "transaction_manager") and self.plugin.transaction_manager:
            if GeometryUtils.distance(p1, p2) < 1e-12:
                self._segment_layers.append(None)
                return
            geom = QgsGeometry.fromPolylineXY([p1, p2])
            attrs = {
                "Entity_Type": "LINE",
                "Cad_Type": "LINE",
                "Text": "",
                "Note": "",
                "Arrowhead": "None",
            }
            ok = self.add_geom(geom, "CAD Line Segment", attributes=attrs)
            self._segment_layers.append(self.plugin.transaction_manager.last_layer if ok else None)

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        self.print_to_console(f"LIGNE terminée ({len(self.points)} sommets).")
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True
