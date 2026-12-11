# -*- coding: utf-8 -*-
"""
AutoCAD-like utility and helper commands for QGIS CAD Suite:
MEASURE (DIST), CALC, QSELECT, OVERKILL, INSERT, BLOCK, AREA, PURGE, UNITS,
ZOOM, PAN, REGEN, JOIN, SPLINE.
"""

import math
from typing import Optional, List, Dict, Any, Set, Tuple
from qgis.core import (
    QgsPointXY,
    QgsGeometry,
    QgsPoint,
    QgsWkbTypes,
    QgsVectorLayer,
    QgsProject,
    QgsUnitTypes,
)

from .base_command import CadCommand, GEOM_LINE, GEOM_POLYGON


def _status_tip(plugin, text: str):
    """Show a short message on the studio status bar when one exists."""
    try:
        win = getattr(plugin, "studio_window", None)
        if win is not None and getattr(win, "cad_status_bar", None) is not None:
            win.cad_status_bar.update_status_tip(text)
    except Exception:
        pass


class MeasureCommand(CadCommand):
    """
    AutoCAD 'MEASURE' / 'DIST' / 'DI' command:
    Measures 2D distance, delta X, delta Y, angle, slope %, and cumulative multi-point distance.
    """

    NAME = "MEASURE"
    DESCRIPTION = "Measures distance, delta X/Y, slope and angle between points"
    ALIASES = ["DI", "DIST", "MEASURE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.points: List[QgsPointXY] = []
        self.total_dist: float = 0.0

    def start(self):
        super().start()
        self.points = []
        self.total_dist = 0.0
        self.init_rubber_band(GEOM_LINE)
        self.set_prompt("DIST Spécifiez le premier point de mesure :")
        self.print_to_console("DIST : Cliquez sur le premier point à mesurer (ou tapez X,Y) :")

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        if not t or t.upper() in ("ENTER", "FIN", "EXIT"):
            return self.commit()
        last_pt = self.points[-1] if self.points else None
        pt = self.parse_coordinate(t, last_pt)
        if pt:
            return self.handle_canvas_click(pt)
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self.points.append(point)
        if len(self.points) == 1:
            self.set_prompt("DIST Spécifiez le second point (ou point suivant) :")
            self.print_to_console(f"Point 1 : ({point.x():.2f}, {point.y():.2f}). Indiquez le point suivant :")
            return True
        else:
            p_prev = self.points[-2]
            seg_dist = self.measure_distance(p_prev, point)
            self.total_dist += seg_dist
            dx = point.x() - p_prev.x()
            dy = point.y() - p_prev.y()
            angle = math.degrees(math.atan2(dy, dx)) % 360.0
            slope = (dy / dx * 100.0) if abs(dx) > 1e-9 else 999.0
            unit = " m" if self.is_geographic() else ""

            if len(self.points) == 2:
                result_msg = (
                    f"--- DISTANCE MESURÉE ---\n"
                    f"Distance = {seg_dist:.4f}{unit}\n"
                    f"Delta X = {dx:.4f}, Delta Y = {dy:.4f}\n"
                    f"Angle dans le plan XY = {angle:.2f}° | Pente = {slope:.1f}%"
                )
                self.print_to_console(result_msg)
                _status_tip(self.plugin, f"Dist: {seg_dist:.3f}{unit}")
                self.set_prompt("DIST Spécifiez le point suivant pour cumul (ou Entrée pour terminer) :")
            else:
                result_msg = (
                    f"Segment = {seg_dist:.3f}{unit} | "
                    f"Distance cumulée = {self.total_dist:.4f}{unit} ({len(self.points)} points)"
                )
                self.print_to_console(result_msg)
                _status_tip(self.plugin, f"Total: {self.total_dist:.3f}{unit}")
                self.set_prompt(f"DIST Spécifiez le point suivant ({len(self.points)} pts, Total = {self.total_dist:.3f}{unit}) :")

            if self.rubber_band:
                self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY(self.points), None)
            return True

    def handle_mouse_move(self, point: QgsPointXY):
        if self.points and self.rubber_band:
            pts = self.points + [point]
            self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY(pts), None)

    def commit(self) -> bool:
        if len(self.points) >= 2:
            unit = " m" if self.is_geographic() else ""
            self.print_to_console(f"DIST Mesure terminée : Distance totale = {self.total_dist:.4f}{unit}.")
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class CalcCommand(CadCommand):
    """AutoCAD 'CALC' / 'QC' (QuickCalc) command: fast mathematical expressions evaluator."""

    NAME = "CALC"
    DESCRIPTION = "Opens Quick Calculator or expression tools"
    ALIASES = ["QC", "CALC", "QUICKCALC"]

    def start(self):
        super().start()
        self.print_to_console(
            "CALC : Calculatrice CAO active. Tapez une expression mathématique (ex: 15.5*2 + 40, sqrt(16^2 + 9^2), sin(rad(30))) :"
        )
        self.set_prompt("CALC Expression :")

    def handle_input(self, text: str) -> bool:
        expr = text.strip()
        if expr:
            try:
                # Security restrictions: disallow dunder, imports, brackets, semicolons
                if "__" in expr or "[" in expr or ";" in expr or "import" in expr.lower():
                    raise ValueError("Expression non autorisée")

                # Allowed math functions & constants
                safe_env = {
                    "sin": math.sin,
                    "cos": math.cos,
                    "tan": math.tan,
                    "asin": math.asin,
                    "acos": math.acos,
                    "atan": math.atan,
                    "atan2": math.atan2,
                    "sqrt": math.sqrt,
                    "hypot": math.hypot,
                    "exp": math.exp,
                    "log": math.log,
                    "log10": math.log10,
                    "degrees": math.degrees,
                    "deg": math.degrees,
                    "radians": math.radians,
                    "rad": math.radians,
                    "pi": math.pi,
                    "PI": math.pi,
                    "e": math.e,
                    "abs": abs,
                    "round": round,
                    "min": min,
                    "max": max,
                }

                cleaned = expr.replace("^", "**")
                val = eval(cleaned, {"__builtins__": {}}, safe_env)
                if isinstance(val, float):
                    self.print_to_console(f"CALC : {expr} = {val:.6g}")
                    _status_tip(self.plugin, f"Calc: {val:.4f}")
                else:
                    self.print_to_console(f"CALC : {expr} = {val}")
                    _status_tip(self.plugin, f"Calc: {val}")
            except Exception as e:
                self.print_to_console(f"CALC Erreur : {e}")
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class QuickSelectCommand(CadCommand):
    """AutoCAD 'QSELECT' command: select features by criteria/attributes."""

    NAME = "QSELECT"
    DESCRIPTION = "Creates a selection set based on filtering criteria"
    ALIASES = ["QSELECT", "SELECT"]

    def start(self):
        super().start()
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if layer and layer.isValid():
            if hasattr(self.plugin, "studio_window") and self.plugin.studio_window:
                self.plugin.studio_window._action_quick_select()
            else:
                try:
                    from qgis.gui import QgsExpressionSelectionDialog
                    parent = self.iface.mainWindow() if self.iface else None
                    dlg = QgsExpressionSelectionDialog(layer, parent=parent)
                    dlg.show()
                except Exception:
                    if self.iface and hasattr(self.iface, "openFeatureForm"):
                        self.iface.openFeatureForm(layer)
            self.print_to_console(f"QSELECT : Sélection rapide sur le calque '{layer.name()}'.")
        else:
            self.print_to_console("QSELECT : Aucun calque actif sélectionné.")
        self.set_prompt("QSELECT Entrez une expression de filtre ou [Calque/Couleur/Type] :", ["Calque", "Couleur", "Type"])

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if t.upper() in ("CALQUE", "COULEUR", "TYPE", "LAYER", "COLOR"):
            self.print_to_console("QSELECT : saisissez une expression, par exemple \"Entity_Type\" = 'LINE'.")
            return True
        if t and layer and layer.isValid():
            # If user typed an expression like "Entity_Type = 'LINE'" or "Color = '#ffff00'"
            try:
                layer.selectByExpression(t)
                cnt = layer.selectedFeatureCount()
                self.print_to_console(f"QSELECT : {cnt} entité(s) sélectionnée(s) selon '{t}'.")
            except Exception as exc:
                self.print_to_console(f"QSELECT Erreur expression : {exc}")
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class OverkillCommand(CadCommand):
    """AutoCAD 'OVERKILL' command: removes duplicate, overlapping, and degenerate geometries."""

    NAME = "OVERKILL"
    DESCRIPTION = "Removes duplicate or overlapping lines, arcs, and polylines"
    ALIASES = ["OVERKILL"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.precision: int = 4

    def _run_overkill(self, layer: QgsVectorLayer) -> Tuple[int, int]:
        seen_geoms: Set[str] = set()
        duplicates: List[int] = []
        zero_lengths: List[int] = []

        for f in layer.getFeatures():
            g = f.geometry()
            if g is None or g.isNull() or g.isEmpty():
                zero_lengths.append(f.id())
                continue

            # Check zero-length lines
            if g.type() == GEOM_LINE and g.length() <= 1e-9:
                zero_lengths.append(f.id())
                continue

            wkt = g.asWkt(precision=self.precision)
            if wkt in seen_geoms:
                duplicates.append(f.id())
            else:
                seen_geoms.add(wkt)

        to_delete = list(set(duplicates + zero_lengths))
        if to_delete:
            mgr = getattr(self.plugin, "transaction_manager", None)
            if mgr is not None:
                mgr.delete_features(layer, to_delete, "CAD Overkill")
            else:
                layer.beginEditCommand("CAD Overkill")
                layer.deleteFeatures(to_delete)
                layer.endEditCommand()
                layer.triggerRepaint()
        return len(duplicates), len(zero_lengths)

    def start(self):
        super().start()
        self.set_prompt("SUPPRDOUBLONS Sélectionnez les objets ou [Tous/Tolérance] <Tous> :", ["Tous", "Tolérance"])
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if not layer or not layer.isValid():
            self.print_to_console("OVERKILL : Aucun calque sélectionné. Sélectionnez un calque ou appuyez sur Entrée pour quitter.")
            return
        if not layer.isEditable():
            self.print_to_console("OVERKILL : Calque en lecture seule. Activez l'édition pour modifier les entités.")
            return

        dup_cnt, zero_cnt = self._run_overkill(layer)
        if dup_cnt or zero_cnt:
            self.print_to_console(
                f"OVERKILL terminé : {dup_cnt} doublon(s) et {zero_cnt} élément(s) nul(s) supprimé(s)."
            )
        else:
            self.print_to_console("OVERKILL : Aucun doublon ou géométrie nulle détecté.")

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        u = t.upper()
        if not t:
            return self.commit()
        if u in ("A", "ALL", "TOUS", "TOUT"):
            layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
            if layer and layer.isValid() and layer.isEditable():
                dup_cnt, zero_cnt = self._run_overkill(layer)
                self.print_to_console(
                    f"OVERKILL : {dup_cnt} doublon(s) et {zero_cnt} élément(s) nul(s) supprimé(s)."
                )
            return self.commit()
        if u.startswith("T=") or u in ("T", "TOL", "TOLERANCE", "TOLÉRANCE"):
            if "=" in t:
                try:
                    tol = float(t.split("=", 1)[1].replace(",", "."))
                    if tol > 0:
                        self.precision = max(0, min(8, int(round(-math.log10(tol)))))
                        self.print_to_console(f"OVERKILL tolérance définie (précision={self.precision} décimales).")
                except Exception:
                    pass
            else:
                self.print_to_console(f"OVERKILL précision actuelle : {self.precision} décimales (ex: T=0.001).")
            return True
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


CAD_BLOCK_REGISTRY: Dict[str, Dict[str, Any]] = {}


def _init_default_blocks():
    """Register standard AutoCAD architectural & surveying blocks."""
    if "NORTH_ARROW" not in CAD_BLOCK_REGISTRY:
        p1 = QgsPointXY(0, 0)
        p2 = QgsPointXY(0, 20)
        p_w1 = QgsPointXY(-4, 12)
        p_w2 = QgsPointXY(4, 12)
        arrow = QgsGeometry.fromPolylineXY([p1, p2, p_w1, p2, p_w2, p2])
        CAD_BLOCK_REGISTRY["NORTH_ARROW"] = {
            "name": "NORTH_ARROW",
            "base_point": QgsPointXY(0, 0),
            "geometries": [arrow],
            "unit_scale": 1.0,
        }
    if "BORNE_SIG" not in CAD_BLOCK_REGISTRY:
        circle_pts = []
        for i in range(24):
            ang = 2 * math.pi * i / 24
            circle_pts.append(QgsPointXY(2.0 * math.cos(ang), 2.0 * math.sin(ang)))
        circle_pts.append(circle_pts[0])
        circle_geom = QgsGeometry.fromPolylineXY(circle_pts)
        cross_geom = QgsGeometry.fromMultiPolylineXY([
            [QgsPointXY(-3, 0), QgsPointXY(3, 0)],
            [QgsPointXY(0, -3), QgsPointXY(0, 3)],
        ])
        CAD_BLOCK_REGISTRY["BORNE_SIG"] = {
            "name": "BORNE_SIG",
            "base_point": QgsPointXY(0, 0),
            "geometries": [circle_geom, cross_geom],
            "unit_scale": 1.0,
        }


class BlockCommand(CadCommand):
    """AutoCAD 'BLOCK' command: creates a reusable block definition from selected entities."""

    NAME = "BLOCK"
    DESCRIPTION = "Creates a block definition from selected objects"
    ALIASES = ["B", "BLOCK"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.block_name: str = ""
        self.base_pt: Optional[QgsPointXY] = None
        self.step: int = 0

    def start(self):
        super().start()
        _init_default_blocks()
        self.step = 0
        self.base_pt = None
        self.block_name = f"BLOC_{len(CAD_BLOCK_REGISTRY) + 1}"
        self.set_prompt(f"BLOCK Entrez le nom du bloc <{self.block_name}> :")
        self.print_to_console(f"BLOCK : Définition de bloc CAO. Spécifiez le nom du bloc <{self.block_name}> :")

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        if self.step == 0:
            if t:
                self.block_name = t
            self.step = 1
            self.set_prompt("BLOCK Spécifiez le point de base d'insertion (clic canevas ou X,Y) :")
            self.print_to_console(f"Nom de bloc fixé à '{self.block_name}'. Cliquez sur le point de base :")
            return True
        elif self.step == 1:
            pt = self.parse_coordinate(t)
            if pt:
                return self.handle_canvas_click(pt)
            if not t:
                self.print_to_console("Point de base non précisé : cliquez sur le canevas ou tapez X,Y.")
                return False
        return self.commit()

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        if self.step == 0:
            self.step = 1
            self.base_pt = point
            return self._create_block_definition()
        elif self.step == 1:
            self.base_pt = point
            return self._create_block_definition()
        return False

    def _create_block_definition(self) -> bool:
        base = self.base_pt or QgsPointXY(0, 0)
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        geoms: List[QgsGeometry] = []

        if layer and hasattr(layer, "isValid") and layer.isValid():
            selected = []
            try:
                selected = layer.selectedFeatures() if hasattr(layer, "selectedFeatures") else []
            except Exception:
                selected = []
            if not selected:
                hit = self.pick_feature(layer, base, pixels=20)
                selected = [hit] if hit is not None else []
            for f in selected:
                g = f.geometry()
                if g and not g.isEmpty():
                    cg = self.geom_to_canvas(layer, g)
                    cg.translate(-base.x(), -base.y())
                    geoms.append(cg)

        if not geoms:
            # Default parametric box symbol centered on base
            box = QgsGeometry.fromPolylineXY([
                QgsPointXY(-5, -5),
                QgsPointXY(5, -5),
                QgsPointXY(5, 5),
                QgsPointXY(-5, 5),
                QgsPointXY(-5, -5),
            ])
            geoms.append(box)

        CAD_BLOCK_REGISTRY[self.block_name] = {
            "name": self.block_name,
            "base_point": base,
            "geometries": geoms,
            "unit_scale": self.unit_scale(),
        }
        self.print_to_console(f"Bloc '{self.block_name}' défini avec succès ({len(geoms)} élément(s)).")
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class InsertCommand(CadCommand):
    """AutoCAD 'INSERT' command: inserts a block into current drawing at specified point."""

    NAME = "INSERT"
    DESCRIPTION = "Inserts a block or drawing into the current drawing"
    ALIASES = ["I", "INSERT"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.active_block_name: str = ""

    def start(self):
        super().start()
        _init_default_blocks()
        available = list(CAD_BLOCK_REGISTRY.keys())
        self.active_block_name = available[-1] if available else "NORTH_ARROW"
        self.init_rubber_band(GEOM_LINE)
        self.set_prompt(f"INSERT Cliquez sur le point d'insertion pour le bloc <{self.active_block_name}> :", available)
        self.print_to_console(f"INSERT prêt. Placez le bloc '{self.active_block_name}' (ou tapez un nom de bloc parmi {available}) :")

    def _placed(self, block: dict, geom: QgsGeometry, point: QgsPointXY) -> QgsGeometry:
        g = QgsGeometry(geom)
        k = self.unit_scale() / (block.get("unit_scale") or 1.0)
        if k != 1.0:
            for i, v in enumerate(list(geom.vertices())):
                g.moveVertex(QgsPoint(v.x() * k, v.y() * k, v.z(), v.m()), i)
        g.translate(point.x(), point.y())
        return g

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        match = next((n for n in CAD_BLOCK_REGISTRY if n.upper() == t.upper()), None) if t else None
        if match is not None:
            t = match
        if t in CAD_BLOCK_REGISTRY:
            self.active_block_name = t
            self.print_to_console(f"Bloc sélectionné : '{self.active_block_name}'. Cliquez sur le canevas :")
            return True
        pt = self.parse_coordinate(t)
        if pt:
            return self.handle_canvas_click(pt)
        return self.commit()

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        _init_default_blocks()
        block = CAD_BLOCK_REGISTRY.get(self.active_block_name)
        if not block:
            available = list(CAD_BLOCK_REGISTRY.keys())
            if available:
                block = CAD_BLOCK_REGISTRY[available[0]]
                self.active_block_name = block["name"]

        if not block:
            self.print_to_console("Aucun bloc disponible pour insertion.")
            return False

        inserted_count = 0
        mgr = getattr(self.plugin, "transaction_manager", None)
        attrs = {
            "Entity_Type": "INSERT",
            "Cad_Type": "BLOCK_REF",
            "Layer": "BLOCKS",
            "Text": self.active_block_name,
            "Color": "#00ffff",
        }
        if mgr is not None:
            line_layer = mgr.get_or_create_cad_layer("LineString", preferred=self.get_target_layer())
            with self.edit_group([line_layer] if line_layer is not None else [], f"CAD Insert Block '{self.active_block_name}'"):
                for geom in block["geometries"]:
                    placed_geom = self._placed(block, geom, point)
                    if self.add_geom(placed_geom, f"CAD Insert Block '{self.active_block_name}'", attributes=attrs, layer=line_layer):
                        inserted_count += 1

        self.print_to_console(f"Bloc '{self.active_block_name}' inséré à ({point.x():.2f}, {point.y():.2f}) [{inserted_count} entité(s)].")
        return self.commit()

    def handle_mouse_move(self, point: QgsPointXY):
        if self.rubber_band and self.active_block_name in CAD_BLOCK_REGISTRY:
            block = CAD_BLOCK_REGISTRY[self.active_block_name]
            if block["geometries"]:
                preview = self._placed(block, block["geometries"][0], point)
                self.rubber_band.setToGeometry(preview, None)

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


def _area_perimeter(cmd: CadCommand, poly: QgsGeometry) -> Tuple[float, float]:
    """(area, perimeter) of a canvas-CRS polygon; ellipsoidal (m2 / m) on a geographic CRS."""
    if cmd.is_geographic():
        try:
            from ..core.geometry_utils import make_distance_area
            da = make_distance_area(cmd.canvas_crs())
            return abs(da.measureArea(poly)), da.measurePerimeter(poly)
        except Exception:
            pass
    return poly.area(), poly.length()


class AreaCommand(CadCommand):
    """
    AutoCAD 'AREA' command:
    Measures area and perimeter of clicked polygon points or selected feature.
    """

    NAME = "AREA"
    DESCRIPTION = "Calculates area and perimeter of a polygon or selected object"
    ALIASES = ["AA", "AREA"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.points: List[QgsPointXY] = []

    def start(self):
        super().start()
        self.points = []

        # If a feature is already selected, measure it immediately
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        has_sel = False
        try:
            if layer and hasattr(layer, "selectedFeatureCount") and isinstance(layer.selectedFeatureCount(), int):
                has_sel = layer.selectedFeatureCount() > 0
        except Exception:
            has_sel = False
        if has_sel:
            feats = layer.selectedFeatures()
            for f in feats:
                g = f.geometry()
                if g and not g.isEmpty():
                    cg = self.geom_to_canvas(layer, g)
                    area, perim = _area_perimeter(self, cg)
                    msg = (
                        f"AREA (Entité {f.id()} sélectionnée) : Aire = {area:,.3f} m² "
                        f"({area/10000:,.4f} ha) | Périmètre = {perim:,.3f} m"
                    )
                    self.print_to_console(msg)
                    _status_tip(self.plugin, f"Aire: {area:,.2f} m²")
            return self.commit()

        self.init_rubber_band(GEOM_POLYGON)
        self.set_prompt("AREA Spécifiez le premier point de coin (ou Entrée pour valider) :")
        self.print_to_console("AREA : Cliquez sur les points délimitant le contour pour calculer la superficie :")

    def handle_input(self, text: str) -> bool:
        t = text.strip().upper()
        if t in ("ENTER", "", "FIN"):
            return self.commit()
        pt = self.parse_coordinate(t, self.points[-1] if self.points else None)
        if pt:
            return self.handle_canvas_click(pt)
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self.points.append(point)
        if len(self.points) >= 3:
            pts_closed = self.points + [self.points[0]]
            poly = QgsGeometry.fromPolygonXY([pts_closed])
            if self.rubber_band:
                self.rubber_band.setToGeometry(poly, None)
            area, perimeter = _area_perimeter(self, poly)
            self.print_to_console(f"Aire courante = {area:.4f} m² | Périmètre = {perimeter:.4f} m ({len(self.points)} sommets)")
        self.set_prompt(f"AREA Spécifiez le point suivant ({len(self.points)} définis, Entrée pour terminer) :")
        return True

    def handle_mouse_move(self, point: QgsPointXY):
        if len(self.points) >= 2 and self.rubber_band:
            preview_pts = self.points + [point, self.points[0]]
            self.rubber_band.setToGeometry(QgsGeometry.fromPolygonXY([preview_pts]), None)

    def commit(self) -> bool:
        if len(self.points) >= 3:
            pts_closed = self.points + [self.points[0]]
            poly = QgsGeometry.fromPolygonXY([pts_closed])
            area, perimeter = _area_perimeter(self, poly)
            msg = f"AREA RÉSULTAT : Aire = {area:,.3f} m² ({area/10000:,.4f} ha) | Périmètre = {perimeter:,.3f} m"
            self.print_to_console(msg)
            _status_tip(self.plugin, f"Aire: {area:,.2f} m²")
        elif len(self.points) > 0:
            self.print_to_console("AREA : Moins de 3 points définis, calcul ignoré.")
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class PurgeCommand(CadCommand):
    """AutoCAD 'PURGE' command: purges unused empty layers, blocks, and dangling elements."""

    NAME = "PURGE"
    DESCRIPTION = "Purges unused empty layers and block definitions"
    ALIASES = ["PU", "PURGE"]

    def start(self):
        super().start()
        project = QgsProject.instance()
        purged_layers: List[str] = []
        for lyr_id, lyr in list(project.mapLayers().items()):
            if isinstance(lyr, QgsVectorLayer) and lyr.featureCount() == 0 and lyr.isEditable():
                if lyr.name().startswith("Dessin_") or lyr.name().startswith("CAD_"):
                    lname = lyr.name()
                    project.removeMapLayer(lyr_id)
                    purged_layers.append(lname)

        self.print_to_console(
            f"PURGE Terminé : {len(purged_layers)} calque(s) vide(s) purgé(s) {purged_layers}."
        )
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class UnitsCommand(CadCommand):
    """AutoCAD 'UNITS' command: displays and configures active drawing units and CRS geodetic scale."""

    NAME = "UNITS"
    DESCRIPTION = "Displays drawing units and CRS projection parameters"
    ALIASES = ["UN", "UNITS"]

    def start(self):
        super().start()
        crs = self.canvas_crs()
        units_str = "Mètres"
        try:
            if crs.isValid():
                units_str = QgsUnitTypes.toString(crs.mapUnits())
                if crs.isGeographic():
                    units_str += " (degrés)"
        except Exception:
            if crs.isValid() and crs.isGeographic():
                units_str = "Degrés"

        info = (
            f"--- UNITÉS DE DESSIN CAO / SIG ---\n"
            f"Système de coordonnées (SCR) : {crs.authid()} - {crs.description()}\n"
            f"Unités linéaires de la carte : {units_str}\n"
            f"Précision linéaire d'affichage : 3 décimales (0.001)\n"
            f"Unités angulaires : Degrés décimaux (0.00°)\n"
            f"Base angulaire : 0.0° = Est, sens anti-horaire (Trigonométrique standard)"
        )
        self.print_to_console(info)
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class ZoomCommand(CadCommand):
    """AutoCAD 'ZOOM' command (Z): Extents (E), Window (W), Previous (P), Next (N)."""

    NAME = "ZOOM"
    DESCRIPTION = "Zooms canvas: Extents (E), Window (W), Previous (P)"
    ALIASES = ["Z", "ZOOM"]

    def start(self):
        super().start()
        self.set_prompt("ZOOM Spécifiez une option [Tout/Fenêtre/Précédent/Suivant] :", ["Tout", "Fenêtre", "Précédent", "Suivant"])
        self.print_to_console("ZOOM : options E=Tout, W=Fenêtre, P=Précédent, N=Suivant.")

    def handle_input(self, text: str) -> bool:
        t = text.strip().upper()
        canvas = self.canvas
        if t in ("E", "EXTENTS", "TOUT", "A", "ALL"):
            if canvas:
                canvas.zoomToFullExtent()
            self.print_to_console("Zoom Étendue appliqué.")
            return self.commit()
        elif t in ("P", "PREVIOUS", "PRECEDENT", "PRÉCÉDENT"):
            if canvas is not None and hasattr(canvas, "zoomToPreviousExtent"):
                canvas.zoomToPreviousExtent()
            self.print_to_console("Zoom Précédent appliqué.")
            return self.commit()
        elif t in ("N", "NEXT", "SUIVANT"):
            if canvas is not None and hasattr(canvas, "zoomToNextExtent"):
                canvas.zoomToNextExtent()
            self.print_to_console("Zoom Suivant appliqué.")
            return self.commit()
        elif t in ("W", "WINDOW", "FENETRE", "FENÊTRE"):
            if hasattr(self.plugin, "studio_window") and self.plugin.studio_window:
                self.plugin.studio_window._action_zoom_window()
            return self.commit()
        else:
            self.print_to_console(f"Option ZOOM « {t} » non reconnue. Utilisez E, W, P ou N.")
            return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class PanCommand(CadCommand):
    """AutoCAD 'PAN' command (P): activates interactive pan tool."""

    NAME = "PAN"
    DESCRIPTION = "Activates interactive pan tool"
    ALIASES = ["P", "PAN"]

    def start(self):
        super().start()
        if hasattr(self.plugin, "studio_window") and self.plugin.studio_window:
            self.plugin.studio_window._action_set_pan()
        else:
            try:
                self.iface.actionPan().trigger()
            except Exception:
                pass
        self.print_to_console("Outil Déplacement Pan actif (cliquez et glissez le canevas).")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class RegenCommand(CadCommand):
    """AutoCAD 'REGEN' command (RE): regenerates canvas display and spatial index."""

    NAME = "REGEN"
    DESCRIPTION = "Regenerates canvas view and refreshes spatial index"
    ALIASES = ["RE", "REGEN", "REGENALL", "REA", "REDRAW"]

    def start(self):
        super().start()
        if self.canvas:
            self.canvas.clearCache()
            self.canvas.refresh()
        self.print_to_console("REGEN : Canevas régénéré et réaffiché.")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class JoinCommand(CadCommand):
    """AutoCAD 'JOIN' command (J): joins collinear/touching lines and polylines."""

    NAME = "JOIN"
    DESCRIPTION = "Joins adjacent lines or polylines into a unified continuous polyline"
    ALIASES = ["J", "JOIN"]

    def start(self):
        super().start()
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if not layer or not layer.isValid():
            self.print_to_console("JOIN : Aucun calque linéaire actif.")
            return self.commit()

        selected = []
        try:
            selected = layer.selectedFeatures() if hasattr(layer, "selectedFeatures") else []
        except Exception:
            selected = []
        if len(selected) < 2:
            self.print_to_console("JOIN : Veuillez sélectionner au moins 2 entités linéaires adjacentes à joindre.")
            return self.commit()

        if layer.geometryType() != GEOM_LINE:
            self.print_to_console("JOIN : le calque actif doit être linéaire.")
            return self.commit()
        valid = [f for f in selected if f.hasGeometry() and not f.geometry().isEmpty()]
        geoms = [f.geometry() for f in valid]
        if len(geoms) < 2:
            self.print_to_console("JOIN : Géométries sélectionnées invalides.")
            return self.commit()

        merged = QgsGeometry.collectGeometry(geoms).mergeLines()
        mgr = getattr(self.plugin, "transaction_manager", None)
        if merged is not None and not merged.isNull() and not merged.isEmpty() and mgr is not None:
            parts = merged.asGeometryCollection() if merged.isMultipart() else [merged]
            if len(parts) >= len(geoms):
                self.print_to_console("JOIN : les entités sélectionnées ne sont pas jointives.")
                return self.commit()
            done = 0
            with self.edit_group([layer], "CAD Join"):
                for part in parts:
                    if mgr.add_geometry(part, "CAD JOIN Entités", source_crs=layer.crs(),
                                        target_layer=layer, template_feature=valid[0],
                                        attributes={"Entity_Type": "LWPOLYLINE"}):
                        done += 1
                if done == len(parts):
                    mgr.delete_features(layer, [f.id() for f in valid], "CAD Join")
            self.print_to_console(
                f"JOIN : {len(valid)} entités fusionnées en {done} polyligne(s) continue(s)."
            )
        else:
            self.print_to_console("JOIN : Impossible de fusionner les géométries sélectionnées.")

        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class SplineCommand(CadCommand):
    """AutoCAD 'SPLINE' command (SPL): draws smooth continuous curve through fit points."""

    NAME = "SPLINE"
    DESCRIPTION = "Creates a smooth spline through clicked points"
    ALIASES = ["SPL", "SPLINE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.points: List[QgsPointXY] = []

    def start(self):
        super().start()
        self.points = []
        self.init_rubber_band(GEOM_LINE)
        self.set_prompt("SPLINE Spécifiez le premier point :")
        self.print_to_console("SPLINE : Cliquez sur les points de passage de la spline (Entrée pour terminer) :")

    def handle_input(self, text: str) -> bool:
        t = text.strip().upper()
        if t in ("ENTER", "", "FIN"):
            return self.commit()
        pt = self.parse_coordinate(t, self.points[-1] if self.points else None)
        if pt:
            return self.handle_canvas_click(pt)
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self.points.append(point)
        if len(self.points) >= 2 and self.rubber_band:
            geom = QgsGeometry.fromPolylineXY(self.points)
            try:
                smoothed = geom.smooth(3)
                self.rubber_band.setToGeometry(smoothed, None)
            except Exception:
                self.rubber_band.setToGeometry(geom, None)

        self.set_prompt(f"SPLINE Spécifiez le point suivant ({len(self.points)} points saisis, Entrée pour valider) :")
        return True

    def handle_mouse_move(self, point: QgsPointXY):
        if self.points and self.rubber_band:
            preview_pts = self.points + [point]
            geom = QgsGeometry.fromPolylineXY(preview_pts)
            try:
                self.rubber_band.setToGeometry(geom.smooth(2), None)
            except Exception:
                self.rubber_band.setToGeometry(geom, None)

    def commit(self) -> bool:
        if len(self.points) >= 2:
            geom = QgsGeometry.fromPolylineXY(self.points)
            try:
                geom = geom.smooth(3)
            except Exception:
                pass
            if hasattr(self.plugin, "transaction_manager"):
                attrs = {"Entity_Type": "SPLINE", "Linetype": "Continuous", "Color": "#00ffff"}
                self.add_geom(geom, "CAD Draw SPLINE", attributes=attrs)
                self.print_to_console(f"SPLINE créée avec succès ({len(self.points)} points de contrôle).")
        else:
            self.print_to_console("SPLINE annulée (moins de 2 points définis).")

        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


# =============================================================================
# STANDARD AUTOCAD INQUIRY, TRANSACTION, PALETTE & LAYER COMMANDS
# =============================================================================
class IdCommand(CadCommand):
    """AutoCAD 'ID' command: displays the UCS/CRS coordinates of a specified point."""

    NAME = "ID"
    DESCRIPTION = "Displays the coordinate values of a specified location"
    ALIASES = ["ID", "IDPOINT"]

    def start(self):
        super().start()
        self.set_prompt("ID Spécifiez un point :")

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        if not t:
            return self.commit()
        pt = self.parse_coordinate(t)
        if pt is not None:
            return self.handle_canvas_click(pt)
        self.print_to_console(f"Point invalide « {t} ».")
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        crs = self.canvas_crs()
        crs_str = crs.authid() if crs and crs.isValid() else "Local"
        msg = f"X = {point.x():.4f}   Y = {point.y():.4f}   Z = 0.0000   [{crs_str}]"
        self.print_to_console(msg)
        _status_tip(self.plugin, f"ID: {point.x():.3f}, {point.y():.3f}")
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class ListCommand(CadCommand):
    """AutoCAD 'LIST' / 'LI' command: displays database and geometry info for selected objects."""

    NAME = "LIST"
    DESCRIPTION = "Displays property and geometry data for selected objects"
    ALIASES = ["LI", "LS", "LIST"]

    def start(self):
        super().start()
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if not layer or not layer.isValid():
            self.print_to_console("LIST : Aucun calque actif.")
            return self.commit()
        feats = []
        try:
            feats = list(layer.selectedFeatures())
        except Exception:
            feats = []
        if not feats:
            self.set_prompt("LISTE Sélectionnez un objet (cliquez sur l'entité ou Entrée pour quitter) :")
            self.print_to_console("LIST : Cliquez sur un objet à inspecter :")
            return
        for f in feats[:20]:
            self._print_feature_info(layer, f)
        return self.commit()

    def _print_feature_info(self, layer: QgsVectorLayer, f):
        g = f.geometry()
        wkb = QgsWkbTypes.displayString(g.wkbType()) if g and not g.isNull() else "Null"
        bbox = g.boundingBox() if g and not g.isNull() else None
        extra = ""
        if g and not g.isNull():
            from ..edit.transaction_manager import CadTransactionManager as _Tm
            unit = " m" if layer.crs().isValid() and layer.crs().isGeographic() else ""
            if g.type() == GEOM_LINE:
                extra = f" | Longueur={_Tm._measure_layer_geom(layer, g, False):.4f}{unit}"
            elif g.type() == GEOM_POLYGON:
                extra = (
                    f" | Aire={_Tm._measure_layer_geom(layer, g, True):.4f}"
                    f" | Périmètre={_Tm._measure_layer_geom(layer, g, False):.4f}{unit}"
                )
        bbox_str = f" | BBox=({bbox.xMinimum():.2f},{bbox.yMinimum():.2f})-({bbox.xMaximum():.2f},{bbox.yMaximum():.2f})" if bbox else ""
        self.print_to_console(f"LISTE [{layer.name()}] ID={f.id()} | Type={wkb}{extra}{bbox_str}")

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if layer and layer.isValid():
            f = self.pick_feature(layer, point)
            if f is not None:
                self._print_feature_info(layer, f)
                return self.commit()
        self.print_to_console("LIST : Aucun objet trouvé au point cliqué.")
        return False

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class UndoCommand(CadCommand):
    """AutoCAD 'UNDO' / 'U' command: reverses the most recent edit operation."""

    NAME = "UNDO"
    DESCRIPTION = "Reverses the effect of the last CAD command"
    ALIASES = ["U", "UNDO", "ANNULER"]

    def start(self):
        super().start()
        done = False
        win = getattr(self.plugin, "studio_window", None)
        if win is not None and hasattr(win, "_action_undo"):
            try:
                win._action_undo()
                done = True
            except Exception:
                pass
        if not done:
            layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
            mgr = getattr(self.plugin, "transaction_manager", None)
            if mgr is not None and hasattr(mgr, "undo_last"):
                try:
                    done = bool(mgr.undo_last(layer))
                except Exception:
                    pass
            elif layer is not None and layer.isValid() and layer.undoStack():
                try:
                    layer.undoStack().undo()
                    layer.triggerRepaint()
                    done = True
                except Exception:
                    pass
        self.print_to_console("UNDO : Dernière opération annulée." if done else "UNDO : Rien à annuler.")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class RedoCommand(CadCommand):
    """AutoCAD 'REDO' command: restores the last undone edit operation."""

    NAME = "REDO"
    DESCRIPTION = "Reverses the effects of the previous UNDO command"
    ALIASES = ["REDO", "RETABLIR"]

    def start(self):
        super().start()
        done = False
        win = getattr(self.plugin, "studio_window", None)
        if win is not None and hasattr(win, "_action_redo"):
            try:
                win._action_redo()
                done = True
            except Exception:
                pass
        if not done:
            layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
            mgr = getattr(self.plugin, "transaction_manager", None)
            if mgr is not None and hasattr(mgr, "redo_last"):
                try:
                    done = bool(mgr.redo_last(layer))
                except Exception:
                    pass
            elif layer is not None and layer.isValid() and layer.undoStack():
                try:
                    layer.undoStack().redo()
                    layer.triggerRepaint()
                    done = True
                except Exception:
                    pass
        self.print_to_console("REDO : Opération rétablie." if done else "REDO : Rien à rétablir.")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class LayerCommand(CadCommand):
    """AutoCAD 'LAYER' / 'LA' command: opens or toggles the Layer Properties Manager."""

    NAME = "LAYER"
    DESCRIPTION = "Opens the Layer Properties Manager"
    ALIASES = ["LA", "LAYER", "CALQUE"]

    def start(self):
        super().start()
        win = getattr(self.plugin, "studio_window", None)
        if win is not None and hasattr(win, "_toggle_layers_dock"):
            win._toggle_layers_dock()
            self.print_to_console("LAYER : Gestionnaire des calques basculé.")
        else:
            layers = list(QgsProject.instance().mapLayers().values())
            self.print_to_console(f"LAYER : {len(layers)} calque(s) dans le projet.")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class PropertiesCommand(CadCommand):
    """AutoCAD 'PROPERTIES' / 'PR' command: opens or toggles the Properties palette."""

    NAME = "PROPERTIES"
    DESCRIPTION = "Opens the Properties palette"
    ALIASES = ["PR", "PROPS", "PROPERTIES", "CH", "MO", "PROPRIETES"]

    def start(self):
        super().start()
        win = getattr(self.plugin, "studio_window", None)
        if win is not None and win.isVisible() and hasattr(win, "_toggle_properties_dock"):
            win._toggle_properties_dock()
            self.print_to_console("PROPERTIES : Palette Propriétés basculée.")
        elif hasattr(self.plugin, "toggle_properties_dock"):
            self.plugin.toggle_properties_dock()
            self.print_to_console("PROPERTIES : Palette Propriétés basculée.")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class OptionsCommand(CadCommand):
    """AutoCAD 'OPTIONS' / 'OP' command: displays and toggles CAD drafting settings."""

    NAME = "OPTIONS"
    DESCRIPTION = "Displays and configures CAD drafting options (Grid, Ortho, Polar, Osnap)"
    ALIASES = ["OP", "OPTIONS", "PREFERENCES"]

    def start(self):
        super().start()
        win = getattr(self.plugin, "studio_window", None)
        crs = self.canvas_crs()
        crs_id = crs.authid() if crs and crs.isValid() else "Inconnu"
        if win is not None:
            self.print_to_console(
                f"OPTIONS CAO : GRID={'ON' if getattr(win, 'mode_grid', False) else 'OFF'} | "
                f"ORTHO={'ON' if getattr(win, 'mode_ortho', False) else 'OFF'} | "
                f"POLAR={'ON' if getattr(win, 'mode_polar', False) else 'OFF'} | "
                f"OSNAP={'ON' if getattr(win, 'mode_osnap', False) else 'OFF'} | CRS={crs_id}"
            )
        else:
            self.print_to_console(f"OPTIONS CAO : CRS={crs_id}")
        self.set_prompt("OPTIONS Basculer un paramètre [Grille/Ortho/Polaire/Accrochage] ou Entrée pour quitter :", ["Grille", "Ortho", "Polaire", "Accrochage"])

    def handle_input(self, text: str) -> bool:
        u = text.strip().upper()
        if not u:
            return self.commit()
        win = getattr(self.plugin, "studio_window", None)
        if win is not None:
            if u in ("G", "GRID", "GRILLE") and hasattr(win, "_toggle_grid"):
                win._toggle_grid()
                self.print_to_console(f"GRID = {'ON' if getattr(win, 'mode_grid', False) else 'OFF'}")
                return True
            if u in ("O", "ORTHO") and hasattr(win, "_toggle_ortho"):
                win._toggle_ortho()
                self.print_to_console(f"ORTHO = {'ON' if getattr(win, 'mode_ortho', False) else 'OFF'}")
                return True
            if u in ("P", "POLAR", "POLAIRE") and hasattr(win, "_toggle_polar"):
                win._toggle_polar()
                self.print_to_console(f"POLAR = {'ON' if getattr(win, 'mode_polar', False) else 'OFF'}")
                return True
            if u in ("S", "OSNAP", "SNAP", "ACCROCHAGE") and hasattr(win, "_toggle_osnap"):
                win._toggle_osnap()
                self.print_to_console(f"OSNAP = {'ON' if getattr(win, 'mode_osnap', False) else 'OFF'}")
                return True
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


def _set_layer_visibility(layer_id: str, visible: bool) -> bool:
    try:
        node = QgsProject.instance().layerTreeRoot().findLayer(layer_id)
        if node is not None:
            node.setItemVisibilityChecked(visible)
            return True
    except Exception:
        pass
    return False


class LayFrzCommand(CadCommand):
    """AutoCAD 'LAYFRZ' command: freezes (hides) the active or picked object's layer."""

    NAME = "LAYFRZ"
    DESCRIPTION = "Freezes the layer of the selected object or active layer"
    ALIASES = ["LAYFRZ", "GELCALQUE"]

    def start(self):
        super().start()
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if layer and layer.isValid():
            _set_layer_visibility(layer.id(), False)
            if self.canvas:
                self.canvas.refresh()
            self.print_to_console(f"LAYFRZ : Calque '{layer.name()}' gelé (masqué).")
        else:
            self.print_to_console("LAYFRZ : Aucun calque actif à geler.")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class LayThwCommand(CadCommand):
    """AutoCAD 'LAYTHW' / 'LAYON' command: thaws and turns on all layers."""

    NAME = "LAYTHW"
    DESCRIPTION = "Thaws and turns on all layers in the drawing"
    ALIASES = ["LAYTHW", "LAYON"]

    def start(self):
        super().start()
        count = 0
        for lid in QgsProject.instance().mapLayers():
            if _set_layer_visibility(lid, True):
                count += 1
        if self.canvas:
            self.canvas.refresh()
        self.print_to_console(f"LAYTHW : {count} calque(s) dégelé(s) et affichés.")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class LayOffCommand(CadCommand):
    """AutoCAD 'LAYOFF' command: turns off the active layer."""

    NAME = "LAYOFF"
    DESCRIPTION = "Turns off the active layer"
    ALIASES = ["LAYOFF"]

    def start(self):
        super().start()
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if layer and layer.isValid():
            _set_layer_visibility(layer.id(), False)
            if self.canvas:
                self.canvas.refresh()
            self.print_to_console(f"LAYOFF : Calque '{layer.name()}' désactivé.")
        else:
            self.print_to_console("LAYOFF : Aucun calque actif.")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class LayLckCommand(CadCommand):
    """AutoCAD 'LAYLCK' command: locks (sets read-only) the active layer."""

    NAME = "LAYLCK"
    DESCRIPTION = "Locks the active layer to prevent accidental edits"
    ALIASES = ["LAYLCK", "VERRCALQUE"]

    def start(self):
        super().start()
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if layer and layer.isValid():
            if layer.isEditable():
                if layer.isModified():
                    self.print_to_console(
                        f"LAYLCK : le calque '{layer.name()}' contient des modifications non enregistrées. "
                        "Enregistrez-les ou annulez-les avant de verrouiller."
                    )
                    return self.commit()
                layer.rollBack()   # no pending edit: simply leave edit mode
            layer.setReadOnly(True)
            self.print_to_console(f"LAYLCK : Calque '{layer.name()}' verrouillé (lecture seule).")
        else:
            self.print_to_console("LAYLCK : Aucun calque actif à verrouiller.")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class LayUlkCommand(CadCommand):
    """AutoCAD 'LAYULK' command: unlocks the active layer."""

    NAME = "LAYULK"
    DESCRIPTION = "Unlocks the active layer for editing"
    ALIASES = ["LAYULK"]

    def start(self):
        super().start()
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if layer and layer.isValid():
            layer.setReadOnly(False)
            self.print_to_console(f"LAYULK : Calque '{layer.name()}' déverrouillé.")
        else:
            self.print_to_console("LAYULK : Aucun calque actif.")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class LayIsoCommand(CadCommand):
    """AutoCAD 'LAYISO' command: isolates the active layer by hiding all other layers."""

    NAME = "LAYISO"
    DESCRIPTION = "Isolates the active layer by hiding all other layers"
    ALIASES = ["LAYISO"]

    def start(self):
        super().start()
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)
        if not layer or not layer.isValid():
            self.print_to_console("LAYISO : Aucun calque actif à isoler.")
            return self.commit()
        hidden = 0
        for lid in QgsProject.instance().mapLayers():
            if lid == layer.id():
                _set_layer_visibility(lid, True)
            else:
                if _set_layer_visibility(lid, False):
                    hidden += 1
        if self.canvas:
            self.canvas.refresh()
        self.print_to_console(f"LAYISO : Calque '{layer.name()}' isolé ({hidden} autre(s) calque(s) masqué(s)).")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class LayUnisoCommand(CadCommand):
    """AutoCAD 'LAYUNISO' command: restores visibility of all layers hidden by LAYISO."""

    NAME = "LAYUNISO"
    DESCRIPTION = "Restores all layers hidden by LAYISO"
    ALIASES = ["LAYUNISO"]

    def start(self):
        super().start()
        count = 0
        for lid in QgsProject.instance().mapLayers():
            if _set_layer_visibility(lid, True):
                count += 1
        if self.canvas:
            self.canvas.refresh()
        self.print_to_console(f"LAYUNISO : {count} calque(s) réaffiché(s).")
        return self.commit()

    def handle_input(self, text: str) -> bool:
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True
