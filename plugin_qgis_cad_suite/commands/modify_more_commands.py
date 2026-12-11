# -*- coding: utf-8 -*-
"""
Extended AutoCAD modification commands for QGIS CAD Suite:
MOVE, COPY, ERASE, TRIM, EXTEND, CHAMFER, ARRAY, EXPLODE, STRETCH.
"""

import math
from typing import Optional, List
from qgis.core import (
    QgsPointXY,
    QgsGeometry,
    QgsFeature,
    QgsRectangle,
    QgsVectorLayer,
)

from .base_command import CadCommand, SelectionCommand, GEOM_LINE, GEOM_POLYGON
from .modify_commands import _CornerCommand
from ..core.geometry_utils import GeometryUtils


class MoveCommand(SelectionCommand):
    """AutoCAD 'MOVE' / 'M' command: translate selected entities from base point."""

    NAME = "MOVE"
    LABEL = "MOVE"
    DESCRIPTION = "Move objects a specified distance in a specified direction"
    ALIASES = ["M", "MOVE", "DEPLACER"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.base_pt: Optional[QgsPointXY] = None
        self._last_mouse_pt: Optional[QgsPointXY] = None

    def start(self):
        self.base_pt = None
        self._last_mouse_pt = None
        super().start()

    def on_selection_ready(self):
        super().on_selection_ready()
        self.step = 0
        self.set_prompt("MOVE Spécifiez le point de base :")
        self.print_to_console(f"MOVE ({len(self.selected_fids)} objet(s) sélectionné(s)). Spécifiez le point de base :")

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        sel = self.selection_input(cmd_text)
        if sel is not None:
            return sel
        if self.step == 0:
            if not cmd_text:
                self.print_to_console("Spécifiez un point de base (cliquez ou entrez des coordonnées).")
                return False
            pt = self.parse_coordinate(cmd_text)
            if pt:
                return self.handle_canvas_click(pt)
            self.print_to_console("Coordonnées de point de base invalides.")
            return False

        elif self.step == 1 and self.base_pt:
            if not cmd_text:
                return self._apply_displacement(self.base_pt.x(), self.base_pt.y())

            pt = self.parse_coordinate(cmd_text, self.base_pt)
            if pt:
                dx = pt.x() - self.base_pt.x()
                dy = pt.y() - self.base_pt.y()
                return self._apply_displacement(dx, dy)

            # Direct distance entry
            try:
                dist = float(cmd_text.replace(",", "."))
                if math.isfinite(dist):
                    if self._last_mouse_pt:
                        ang = math.atan2(self._last_mouse_pt.y() - self.base_pt.y(),
                                         self._last_mouse_pt.x() - self.base_pt.x())
                    else:
                        ang = 0.0
                    dx = dist * math.cos(ang)
                    dy = dist * math.sin(ang)
                    return self._apply_displacement(dx, dy)
            except ValueError:
                pass

            self.print_to_console("Point de déplacement ou distance invalide.")
            return False
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        sel = self.selection_click(point)
        if sel is not None:
            return sel
        if self.step == 0:
            self.base_pt = point
            self.step = 1
            self.init_rubber_band()
            self.set_prompt("MOVE Spécifiez le second point (déplacement) :")
            self.print_to_console(f"Point de base : {point.x():.3f}, {point.y():.3f}")
            return True
        elif self.step == 1 and self.base_pt:
            dx = point.x() - self.base_pt.x()
            dy = point.y() - self.base_pt.y()
            return self._apply_displacement(dx, dy)
        return False

    def _apply_displacement(self, dx: float, dy: float) -> bool:
        layer, feats = self.target_features()
        if layer and feats:
            n = 0
            with self.edit_group([layer], "CAD Move"):
                for f in feats:
                    new_geom = self.geom_to_canvas(layer, f.geometry())
                    new_geom.translate(dx, dy)
                    if self.modify_geom(layer, f.id(), new_geom, "CAD Move"):
                        n += 1
            if n:
                self.print_to_console(f"Déplacement de {n} objet(s) effectué (dx={dx:.2f}, dy={dy:.2f}).")
            else:
                self.print_to_console("MOVE : aucune modification (calque non éditable ?).")
        return self.commit()

    def handle_mouse_move(self, point: QgsPointXY):
        self._last_mouse_pt = point
        if not self.is_active or self.step != 1 or not self.base_pt or not self.canvas:
            return
        if self.rubber_band is None:
            self.init_rubber_band()
        if not self.rubber_band:
            return

        baseline = QgsGeometry.fromPolylineXY([self.base_pt, point])
        if self._cached_preview_geoms:
            dx = point.x() - self.base_pt.x()
            dy = point.y() - self.base_pt.y()
            parts = [baseline]
            for g in self._cached_preview_geoms:
                cg = QgsGeometry(g)
                cg.translate(dx, dy)
                if not cg.isNull() and not cg.isEmpty():
                    parts.append(cg)
            try:
                coll = QgsGeometry.collectGeometry(parts)
                self.rubber_band.setToGeometry(coll, None)
                return
            except Exception:
                pass
        self.rubber_band.setToGeometry(baseline, None)


class CopyCommand(SelectionCommand):
    """AutoCAD 'COPY' / 'CO' command: duplicate selected entities with displacement."""

    NAME = "COPY"
    LABEL = "COPY"
    DESCRIPTION = "Copy objects a specified distance in a specified direction"
    ALIASES = ["CO", "CP", "COPY", "COPIER"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.base_pt: Optional[QgsPointXY] = None
        self._last_mouse_pt: Optional[QgsPointXY] = None
        self._copies_made: int = 0

    def start(self):
        self.base_pt = None
        self._last_mouse_pt = None
        self._copies_made = 0
        super().start()

    def on_selection_ready(self):
        super().on_selection_ready()
        self.step = 0
        self.set_prompt("COPY Spécifiez le point de base :")
        self.print_to_console(f"COPY ({len(self.selected_fids)} objet(s) sélectionné(s)). Spécifiez le point de base :")

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        sel = self.selection_input(cmd_text)
        if sel is not None:
            return sel
        if self.step == 0:
            if not cmd_text:
                self.print_to_console("Spécifiez un point de base (cliquez ou entrez des coordonnées).")
                return False
            pt = self.parse_coordinate(cmd_text)
            if pt:
                return self.handle_canvas_click(pt)
            self.print_to_console("Coordonnées de point de base invalides.")
            return False

        elif self.step == 1 and self.base_pt:
            if not cmd_text:
                return self.commit()

            pt = self.parse_coordinate(cmd_text, self.base_pt)
            if pt:
                dx = pt.x() - self.base_pt.x()
                dy = pt.y() - self.base_pt.y()
                return self._apply_copy(dx, dy)

            # Direct distance entry
            try:
                dist = float(cmd_text.replace(",", "."))
                if math.isfinite(dist):
                    if self._last_mouse_pt:
                        ang = math.atan2(self._last_mouse_pt.y() - self.base_pt.y(),
                                         self._last_mouse_pt.x() - self.base_pt.x())
                    else:
                        ang = 0.0
                    dx = dist * math.cos(ang)
                    dy = dist * math.sin(ang)
                    return self._apply_copy(dx, dy)
            except ValueError:
                pass

            self.print_to_console("Point de déplacement ou distance invalide.")
            return False
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        sel = self.selection_click(point)
        if sel is not None:
            return sel
        if self.step == 0:
            self.base_pt = point
            self.step = 1
            self.init_rubber_band()
            self.set_prompt("COPY Spécifiez le second point de déplacement (ou Entrée pour terminer) :")
            self.print_to_console(f"Point de base : {point.x():.3f}, {point.y():.3f}")
            return True
        elif self.step == 1 and self.base_pt:
            dx = point.x() - self.base_pt.x()
            dy = point.y() - self.base_pt.y()
            return self._apply_copy(dx, dy)
        return False

    def _apply_copy(self, dx: float, dy: float) -> bool:
        layer, feats = self.target_features()
        if layer and feats:
            n = 0
            with self.edit_group([layer], "CAD Copy"):
                for f in feats:
                    copy_geom = self.geom_to_canvas(layer, f.geometry())
                    copy_geom.translate(dx, dy)
                    if self.add_geom(copy_geom, "CAD Copied Feature", layer=layer, template=f):
                        n += 1
            self._copies_made += n
            self.print_to_console(f"Copie de {n} objet(s) effectuée (dx={dx:.2f}, dy={dy:.2f}).")
            self.set_prompt("COPY Spécifiez le second point de déplacement (ou Entrée pour terminer) :")
            return True
        return self.commit()

    def handle_mouse_move(self, point: QgsPointXY):
        self._last_mouse_pt = point
        if not self.is_active or self.step != 1 or not self.base_pt or not self.canvas:
            return
        if self.rubber_band is None:
            self.init_rubber_band()
        if not self.rubber_band:
            return

        baseline = QgsGeometry.fromPolylineXY([self.base_pt, point])
        if self._cached_preview_geoms:
            dx = point.x() - self.base_pt.x()
            dy = point.y() - self.base_pt.y()
            parts = [baseline]
            for g in self._cached_preview_geoms:
                cg = QgsGeometry(g)
                cg.translate(dx, dy)
                if not cg.isNull() and not cg.isEmpty():
                    parts.append(cg)
            try:
                coll = QgsGeometry.collectGeometry(parts)
                self.rubber_band.setToGeometry(coll, None)
                return
            except Exception:
                pass
        self.rubber_band.setToGeometry(baseline, None)


class EraseCommand(SelectionCommand):
    """AutoCAD 'ERASE' / 'E' command: delete selected objects from layer."""

    NAME = "ERASE"
    LABEL = "ERASE"
    DESCRIPTION = "Removes objects from a drawing"
    ALIASES = ["E", "ERASE", "DELETE", "EFFACER"]

    def start(self):
        super().start()

    def on_selection_ready(self):
        super().on_selection_ready()
        self._erase_selection()
        self.commit()

    def _erase_selection(self) -> int:
        layer, feats = self.target_features()
        if not layer or not feats:
            self.print_to_console("EFFACER : aucun objet sélectionné à effacer.")
            return 0
        selected_ids = [f.id() for f in feats]
        mgr = getattr(self.plugin, "transaction_manager", None)
        if mgr is not None and mgr.delete_features(layer, selected_ids, "CAD Erase"):
            self.print_to_console(f"Effacé {len(selected_ids)} entité(s).")
            return len(selected_ids)
        self.print_to_console("EFFACER : impossible de supprimer (calque non éditable ?).")
        return 0

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        sel = self.selection_click(point)
        return bool(sel)

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        sel = self.selection_input(cmd_text)
        if sel is not None:
            return sel
        self._erase_selection()
        return self.commit()


class ChamferCommand(_CornerCommand):
    """AutoCAD 'CHAMFER' / 'CHA' command."""

    NAME = "CHAMFER"
    DESCRIPTION = "Bevels or chamfers the edges of two objects"
    ALIASES = ["CHA", "CHAMFER"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.dist1 = 10.0
        self.dist2 = 10.0
        self._saved_step = 0

    def start(self):
        super().start()
        self._reset_pick()
        self._prompt_first()

    def _prompt_first(self):
        trim_str = "Ajuster" if self.trim_mode else "Sans ajustement"
        self.set_prompt(
            f"CHANFREIN (d1={self.dist1:.1f}, d2={self.dist2:.1f}, {trim_str}) Sélectionnez la première ligne ou [Distance/Ajuster] :",
            ["Distance", "Ajuster"],
        )

    def handle_input(self, text: str) -> bool:
        t = text.strip().upper()
        if not t and self.step not in (10, 20):
            return self.commit()
        if t in ("D", "DIST", "DISTANCE") and self.step not in (10, 20):
            self._saved_step = self.step
            self.set_prompt("CHANFREIN Spécifiez la distance de chanfrein (d1 ou d1,d2) :")
            self.step = 10
            return True
        elif t in ("T", "TRIM", "AJUSTER") and self.step not in (10, 20):
            self._saved_step = self.step
            self.set_prompt("CHANFREIN Mode d'ajustement [Ajuster/Sans] <Ajuster> :", ["Ajuster", "Sans"])
            self.step = 20
            return True
        elif self.step == 20:
            if not t or t in ("T", "TRIM", "AJUSTER"):
                self.trim_mode = True
                self.print_to_console("Chanfrein : mode Ajuster.")
            elif t in ("N", "NO", "NOTRIM", "NON", "SANS"):
                self.trim_mode = False
                self.print_to_console("Chanfrein : mode Sans ajustement.")
            self.step = self._saved_step
            self._prompt_first()
            return True
        elif self.step == 10:
            try:
                parts = [float(p) for p in t.replace(";", ",").split(",") if p.strip()]
                if not parts or len(parts) > 2 or any(p < 0 or not math.isfinite(p) for p in parts):
                    raise ValueError
            except ValueError:
                self.print_to_console("Valeur de distance invalide.")
                return False
            self.dist1 = parts[0]
            self.dist2 = parts[1] if len(parts) == 2 else parts[0]
            self.print_to_console(f"Distances de chanfrein : {self.dist1:.2f}, {self.dist2:.2f}")
            self.step = self._saved_step
            self.set_prompt("Sélectionnez la première ligne :" if self.step == 0 else "Sélectionnez la seconde ligne :")
            return True
        elif self.step == 0:
            try:
                parts = [float(p) for p in t.replace(";", ",").split(",") if p.strip()]
                if parts and len(parts) <= 2 and all(p >= 0 and math.isfinite(p) for p in parts):
                    self.dist1 = parts[0]
                    self.dist2 = parts[1] if len(parts) == 2 else parts[0]
                    self.print_to_console(f"Distances de chanfrein : {self.dist1:.2f}, {self.dist2:.2f}")
                    self._prompt_first()
                    return True
            except ValueError:
                pass
        return False

    def _apply_corner(self, f1, p1, f2, p2):
        g1 = self.geom_to_canvas(self.layer, f1.geometry())
        g2 = self.geom_to_canvas(self.layer, f2.geometry())
        same = (f1.id() == f2.id())
        return self._run_corner(
            lambda a, b, q1, q2: self.engine.chamfer_lines(a, b, self.dist1, self.dist2, q1, q2, same_feature=same),
            g1, g2, p1, p2)

    def execute_chamfer(self, f1=None, p1=None, f2=None, p2=None):
        """Execute chamfer computation matching verification test protocol."""
        if f1 is not None and f2 is not None:
            return self._apply_corner(f1, p1, f2, p2)
        return True

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        if self.step in (10, 20):
            return False
        return self._pick_objects(point)


class _EdgeCommand(CadCommand):
    """Shared logic of TRIM and EXTEND: pick an edge (or use all objects), then the target."""

    EDGE_PROMPT = ""
    TARGET_PROMPT = ""

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.edge_feat: Optional[QgsFeature] = None
        self.step = 0

    def start(self):
        super().start()
        self.step = 0
        self.edge_feat = None
        layer = self.get_target_layer()
        if layer and layer.isValid():
            try:
                sel_ids = list(layer.selectedFeatureIds())
                if sel_ids:
                    f = layer.getFeature(sel_ids[0])
                    if f and f.isValid() and f.hasGeometry():
                        self.edge_feat = f
                        self.step = 1
                        self.set_prompt(self.TARGET_PROMPT)
                        self.print_to_console(f"{self.NAME}: Arête présélectionnée utilisée (ID: {f.id()}). {self.TARGET_PROMPT}")
                        return
            except Exception:
                pass
        self.set_prompt(self.EDGE_PROMPT)
        self.print_to_console(self.EDGE_PROMPT)

    def handle_input(self, text: str) -> bool:
        if self.step == 0:
            # Enter or right-click on the edge prompt = use all objects of the layer as edges
            self.step = 1
            self.edge_feat = None
            self.set_prompt(self.TARGET_PROMPT)
            self.print_to_console("Toutes les entités servent d'arêtes. " + self.TARGET_PROMPT)
            return True
        if not text.strip():
            return self.commit()
        return False

    def _edge_geometry(self, layer, target_feat, point) -> Optional[QgsGeometry]:
        """Cutting / boundary geometry (canvas CRS) for target_feat."""
        if self.edge_feat is not None and self.edge_feat.id() != target_feat.id():
            return self.geom_to_canvas(layer, self.edge_feat.geometry())
        if self.edge_feat is not None:
            return None
        # all other objects of the layer (bounded, nearest first handled by geometry ops)
        others = []
        for i, other in enumerate(layer.getFeatures()):
            if other.id() == target_feat.id() or not other.hasGeometry():
                continue
            others.append(self.geom_to_canvas(layer, other.geometry()))
            if i > 20000:
                break
        if not others:
            return None
        return QgsGeometry.collectGeometry(others)

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class TrimCommand(_EdgeCommand):
    """AutoCAD 'TRIM' / 'TR' command: trims lines at cutting boundary."""

    NAME = "TRIM"
    DESCRIPTION = "Trims objects to meet the edges of other objects"
    ALIASES = ["TR", "TRIM", "AJUSTER"]
    EDGE_PROMPT = "TRIM Sélectionnez l'arête de coupe (ou Entrée pour toutes) :"
    TARGET_PROMPT = "TRIM Cliquez sur la partie à ajuster (Entrée pour terminer) :"

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        layer = self.get_target_layer()
        if not layer:
            self.print_to_console("TRIM: Aucun calque actif.")
            return False

        clicked = self.pick_feature(layer, point)
        if self.step == 0:
            if clicked is not None:
                self.edge_feat = clicked
                self.print_to_console(f"Arête de coupe sélectionnée (ID: {clicked.id()}).")
            self.step = 1
            self.set_prompt(self.TARGET_PROMPT)
            return True

        if clicked is None:
            self.print_to_console("Aucune entité trouvée au point cliqué.")
            return False

        target = self.geom_to_canvas(layer, clicked.geometry())
        cutting = self._edge_geometry(layer, clicked, point)
        if cutting is None or cutting.isEmpty():
            self.print_to_console("Aucune arête sécante trouvée.")
            return False

        trimmed = self.engine.trim(target, cutting, point)
        if trimmed is None:
            self.print_to_console("Aucune intersection trouvée avec une arête sécante.")
            return False

        with self.edit_group([layer], "CAD Trim"):
            if trimmed.isEmpty():
                mgr = self.plugin.transaction_manager
                mgr.delete_feature(layer, clicked.id(), "CAD Trim")
            else:
                parts = trimmed.asGeometryCollection() if trimmed.isMultipart() else [trimmed]
                self.modify_geom(layer, clicked.id(), parts[0], "CAD Trim")
                for extra in parts[1:]:
                    self.add_geom(extra, "CAD Trim", layer=layer, template=clicked)
        self.print_to_console("Segment ajusté avec succès.")
        return True   # stay in the command, like AutoCAD (Enter / Esc to leave)


class ExtendCommand(_EdgeCommand):
    """AutoCAD 'EXTEND' / 'EX' command."""

    NAME = "EXTEND"
    DESCRIPTION = "Extends objects to meet the edges of other objects"
    ALIASES = ["EX", "EXTEND", "PROLONGER"]
    EDGE_PROMPT = "EXTEND Sélectionnez l'arête limite de prolongement (ou Entrée pour toutes) :"
    TARGET_PROMPT = "EXTEND Cliquez sur la ligne à prolonger (Entrée pour terminer) :"

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        layer = self.get_target_layer()
        if not layer:
            return False

        clicked = self.pick_feature(layer, point)
        if self.step == 0:
            if clicked is None:
                return False
            self.edge_feat = clicked
            self.step = 1
            self.set_prompt(self.TARGET_PROMPT)
            self.print_to_console(f"Limite sélectionnée (ID: {clicked.id()}). Cliquez sur la ligne à prolonger :")
            return True

        if clicked is None:
            self.print_to_console("Aucune entité trouvée au point cliqué.")
            return False

        target = self.geom_to_canvas(layer, clicked.geometry())
        boundary = self._edge_geometry(layer, clicked, point)
        if boundary is None or boundary.isEmpty():
            self.print_to_console("Aucune limite de prolongement valide.")
            return False

        extended = self.engine.extend(target, boundary, point)
        if extended is None or extended.isEmpty():
            self.print_to_console(self.engine.last_error or "Aucune intersection avec la limite.")
            return False
        if self.modify_geom(layer, clicked.id(), extended, "CAD Extend"):
            self.print_to_console("Ligne prolongée jusqu'à la limite.")
            return True
        return False


class ArrayCommand(SelectionCommand):
    """AutoCAD 'ARRAY' / 'AR' command: generate 2D grid matrix of selected objects."""

    NAME = "ARRAY"
    LABEL = "ARRAY"
    DESCRIPTION = "Creates multiple copies of objects in a pattern"
    ALIASES = ["AR", "ARRAY", "RESEAU"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.rows = 3
        self.cols = 3
        self.dx = 50.0
        self.dy = 50.0
        self.mode = "RECT"  # "RECT" or "POLAR"
        self.polar_center: Optional[QgsPointXY] = None
        self.polar_count = 6
        self.polar_angle = 360.0

    def start(self):
        self.mode = "RECT"
        self.polar_center = None
        super().start()

    def on_selection_ready(self):
        super().on_selection_ready()
        self.step = 0
        self.set_prompt(
            f"RÉSEAU Lignes,Colonnes,Espacement X,Espacement Y <{self.rows},{self.cols},{self.dx:g},{self.dy:g}> ou [Polaire] :",
            ["Rectangulaire", "Polaire"],
        )
        self.print_to_console(
            f"ARRAY ({len(self.selected_fids)} objet(s)). Entrez 'lignes,colonnes,dx,dy', 'P' pour polaire, ou Entrée pour valider."
        )

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        sel = self.selection_input(t)
        if sel is not None:
            return sel
        u = t.upper()
        if u in ("P", "POLAR", "POLAIRE"):
            self.mode = "POLAR"
            self.step = 1
            self.set_prompt("RÉSEAU POLAIRE Spécifiez le point central du réseau :")
            self.print_to_console("Mode Réseau Polaire. Spécifiez le point central :")
            return True
        elif u in ("R", "RECT", "RECTANGULAR", "RECTANGULAIRE"):
            self.mode = "RECT"
            self.step = 0
            self.set_prompt(f"RÉSEAU Lignes,Colonnes,Espacement X,Espacement Y <{self.rows},{self.cols},{self.dx:g},{self.dy:g}> :")
            return True

        if self.mode == "POLAR":
            if self.step == 1:
                pt = self.parse_coordinate(t)
                if pt:
                    return self.handle_canvas_click(pt)
                self.print_to_console("Point central invalide.")
                return False
            elif self.step == 2:
                try:
                    parts = [float(p) for p in t.replace(";", ",").split(",") if p.strip()]
                    if parts:
                        self.polar_count = min(max(int(parts[0]), 2), 5000)
                    if len(parts) >= 2:
                        self.polar_angle = parts[1]
                except ValueError:
                    pass
                n = self._apply_polar_array()
                self.print_to_console(f"Réseau polaire ({self.polar_count} éléments, {self.polar_angle:.1f}°) généré pour {n} objet(s).")
                return self.commit()

        # RECT mode
        if t:
            try:
                parts = [float(p) for p in t.replace(";", ",").split(",") if p.strip()]
                if len(parts) >= 2:
                    rows, cols = int(parts[0]), int(parts[1])
                    if rows < 1 or cols < 1 or rows * cols > 100000:
                        raise ValueError
                    self.rows, self.cols = rows, cols
                if len(parts) >= 3:
                    self.dx = parts[2]
                    self.dy = parts[3] if len(parts) >= 4 else parts[2]
            except ValueError:
                self.print_to_console("Format invalide. Exemple : 3,4,50,50")
                return False
        n = self._apply_array()
        self.print_to_console(f"Réseau ({self.rows}x{self.cols}) généré pour {n} objet(s).")
        return self.commit()

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        sel = self.selection_click(point)
        if sel is not None:
            return bool(sel)
        if self.mode == "POLAR" and self.step == 1:
            self.polar_center = point
            self.step = 2
            self.set_prompt(f"RÉSEAU POLAIRE Nombre d'éléments,Angle <{self.polar_count},{self.polar_angle:g}> :")
            self.print_to_console(f"Centre : {point.x():.3f}, {point.y():.3f}. Spécifiez le nombre d'éléments et l'angle :")
            return True
        return False

    def _apply_array(self) -> int:
        layer, feats = self.target_features()
        if not layer or not feats:
            return 0
        if self.rows * self.cols * len(feats) > 50000:
            self.print_to_console("RÉSEAU : trop d'éléments à créer (limite 50 000). Réduisez les lignes/colonnes ou la sélection.")
            return 0
        with self.edit_group([layer], f"CAD Array {self.rows}x{self.cols}"):
            for f in feats:
                base = self.geom_to_canvas(layer, f.geometry())
                bc = base.boundingBox().center()
                kx, ky = self.local_scales(bc)   # metres -> map units (east / north) at the object
                for r in range(self.rows):
                    for c in range(self.cols):
                        if r == 0 and c == 0:
                            continue
                        cg = QgsGeometry(base)
                        cg.translate(c * self.dx * kx, r * self.dy * ky)
                        self.add_geom(cg, f"CAD Array ({r},{c})", layer=layer, template=f)
        return len(feats)

    def _apply_polar_array(self) -> int:
        layer, feats = self.target_features()
        if not layer or not feats or not self.polar_center:
            return 0
        with self.edit_group([layer], f"CAD Polar Array {self.polar_count}"):
            for f in feats:
                base = self.geom_to_canvas(layer, f.geometry())
                copies = self.engine.array_polar(base, self.polar_center, self.polar_count, self.polar_angle)
                for i, cp in enumerate(copies[1:], start=1):
                    self.add_geom(cp, f"CAD Polar Array ({i})", layer=layer, template=f)
        return len(feats)


class ExplodeCommand(SelectionCommand):
    """AutoCAD 'EXPLODE' / 'X' command: break compound polyline or polygon into individual lines."""

    NAME = "EXPLODE"
    LABEL = "EXPLODE"
    DESCRIPTION = "Breaks a compound object into its component objects"
    ALIASES = ["X", "EXPLODE", "DECOMPOSER"]

    def start(self):
        super().start()

    def on_selection_ready(self):
        super().on_selection_ready()
        self._explode_selection()
        self.commit()

    @staticmethod
    def _components(geom: QgsGeometry) -> List[QgsGeometry]:
        """Individual segments of lines / polygon rings; individual parts of multipoints."""
        g = QgsGeometry(geom)
        try:
            from qgis.core import QgsWkbTypes
            if QgsWkbTypes.isCurvedType(g.wkbType()):
                g.convertToStraightSegment()   # in place
        except Exception:
            pass
        out: List[QgsGeometry] = []
        kind = g.type()
        if kind == GEOM_LINE:
            lines = g.asMultiPolyline() if g.isMultipart() else [g.asPolyline()]
            for pl in lines:
                for i in range(len(pl) - 1):
                    if GeometryUtils.distance(pl[i], pl[i + 1]) > 0.0:
                        out.append(QgsGeometry.fromPolylineXY([pl[i], pl[i + 1]]))
        elif kind == GEOM_POLYGON:
            polys = g.asMultiPolygon() if g.isMultipart() else [g.asPolygon()]
            for poly in polys:
                for ring in poly:
                    for i in range(len(ring) - 1):
                        if GeometryUtils.distance(ring[i], ring[i + 1]) > 0.0:
                            out.append(QgsGeometry.fromPolylineXY([ring[i], ring[i + 1]]))
        elif g.isMultipart():
            out = [QgsGeometry(p) for p in g.asGeometryCollection()]
        return out

    def _explode_selection(self) -> int:
        layer, feats = self.target_features()
        if not layer or not feats:
            self.print_to_console("EXPLODE: Aucun objet sélectionné à décomposer.")
            return 0
        mgr = getattr(self.plugin, "transaction_manager", None)
        if mgr is None:
            return 0
        exploded_count = 0
        with self.edit_group([layer], "CAD Explode"):
            to_delete = []
            for f in feats:
                geom = f.geometry()
                if geom is None or geom.isNull() or geom.isEmpty():
                    continue
                comps = self._components(geom)
                if len(comps) < 2 and not geom.isMultipart():
                    continue   # nothing to explode (single segment / simple object)
                added = 0
                for comp in comps:
                    if mgr.add_geometry(comp, "CAD Exploded Segment", source_crs=layer.crs(),
                                        target_layer=layer, template_feature=f):
                        added += 1
                if added == len(comps) and added > 0 and f.geometry().type() == comps[0].type():
                    to_delete.append(f.id())   # replace the original in same-kind layers
                exploded_count += added
            if to_delete:
                mgr.delete_features(layer, to_delete, "CAD Explode")
        self.print_to_console(f"Décomposition en {exploded_count} sous-entité(s).")
        return exploded_count

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        sel = self.selection_click(point)
        return bool(sel)

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        sel = self.selection_input(cmd_text)
        if sel is not None:
            return sel
        self._explode_selection()
        return self.commit()


class StretchCommand(CadCommand):
    """AutoCAD 'STRETCH' / 'S' command: stretches vertices inside a crossing window."""

    NAME = "STRETCH"
    DESCRIPTION = "Stretches objects crossed by a selection window or selected vertices"
    ALIASES = ["S", "STRETCH", "ETIRER"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.base_pt: Optional[QgsPointXY] = None
        self.corner1: Optional[QgsPointXY] = None
        self.window: Optional[QgsRectangle] = None
        self.step = 0

    def start(self):
        super().start()
        self.base_pt = None
        self.corner1 = None
        self.window = None
        self.step = 0
        self.init_rubber_band(GEOM_POLYGON)
        self.set_prompt("STRETCH Spécifiez le premier coin de la fenêtre de sélection croisée :")
        self.print_to_console(
            "STRETCH : définissez une fenêtre (2 coins) autour des sommets à étirer, puis le point de base et le déplacement."
        )

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        if not cmd_text:
            if self.step in (0, 1):
                self.cancel()
                return True
            if self.step == 3 and self.base_pt is not None:
                return self._apply(self.base_pt)
            return False
        pt = self.parse_coordinate(cmd_text, self.base_pt or self.corner1)
        if pt:
            return self.handle_canvas_click(pt)
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        if self.step == 0:
            self.corner1 = point
            self.step = 1
            self.set_prompt("STRETCH Spécifiez le coin opposé :")
            return True
        if self.step == 1:
            c1 = self.corner1
            self.window = QgsRectangle(c1, point)
            self.step = 2
            self.init_rubber_band(GEOM_LINE)
            self.set_prompt("STRETCH Spécifiez le point de base :")
            self.print_to_console("Fenêtre définie. Spécifiez le point de base :")
            return True
        if self.step == 2:
            self.base_pt = point
            self.step = 3
            self.init_rubber_band(GEOM_LINE)
            self.set_prompt("STRETCH Spécifiez le second point (déplacement) :")
            self.print_to_console(f"Point de base : {point.x():.3f}, {point.y():.3f}")
            return True
        if self.step == 3 and self.base_pt is not None:
            return self._apply(point)
        return False

    @staticmethod
    def _inside(win: QgsRectangle, p) -> bool:
        return win.xMinimum() <= p.x() <= win.xMaximum() and win.yMinimum() <= p.y() <= win.yMaximum()

    def _apply(self, point: QgsPointXY) -> bool:
        dx = point.x() - self.base_pt.x()
        dy = point.y() - self.base_pt.y()
        layer = self.get_target_layer()
        if not layer or self.window is None:
            return self.commit()

        # candidate features: crossing the window (window is in canvas CRS -> layer CRS bbox)
        win_geom = QgsGeometry.fromRect(self.window)
        win_layer_bbox = QgsGeometry(win_geom)
        xf = self._xform(self.canvas_crs(), layer.crs())
        if xf is not None:
            try:
                win_layer_bbox.transform(xf)
            except Exception:
                pass
        stretched = 0
        with self.edit_group([layer], "CAD Stretch"):
            for f in layer.getFeatures(win_layer_bbox.boundingBox()):
                geom = f.geometry()
                if geom is None or geom.isNull() or geom.isEmpty():
                    continue
                cgeom = self.geom_to_canvas(layer, geom)
                inside = []
                for i, v in enumerate(cgeom.vertices()):
                    if self._inside(self.window, v):
                        inside.append(i)
                if not inside:
                    continue
                total = sum(1 for _ in cgeom.vertices())
                new_geom = QgsGeometry(cgeom)
                if len(inside) == total:
                    new_geom.translate(dx, dy)   # fully inside: acts like MOVE
                else:
                    from qgis.core import QgsPoint
                    verts = list(cgeom.vertices())
                    for i in inside:
                        v = verts[i]
                        new_geom.moveVertex(QgsPoint(v.x() + dx, v.y() + dy, v.z(), v.m()), i)
                if self.modify_geom(layer, f.id(), new_geom, "CAD Stretch"):
                    stretched += 1
        self.print_to_console(f"Étiré {stretched} entité(s) de dx={dx:.2f}, dy={dy:.2f}.")
        return self.commit()

    def handle_mouse_move(self, point: QgsPointXY):
        if not self.rubber_band:
            return
        if self.step == 1 and self.corner1 is not None:
            self.rubber_band.setToGeometry(QgsGeometry.fromRect(QgsRectangle(self.corner1, point)), None)
        elif self.step == 3 and self.base_pt is not None:
            self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([self.base_pt, point]), None)

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class BreakCommand(CadCommand):
    """
    AutoCAD 'BREAK' / 'BR' command:
    Breaks a selected line or polyline between two points (or at a single point with '@').
    """

    NAME = "BREAK"
    DESCRIPTION = "Breaks the selected object between two points"
    ALIASES = ["BR", "BREAK", "COUPURE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.layer: Optional[QgsVectorLayer] = None
        self.target_feat: Optional[QgsFeature] = None
        self.p1: Optional[QgsPointXY] = None
        self.step: int = 0  # 0: select object, 1: 2nd break point or [First point], 2: 1st break point

    def start(self):
        super().start()
        self.layer = None
        self.target_feat = None
        self.p1 = None
        self.step = 0
        self.init_rubber_band(GEOM_LINE)
        self.set_prompt("COUPURE Sélectionnez l'objet :")

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        u = cmd_text.upper()
        if not cmd_text:
            self.cancel()
            return True
        if self.step == 1:
            if u in ("F", "FIRST", "PREMIER", "PREMIER POINT"):
                self.step = 2
                self.set_prompt("COUPURE Spécifiez le premier point de coupure :")
                return True
            if cmd_text == "@" and self.p1 is not None:
                return self._apply_break(self.p1, self.p1)
            pt = self.parse_coordinate(cmd_text, self.p1)
            if pt is not None and self.p1 is not None:
                return self._apply_break(self.p1, pt)
            return False
        if self.step == 2:
            pt = self.parse_coordinate(cmd_text, self.p1)
            if pt is not None:
                self.p1 = pt
                self.step = 1
                self.set_prompt("COUPURE Spécifiez le second point de coupure (ou « @ » pour un seul point) :")
                return True
            return False
        pt = self.parse_coordinate(cmd_text)
        if pt is not None:
            return self.handle_canvas_click(pt)
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        if self.step == 0:
            layer = self.get_target_layer()
            if layer is None or not layer.isValid():
                self.print_to_console("BREAK: Aucun calque vectoriel actif.")
                return False
            feat = self.pick_feature(layer, point)
            if feat is None:
                self.print_to_console("BREAK: Aucun objet trouvé au point cliqué.")
                return False
            self.layer = layer
            self.target_feat = feat
            self.p1 = point
            self.step = 1
            self.set_prompt("COUPURE Spécifiez le second point de coupure ou [Premier point] :", ["Premier point"])
            self.print_to_console(f"COUPURE : objet sélectionné (ID : {feat.id()}).")
            return True
        if self.step == 2:
            self.p1 = point
            self.step = 1
            self.set_prompt("COUPURE Spécifiez le second point de coupure (ou « @ » pour un seul point) :")
            return True
        if self.step == 1 and self.p1 is not None:
            return self._apply_break(self.p1, point)
        return False

    @staticmethod
    def _split_polyline_at(pts: List[QgsPointXY], d1: float, d2: float) -> List[List[QgsPointXY]]:
        """Remove portion between cumulative distances d1 and d2 along polyline ``pts``."""
        if len(pts) < 2:
            return []
        cum = [0.0]
        for i in range(len(pts) - 1):
            cum.append(cum[-1] + GeometryUtils.distance(pts[i], pts[i + 1]))
        total = cum[-1]
        if total <= 1e-12:
            return []
        d1 = max(0.0, min(total, d1))
        d2 = max(0.0, min(total, d2))
        if d1 > d2:
            d1, d2 = d2, d1

        def interp(dist: float) -> QgsPointXY:
            for i in range(len(pts) - 1):
                if cum[i] <= dist <= cum[i + 1]:
                    seg_len = cum[i + 1] - cum[i]
                    t = (dist - cum[i]) / seg_len if seg_len > 1e-12 else 0.0
                    return QgsPointXY(
                        pts[i].x() + t * (pts[i + 1].x() - pts[i].x()),
                        pts[i].y() + t * (pts[i + 1].y() - pts[i].y()),
                    )
            return pts[-1]

        out: List[List[QgsPointXY]] = []
        if d1 > 1e-9:
            left = [pts[0]]
            for i in range(1, len(pts)):
                if cum[i] < d1 - 1e-9:
                    left.append(pts[i])
                else:
                    break
            p_end = interp(d1)
            if GeometryUtils.distance(left[-1], p_end) > 1e-9:
                left.append(p_end)
            if len(left) >= 2:
                out.append(left)

        if d2 < total - 1e-9:
            p_start = interp(d2)
            right = [p_start]
            for i in range(len(pts)):
                if cum[i] > d2 + 1e-9:
                    right.append(pts[i])
            if len(right) >= 2:
                out.append(right)

        return out

    def _apply_break(self, p1: QgsPointXY, p2: QgsPointXY) -> bool:
        if not self.layer or not self.target_feat:
            self.cancel()
            return False
        geom = self.geom_to_canvas(self.layer, self.target_feat.geometry())
        if geom.type() != GEOM_LINE:
            self.print_to_console("COUPURE : seules les lignes et polylignes sont prises en charge.")
            return self.commit()

        other_parts: List[List[QgsPointXY]] = []
        if geom.isMultipart():
            all_parts = geom.asMultiPolyline()
            if not all_parts:
                return self.commit()
            pg1 = QgsGeometry.fromPointXY(p1)
            idx = min(range(len(all_parts)), key=lambda i: QgsGeometry.fromPolylineXY(all_parts[i]).distance(pg1))
            line_pts = all_parts[idx]
            other_parts = [p for i, p in enumerate(all_parts) if i != idx]
            geom = QgsGeometry.fromPolylineXY(line_pts)
        else:
            line_pts = geom.asPolyline()
        if len(line_pts) < 2:
            return self.commit()

        d1 = geom.lineLocatePoint(QgsGeometry.fromPointXY(p1))
        d2 = geom.lineLocatePoint(QgsGeometry.fromPointXY(p2))
        parts = self._split_polyline_at(line_pts, d1, d2)

        with self.edit_group([self.layer], "CAD Break"):
            if other_parts:
                # multipart object: keep every untouched part, replace only the broken one
                pieces = other_parts + parts
                if pieces:
                    self.modify_geom(self.layer, self.target_feat.id(), QgsGeometry.fromMultiPolylineXY(pieces), "CAD Break")
                else:
                    mgr = getattr(self.plugin, "transaction_manager", None)
                    if mgr is not None:
                        mgr.delete_features(self.layer, [self.target_feat.id()], "CAD Break")
            elif not parts:
                mgr = getattr(self.plugin, "transaction_manager", None)
                if mgr is not None:
                    mgr.delete_features(self.layer, [self.target_feat.id()], "CAD Break")
            else:
                self.modify_geom(self.layer, self.target_feat.id(), QgsGeometry.fromPolylineXY(parts[0]), "CAD Break")
                for extra in parts[1:]:
                    self.add_geom(
                        QgsGeometry.fromPolylineXY(extra),
                        "CAD Break",
                        layer=self.layer,
                        template=self.target_feat,
                    )

        self.print_to_console(f"COUPURE terminée ({len(parts)} segment(s) résultant(s)).")
        return self.commit()

    def handle_mouse_move(self, point: QgsPointXY):
        if self.step == 1 and self.p1 is not None and self.rubber_band is not None:
            self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([self.p1, point]), None)

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


CAD_CLIPBOARD: dict = {"base_point": None, "geometries": []}


class CopyBaseCommand(SelectionCommand):
    """AutoCAD 'COPYBASE' command: copies selected objects to clipboard with a specified base point."""

    NAME = "COPYBASE"
    LABEL = "COPYBASE"
    DESCRIPTION = "Copies selected objects to the clipboard with a specified base point"
    ALIASES = ["COPYBASE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.base_pt: Optional[QgsPointXY] = None

    def start(self):
        self.base_pt = None
        super().start()

    def on_selection_ready(self):
        super().on_selection_ready()
        self.step = 0
        self.set_prompt("COPYBASE Spécifiez le point de base :")
        self.print_to_console(f"COPYBASE ({len(self.selected_fids)} objet(s)).")

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        sel = self.selection_input(cmd_text)
        if sel is not None:
            return sel
        if not cmd_text:
            self.cancel()
            return True
        pt = self.parse_coordinate(cmd_text)
        if pt is not None:
            return self.handle_canvas_click(pt)
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        sel = self.selection_click(point)
        if sel is not None:
            return sel
        if self.step == 0:
            self.base_pt = point
            layer, feats = self.target_features()
            geoms = []
            if layer and feats:
                for f in feats:
                    g = self.geom_to_canvas(layer, f.geometry())
                    g.translate(-point.x(), -point.y())
                    geoms.append(g)
            CAD_CLIPBOARD["base_point"] = point
            CAD_CLIPBOARD["geometries"] = geoms
            if hasattr(self.plugin, "studio_window") and self.plugin.studio_window:
                if hasattr(self.plugin.studio_window, "_action_copy_clip"):
                    try:
                        self.plugin.studio_window._action_copy_clip()
                    except Exception:
                        pass
            self.print_to_console(
                f"COPYBASE : {len(geoms)} objet(s) copié(s) avec point de base ({point.x():.3f}, {point.y():.3f})."
            )
            return self.commit()
        return False
