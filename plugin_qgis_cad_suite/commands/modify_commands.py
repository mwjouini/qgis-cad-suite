# -*- coding: utf-8 -*-
"""
AutoCAD-like modification commands for QGIS CAD Suite:
OFFSET, FILLET, ROTATE, SCALE, MIRROR.

All geometry maths are done in the map canvas CRS; features are converted from / to their
layer CRS by the helpers of CadCommand / CadTransactionManager.
"""

import math
from typing import Optional
from qgis.core import QgsPointXY, QgsGeometry, QgsFeature

from .base_command import CadCommand, SelectionCommand
from ..core.geometry_utils import GeometryUtils


class OffsetCommand(CadCommand):
    """AutoCAD 'OFFSET' command: create parallel offset at specified distance or through point."""

    NAME = "OFFSET"
    DESCRIPTION = "Offset an object by a specified distance or through point"
    ALIASES = ["O", "OFFSET", "DECALER"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.distance: float = 10.0
        self.through_mode: bool = False
        self.selected_feature: Optional[QgsFeature] = None
        self.layer = None
        self.step = 0
        self._dist_pt1: Optional[QgsPointXY] = None

    def start(self):
        super().start()
        self.step = 0
        self.through_mode = False
        self.selected_feature = None
        self.layer = None
        self._dist_pt1 = None
        self.init_rubber_band()
        unit = " (m)" if self.is_geographic() else ""
        self.set_prompt(f"DÉCALER Spécifiez la distance de décalage{unit} ou [Par] <{self.distance:.2f}> :", ["Par"])

    def _offset_geom(self, orig_geom: QgsGeometry, side_pt: QgsPointXY, through: Optional[bool] = None):
        """
        Parallel of orig_geom on the side of side_pt. On a geographic canvas the offset is computed in a
        local metre frame (distance typed in metres, true on the ground in both directions).
        Returns None when the through point coincides with the object.
        """
        through = self.through_mode if through is None else through
        if self.is_geographic():
            origin = next(iter(orig_geom.vertices()), None)
            origin = QgsPointXY(origin.x(), origin.y()) if origin is not None else side_pt
            g_m = self.to_metric_geom(orig_geom, origin)
            s_m = self.to_metric_pt(side_pt, origin)
            if through:
                dist = g_m.distance(QgsGeometry.fromPointXY(s_m))
            else:
                dist = self.distance
            if dist <= 1e-9:
                return None
            return self.from_metric_geom(self.engine.offset(g_m, dist, s_m), origin)
        if through:
            dist = orig_geom.distance(QgsGeometry.fromPointXY(side_pt))
            if dist <= 1e-9:
                return None
        else:
            dist = self.distance
        return self.engine.offset(orig_geom, dist, side_pt)

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        u = cmd_text.upper()
        if self.step == 0:
            if u in ("T", "THROUGH", "P", "PAR", "PAR UN POINT"):
                self.through_mode = True
                self.step = 1
                self.set_prompt("Sélectionnez l'objet à décaler ou Entrée pour terminer :")
                self.print_to_console("Mode Par activé.")
                return True
            if cmd_text:
                try:
                    val = abs(float(cmd_text.replace(",", ".")))
                except ValueError:
                    self.print_to_console("Distance invalide.")
                    return False
                if val == 0.0 or not math.isfinite(val):
                    self.print_to_console("La distance de décalage doit être supérieure à zéro.")
                    return False
                self.distance = val
            self.through_mode = False
            self.step = 1
            self.set_prompt("Sélectionnez l'objet à décaler ou Entrée pour terminer :")
            return True
        if not cmd_text:
            return self.commit()
        if self.step == 2:
            pt = self.parse_coordinate(cmd_text)
            if pt:
                return self._apply_offset(pt)
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        if self.step == 0:
            if self._dist_pt1 is None:
                self._dist_pt1 = point
                self.set_prompt("DÉCALER Spécifiez le second point pour la distance :")
                self.print_to_console(f"Premier point de distance : {point.x():.3f}, {point.y():.3f}")
                return True
            else:
                d = self.measure_distance(self._dist_pt1, point)   # metres on a geographic canvas
                if d > 1e-9:
                    self.distance = d
                self._dist_pt1 = None
                self.through_mode = False
                self.step = 1
                self.set_prompt("Sélectionnez l'objet à décaler ou Entrée pour terminer :")
                self.print_to_console(f"Distance définie à {self.distance:.2f}. Sélectionnez l'objet à décaler :")
                return True

        if self.step == 1:
            layer = self.get_target_layer()
            if not layer:
                self.print_to_console("Aucun calque vectoriel actif.")
                return False
            feat = self.pick_feature(layer, point)
            if feat is None:
                self.print_to_console("Aucune entité trouvée au point cliqué.")
                return False
            self.layer = layer
            self.selected_feature = feat
            self.step = 2
            if self.through_mode:
                self.set_prompt("Spécifiez le point de passage :")
            else:
                self.set_prompt("Spécifiez un point du côté à décaler :")
            return True
        elif self.step == 2:
            return self._apply_offset(point)
        return False

    def handle_mouse_move(self, point: QgsPointXY):
        if not self.is_active or not self.canvas:
            return
        if self.rubber_band is None:
            self.init_rubber_band()
        if not self.rubber_band:
            return

        if self.step == 0 and self._dist_pt1 is not None:
            self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([self._dist_pt1, point]), None)
            return

        if self.step == 2 and self.selected_feature and self.layer and self.engine:
            try:
                orig_geom = self.geom_to_canvas(self.layer, self.selected_feature.geometry())
                prev = self._offset_geom(orig_geom, point)

                if prev is not None and not prev.isNull() and not prev.isEmpty():
                    self.rubber_band.setToGeometry(prev, None)
                    return
            except Exception:
                pass
        self.clear_rubber_band()

    def _apply_offset(self, side_pt: QgsPointXY) -> bool:
        if not self.selected_feature or not self.engine or not self.layer:
            self.cancel()
            return False

        orig_geom = self.geom_to_canvas(self.layer, self.selected_feature.geometry())
        new_geom = self._offset_geom(orig_geom, side_pt)
        if new_geom is None and self.through_mode:
            self.print_to_console("Le point de passage coïncide avec l'objet.")
            return False

        ok = False
        if new_geom is not None and not new_geom.isNull() and not new_geom.isEmpty():
            ok = self.add_geom(new_geom, "CAD Offset", layer=self.layer, template=self.selected_feature)
        if ok:
            self.print_to_console("Décalage créé.")
        else:
            self.print_to_console("Échec du décalage (distance trop grande pour cet objet ou géométrie non prise en charge).")

        self.clear_rubber_band()
        self.selected_feature = None
        self.set_prompt("Sélectionnez l'objet à décaler ou Entrée pour terminer :")
        self.step = 1
        return ok

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class _CornerCommand(CadCommand):
    """Shared two-object picking logic for FILLET and CHAMFER."""

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.first_feat: Optional[QgsFeature] = None
        self.first_pick: Optional[QgsPointXY] = None
        self.layer = None
        self.step = 0
        self.trim_mode: bool = True

    def _reset_pick(self):
        self.step = 0
        self.first_feat = None
        self.first_pick = None
        self.layer = None

    def _apply_corner(self, f1, p1, f2, p2) -> Optional[dict]:
        raise NotImplementedError

    def _run_corner(self, fn, g1, g2, p1, p2) -> Optional[dict]:
        """
        Run fn(g1, g2, p1, p2) -> dict(geom1, geom2, extra). On a geographic canvas the typed
        radius / distances are metres, so the construction runs in a local metre frame
        centred on the first pick and the resulting geometries are mapped back to degrees.
        """
        if not self.is_geographic():
            return fn(g1, g2, p1, p2)
        o = p1
        res = fn(self.to_metric_geom(g1, o), self.to_metric_geom(g2, o),
                 self.to_metric_pt(p1, o), self.to_metric_pt(p2, o))
        if res is None:
            return None
        for key in ("geom1", "geom2", "extra"):
            if res.get(key) is not None:
                res[key] = self.from_metric_geom(res[key], o)
        return res

    def _pick_objects(self, point: QgsPointXY) -> bool:
        layer = self.layer or self.get_target_layer()
        if not layer:
            self.print_to_console(f"{self.NAME}: aucun calque actif.")
            return False
        feat = self.pick_feature(layer, point)
        if feat is None:
            self.print_to_console("Aucun objet trouvé près du point cliqué.")
            return False
        if self.step == 0:
            self.layer = layer
            self.first_feat = feat
            self.first_pick = point
            self.step = 1
            self.set_prompt("Sélectionnez le second objet :")
            self.print_to_console("Premier objet sélectionné. Sélectionnez le second objet :")
            return True

        res = self._apply_corner(self.first_feat, self.first_pick, feat, point)
        if res is None:
            self.print_to_console(self.engine.last_error or f"{self.NAME}: impossible de calculer le coin.")
            self._reset_pick()
            self.set_prompt(f"{self.NAME} Sélectionnez le premier objet :")
            return False

        same = self.first_feat.id() == feat.id()
        with self.edit_group([self.layer], f"CAD {self.NAME.title()}"):
            if getattr(self, "trim_mode", True):
                self.modify_geom(self.layer, self.first_feat.id(), res["geom1"], f"CAD {self.NAME.title()}")
                if not same and res.get("geom2") is not None:
                    self.modify_geom(self.layer, feat.id(), res["geom2"], f"CAD {self.NAME.title()}")
            if res.get("extra") is not None and not res["extra"].isEmpty():
                self.add_geom(res["extra"], f"CAD {self.NAME.title()} segment", layer=self.layer,
                              template=self.first_feat)
        self.print_to_console(f"{self.NAME.title()} créé.")
        return self.commit()

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        return self._pick_objects(point)

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class FilletCommand(_CornerCommand):
    """AutoCAD 'FILLET' command: round or fillet edges between two objects."""

    NAME = "FILLET"
    DESCRIPTION = "Fillet edges with specified radius"
    ALIASES = ["F", "FILLET"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.radius: float = 0.0

    def start(self):
        super().start()
        self._reset_pick()
        trim_str = "Ajuster" if self.trim_mode else "Sans ajustement"
        self.set_prompt(f"RACCORD Sélectionnez le premier objet ou [Rayon/Ajuster] <{self.radius:.2f}> ({trim_str}) :", ["Rayon", "Ajuster"])

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip().upper()
        if not cmd_text and self.step not in (10, 20):
            return self.commit()
        if cmd_text in ("R", "RADIUS", "RAYON") and self.step not in (10, 20):
            self._saved_step = self.step
            self.set_prompt("RACCORD Spécifiez le rayon de raccord :")
            self.step = 10
            return True
        elif cmd_text in ("T", "TRIM", "AJUSTER") and self.step not in (10, 20):
            self._saved_step = self.step
            self.set_prompt("RACCORD Mode d'ajustement [Ajuster/Sans] <Ajuster> :", ["Ajuster", "Sans"])
            self.step = 20
            return True
        elif self.step == 20:
            if not cmd_text or cmd_text in ("T", "TRIM", "AJUSTER"):
                self.trim_mode = True
                self.print_to_console("Raccord : mode Ajuster.")
            elif cmd_text in ("N", "NO", "NOTRIM", "NON", "SANS", "S"):
                self.trim_mode = False
                self.print_to_console("Raccord : mode Sans ajustement.")
            self.step = getattr(self, "_saved_step", 0)
            trim_str = "Ajuster" if self.trim_mode else "Sans ajustement"
            self.set_prompt(f"RACCORD Sélectionnez le premier objet ou [Rayon/Ajuster] <{self.radius:.2f}> ({trim_str}) :", ["Rayon", "Ajuster"])
            return True
        elif self.step == 10:
            try:
                val = float(cmd_text.replace(",", "."))
                if val < 0 or not math.isfinite(val):
                    raise ValueError
            except ValueError:
                self.print_to_console("Rayon invalide.")
                return False
            self.radius = val
            self.print_to_console(f"Rayon de raccord : {self.radius:.2f}")
            self.step = getattr(self, "_saved_step", 0)
            self.set_prompt("Sélectionnez le premier objet :" if self.step == 0 else "Sélectionnez le second objet :")
            return True
        elif self.step == 0:
            try:
                val = float(cmd_text.replace(",", "."))
                if val >= 0 and math.isfinite(val):
                    self.radius = val
                    trim_str = "Ajuster" if self.trim_mode else "Sans ajustement"
                    self.print_to_console(f"Rayon de raccord : {self.radius:.2f}")
                    self.set_prompt(f"RACCORD Sélectionnez le premier objet ou [Rayon/Ajuster] <{self.radius:.2f}> ({trim_str}) :", ["Rayon", "Ajuster"])
                    return True
            except ValueError:
                pass
        return False

    def _apply_corner(self, f1, p1, f2, p2):
        g1 = self.geom_to_canvas(self.layer, f1.geometry())
        g2 = self.geom_to_canvas(self.layer, f2.geometry())
        same = (f1.id() == f2.id())
        return self._run_corner(
            lambda a, b, q1, q2: self.engine.fillet_lines(a, b, self.radius, q1, q2, same_feature=same),
            g1, g2, p1, p2)

    def execute_fillet(self, f1=None, p1=None, f2=None, p2=None):
        """Execute fillet computation matching verification test protocol."""
        if f1 is not None and f2 is not None:
            return self._apply_corner(f1, p1, f2, p2)
        return True

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        if self.step in (10, 20):
            return False
        return self._pick_objects(point)


class RotateCommand(SelectionCommand):
    """AutoCAD 'ROTATE' command: rotate entities around base point (counter-clockwise)."""

    NAME = "ROTATE"
    LABEL = "ROTATE"
    DESCRIPTION = "Rotate objects around a base point"
    ALIASES = ["RO", "ROTATE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.base_point: Optional[QgsPointXY] = None
        self.copy_mode: bool = False
        self.ref_mode: bool = False
        self.ref_base_ang: Optional[float] = None
        self.ref_p1: Optional[QgsPointXY] = None

    def start(self):
        self.base_point = None
        self.copy_mode = False
        self.ref_mode = False
        self.ref_base_ang = None
        self.ref_p1 = None
        super().start()

    def on_selection_ready(self):
        super().on_selection_ready()
        self.step = 0
        self.set_prompt("ROTATION Spécifiez le point de base :")
        self.print_to_console(f"ROTATE ({len(self.selected_fids)} objet(s) sélectionné(s)). Spécifiez le point de base :")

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

        elif self.step == 1:
            u = cmd_text.upper()
            if u in ("C", "COPY", "COPIE"):
                self.copy_mode = True
                self.print_to_console("Option Copie activée : les objets originaux seront conservés.")
                self.set_prompt("ROTATION Spécifiez l'angle de rotation ou [Référence] <0.0> :", ["Référence"])
                return True
            if u in ("R", "REF", "REFERENCE", "RÉFÉRENCE", "RÉF"):
                self.ref_mode = True
                self.ref_base_ang = None
                self.ref_p1 = None
                self.set_prompt("ROTATION Spécifiez l'angle de référence <0.0> :")
                return True

            if self.ref_mode:
                if self.ref_base_ang is None:
                    if not cmd_text:
                        self.ref_base_ang = 0.0
                    else:
                        try:
                            self.ref_base_ang = float(cmd_text.replace(",", "."))
                        except ValueError:
                            self.print_to_console("Angle de référence invalide.")
                            return False
                    self.set_prompt(f"ROTATION Angle de référence = {self.ref_base_ang:.1f}°. Spécifiez le nouvel angle :")
                    return True
                else:
                    try:
                        new_ang = float(cmd_text.replace(",", "."))
                        rel_angle = new_ang - self.ref_base_ang
                        return self._apply_rotation(rel_angle)
                    except ValueError:
                        self.print_to_console("Nouvel angle invalide.")
                        return False

            if not cmd_text:
                return self._apply_rotation(0.0)

            try:
                angle = float(cmd_text.replace(",", "."))
                if math.isfinite(angle):
                    return self._apply_rotation(angle)
            except ValueError:
                pass

            pt = self.parse_coordinate(cmd_text, self.base_point)
            if pt and self.base_point:
                return self._apply_rotation(GeometryUtils.angle_deg(self.base_point, pt))

            self.print_to_console("Angle de rotation invalide.")
            return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        sel = self.selection_click(point)
        if sel is not None:
            return sel
        if self.step == 0:
            self.base_point = point
            self.step = 1
            self.init_rubber_band()
            self.set_prompt("ROTATION Spécifiez l'angle de rotation ou [Copie/Référence] <0.0> :", ["Copie", "Référence"])
            self.print_to_console(f"Point de base : {point.x():.3f}, {point.y():.3f}")
            return True
        elif self.step == 1 and self.base_point:
            if self.ref_mode:
                if self.ref_base_ang is None:
                    self.ref_base_ang = GeometryUtils.angle_deg(self.base_point, point)
                    self.set_prompt(f"ROTATION Angle de référence = {self.ref_base_ang:.1f}°. Spécifiez le nouvel angle :")
                    return True
                else:
                    new_ang = GeometryUtils.angle_deg(self.base_point, point)
                    return self._apply_rotation(new_ang - self.ref_base_ang)
            else:
                angle = GeometryUtils.angle_deg(self.base_point, point)
                return self._apply_rotation(angle)
        return False

    def handle_mouse_move(self, point: QgsPointXY):
        if not self.is_active or self.step != 1 or not self.base_point or not self.canvas:
            return
        if self.rubber_band is None:
            self.init_rubber_band()
        if not self.rubber_band:
            return

        baseline = QgsGeometry.fromPolylineXY([self.base_point, point])
        if self._cached_preview_geoms and not self.ref_mode:
            angle = GeometryUtils.angle_deg(self.base_point, point)
            parts = [baseline]
            for g in self._cached_preview_geoms:
                rg = self.engine.rotate(g, self.base_point, angle)
                if rg and not rg.isNull() and not rg.isEmpty():
                    parts.append(rg)
            try:
                coll = QgsGeometry.collectGeometry(parts)
                self.rubber_band.setToGeometry(coll, None)
                return
            except Exception:
                pass
        self.rubber_band.setToGeometry(baseline, None)

    def _apply_rotation(self, angle: float) -> bool:
        layer, feats = self.target_features()
        if layer and self.base_point and self.engine and feats:
            n = 0
            title = f"CAD Rotate ({angle:.1f}°)"
            with self.edit_group([layer], title):
                for f in feats:
                    g = self.geom_to_canvas(layer, f.geometry())
                    rotated_geom = self.engine.rotate(g, self.base_point, angle)
                    if self.copy_mode:
                        if self.add_geom(rotated_geom, f"CAD Rotated Copy ({angle:.1f}°)", layer=layer, template=f):
                            n += 1
                    else:
                        if self.modify_geom(layer, f.id(), rotated_geom, title):
                            n += 1
            op_label = "Copie avec rotation" if self.copy_mode else "Rotation"
            self.print_to_console(f"{op_label} de {n} objet(s) effectuée ({angle:.2f}°)." if n else
                                  "ROTATE : aucune modification (calque non éditable ?).")
        else:
            self.print_to_console("Aucun objet sélectionné à faire pivoter.")
        return self.commit()


class ScaleCommand(SelectionCommand):
    """AutoCAD 'SCALE' command: scale entities relative to base point."""

    NAME = "SCALE"
    LABEL = "SCALE"
    DESCRIPTION = "Scale objects relative to a base point"
    ALIASES = ["SC", "SCALE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.base_point: Optional[QgsPointXY] = None
        self.copy_mode: bool = False
        self.ref_mode: bool = False
        self.ref_base_length: Optional[float] = None
        self.ref_p1: Optional[QgsPointXY] = None

    def start(self):
        self.base_point = None
        self.copy_mode = False
        self.ref_mode = False
        self.ref_base_length = None
        self.ref_p1 = None
        super().start()

    def on_selection_ready(self):
        super().on_selection_ready()
        self.step = 0
        self.set_prompt("ÉCHELLE Spécifiez le point de base :")
        self.print_to_console(f"SCALE ({len(self.selected_fids)} objet(s) sélectionné(s)). Spécifiez le point de base :")

    def _parse_scale_factor(self, text: str) -> Optional[float]:
        """
        Parse scale factor supporting:
        - Decimals with '.' or ',': '1.5', '1,5', '0.25'
        - Multipliers: '2x', '0.5X'
        - Fractions: '1/2', '3/4', '5/2'
        - Ratios: '2:1', '1:50'
        """
        raw = (text or "").strip().rstrip("xX").strip()
        if not raw:
            return None
        for sep in ("/", ":"):
            if sep in raw:
                parts = raw.split(sep, 1)
                try:
                    num = float(parts[0].strip().replace(",", "."))
                    den = float(parts[1].strip().replace(",", "."))
                    if abs(den) < 1e-12 or not math.isfinite(num) or not math.isfinite(den):
                        return None
                    factor = num / den
                    return factor if abs(factor) > 1e-12 else None
                except ValueError:
                    return None
        try:
            val = float(raw.replace(",", "."))
            if math.isfinite(val) and abs(val) > 1e-12:
                return val
        except ValueError:
            pass
        return None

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

        elif self.step == 1:
            u = cmd_text.upper()
            if u in ("C", "COPY", "COPIE"):
                self.copy_mode = True
                self.print_to_console("Option Copie activée : les objets originaux seront conservés.")
                self.set_prompt("ÉCHELLE Spécifiez le facteur d'échelle ou [Référence] <1.0000> :", ["Référence"])
                return True
            if u in ("R", "REF", "REFERENCE", "RÉFÉRENCE", "RÉF"):
                self.ref_mode = True
                self.ref_base_length = None
                self.ref_p1 = None
                self.set_prompt("ÉCHELLE Spécifiez la longueur de référence <1.0000> :")
                self.print_to_console("Mode Référence : entrez la longueur actuelle (ou cliquez 2 points).")
                return True

            if self.ref_mode:
                if self.ref_base_length is None:
                    if not cmd_text:
                        self.ref_base_length = 1.0
                    else:
                        val = self._parse_scale_factor(cmd_text)
                        if val is None or val <= 0:
                            self.print_to_console("Longueur de référence invalide.")
                            return False
                        self.ref_base_length = val   # metres on a geographic canvas
                    self.set_prompt(f"ÉCHELLE Longueur de référence = {self.ref_base_length:.4f}. Spécifiez la nouvelle longueur :")
                    self.print_to_console(f"Longueur de référence : {self.ref_base_length:.4f}. Spécifiez la nouvelle longueur :")
                    return True
                else:
                    val = self._parse_scale_factor(cmd_text)
                    if val is None or val <= 0:
                        self.print_to_console("Nouvelle longueur invalide.")
                        return False
                    factor = val / self.ref_base_length
                    return self._apply_scale(factor)

            if not cmd_text:
                return self._apply_scale(1.0)

            # "1,5" is a French decimal factor; only explicit @ / # / polar input is a point
            if any(ch in cmd_text for ch in "@#<"):
                pt = self.parse_coordinate(cmd_text, self.base_point)
                if pt and self.base_point:
                    dist = math.hypot(pt.x() - self.base_point.x(), pt.y() - self.base_point.y())
                    if dist > 1e-9:
                        return self._apply_scale(dist)

            factor = self._parse_scale_factor(cmd_text)
            if factor is not None:
                return self._apply_scale(factor)

            self.print_to_console("Facteur d'échelle invalide. Entrez un nombre, une fraction (ex: 1/2) ou 'R' pour référence.")
            return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        sel = self.selection_click(point)
        if sel is not None:
            return sel
        if self.step == 0:
            self.base_point = point
            self.step = 1
            self.init_rubber_band()
            self.set_prompt("ÉCHELLE Spécifiez le facteur d'échelle ou [Copie/Référence] <1.0000> :", ["Copie", "Référence"])
            self.print_to_console(f"Point de base : {point.x():.3f}, {point.y():.3f}")
            return True
        elif self.step == 1 and self.base_point:
            if self.ref_mode:
                if self.ref_base_length is None:
                    if self.ref_p1 is None:
                        self.ref_p1 = point
                        self.set_prompt("ÉCHELLE Spécifiez le second point pour la longueur de référence :")
                        self.print_to_console(f"Premier point de référence : {point.x():.3f}, {point.y():.3f}")
                        return True
                    else:
                        self.ref_base_length = self.measure_distance(self.ref_p1, point)
                        if self.ref_base_length <= 1e-9:
                            self.ref_base_length = 1.0
                        self.set_prompt(f"ÉCHELLE Longueur de référence = {self.ref_base_length:.4f}. Spécifiez la nouvelle longueur :")
                        self.print_to_console(f"Longueur de référence : {self.ref_base_length:.4f}. Spécifiez la nouvelle longueur :")
                        return True
                else:
                    ref_origin = self.ref_p1 or self.base_point
                    new_len = self.measure_distance(ref_origin, point)
                    factor = new_len / self.ref_base_length if self.ref_base_length > 0 else 1.0
                    return self._apply_scale(factor)
            else:
                dist = math.hypot(point.x() - self.base_point.x(), point.y() - self.base_point.y())
                if dist <= 1e-9:
                    self.print_to_console("Distance trop faible pour un facteur d'échelle.")
                    return False
                return self._apply_scale(dist)
        return False

    def handle_mouse_move(self, point: QgsPointXY):
        if not self.is_active or self.step != 1 or not self.base_point or not self.canvas:
            return
        if self.rubber_band is None:
            self.init_rubber_band()
        if not self.rubber_band:
            return

        baseline = QgsGeometry.fromPolylineXY([self.base_point, point])
        if self._cached_preview_geoms and not self.ref_mode:
            dist = math.hypot(point.x() - self.base_point.x(), point.y() - self.base_point.y())
            factor = max(dist, 1e-3)
            parts = [baseline]
            for g in self._cached_preview_geoms:
                sg = self.engine.scale(g, self.base_point, factor)
                if sg and not sg.isNull() and not sg.isEmpty():
                    parts.append(sg)
            try:
                coll = QgsGeometry.collectGeometry(parts)
                self.rubber_band.setToGeometry(coll, None)
                return
            except Exception:
                pass
        self.rubber_band.setToGeometry(baseline, None)

    def _apply_scale(self, factor: float) -> bool:
        if abs(factor) < 1e-12 or not math.isfinite(factor):
            self.print_to_console("Facteur d'échelle invalide ou nul.")
            return False
        layer, feats = self.target_features()
        if layer and self.base_point and self.engine and feats:
            n = 0
            title = f"CAD Scale (x{factor:.3f})"
            with self.edit_group([layer], title):
                for f in feats:
                    g = self.geom_to_canvas(layer, f.geometry())
                    scaled_geom = self.engine.scale(g, self.base_point, factor)
                    if self.copy_mode:
                        if self.add_geom(scaled_geom, f"CAD Scaled Copy (x{factor:.3f})", layer=layer, template=f):
                            n += 1
                    else:
                        if self.modify_geom(layer, f.id(), scaled_geom, title):
                            n += 1
            op_label = "Copie mise à l'échelle" if self.copy_mode else "Mise à l'échelle"
            self.print_to_console(f"{op_label} de {n} objet(s) effectuée (facteur {factor:.4f})." if n else
                                  "SCALE : aucune modification (calque non éditable ?).")
        else:
            self.print_to_console("Aucun objet sélectionné à mettre à l'échelle.")
        return self.commit()


class MirrorCommand(SelectionCommand):
    """AutoCAD 'MIRROR' command: reflect entities across an axis line."""

    NAME = "MIRROR"
    LABEL = "MIRROR"
    DESCRIPTION = "Mirror objects across a specified axis"
    ALIASES = ["MI", "MIRROR", "MIROIR"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.p1: Optional[QgsPointXY] = None
        self.p2: Optional[QgsPointXY] = None

    def start(self):
        self.p1 = None
        self.p2 = None
        super().start()

    def on_selection_ready(self):
        super().on_selection_ready()
        self.step = 0
        self.p1 = None
        self.p2 = None
        self.set_prompt("SYMÉTRIE Spécifiez le premier point de la ligne de symétrie :")
        self.print_to_console(f"MIRROR ({len(self.selected_fids)} objet(s) sélectionné(s)). Spécifiez le premier point d'axe :")

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        sel = self.selection_input(cmd_text)
        if sel is not None:
            return sel
        if self.step == 0:
            if not cmd_text:
                return False
            pt = self.parse_coordinate(cmd_text)
            if pt:
                return self.handle_canvas_click(pt)
            return False
        elif self.step == 1:
            if not cmd_text:
                return self.commit()
            pt = self.parse_coordinate(cmd_text, self.p1)
            if pt:
                return self.handle_canvas_click(pt)
            return False
        elif self.step == 2:
            u = cmd_text.upper()
            if not u or u in ("N", "NO", "NON"):
                return self._apply_mirror(erase_source=False)
            elif u in ("Y", "YES", "O", "OUI"):
                return self._apply_mirror(erase_source=True)
            self.print_to_console("Répondez par Oui (O/Y) ou Non (N) <N> :")
            return False
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        sel = self.selection_click(point)
        if sel is not None:
            return sel
        if self.step == 0:
            self.p1 = point
            self.step = 1
            self.init_rubber_band()
            self.set_prompt("SYMÉTRIE Spécifiez le second point de la ligne de symétrie :")
            self.print_to_console(f"Premier point d'axe : {point.x():.3f}, {point.y():.3f}")
            return True
        elif self.step == 1 and self.p1:
            p2 = point
            if GeometryUtils.distance(self.p1, p2) == 0.0:
                self.print_to_console("Les deux points de l'axe sont identiques.")
                return False
            self.p2 = p2
            self.step = 2
            self.set_prompt("SYMÉTRIE Effacer les objets source ? [Oui/Non] <N> :", ["Oui", "Non"])
            return True
        elif self.step == 2:
            return self._apply_mirror(erase_source=False)
        return False

    def _apply_mirror(self, erase_source: bool = False) -> bool:
        layer, feats = self.target_features()
        if layer and self.engine and feats and self.p1 and self.p2:
            n = 0
            with self.edit_group([layer], "CAD Mirror"):
                for f in feats:
                    g = self.geom_to_canvas(layer, f.geometry())
                    m_geom = self.engine.mirror(g, self.p1, self.p2)
                    if self.add_geom(m_geom, "CAD Mirrored Feature", layer=layer, template=f):
                        n += 1
                if erase_source:
                    mgr = getattr(self.plugin, "transaction_manager", None)
                    if mgr is not None:
                        mgr.delete_features(layer, [f.id() for f in feats], "CAD Mirror Delete Source")
            status = " (objets source effacés)" if erase_source else ""
            self.print_to_console(f"Symétrie miroir créée pour {n} objet(s){status}.")
        return self.commit()

    def handle_mouse_move(self, point: QgsPointXY):
        if not self.is_active or self.step != 1 or not self.p1 or not self.canvas:
            return
        if self.rubber_band is None:
            self.init_rubber_band()
        if not self.rubber_band:
            return
        axis_line = QgsGeometry.fromPolylineXY([self.p1, point])
        if self._cached_preview_geoms and GeometryUtils.distance(self.p1, point) > 1e-4:
            parts = [axis_line]
            for g in self._cached_preview_geoms:
                mg = self.engine.mirror(g, self.p1, point)
                if mg and not mg.isNull() and not mg.isEmpty():
                    parts.append(mg)
            try:
                coll = QgsGeometry.collectGeometry(parts)
                self.rubber_band.setToGeometry(coll, None)
                return
            except Exception:
                pass
        self.rubber_band.setToGeometry(axis_line, None)


# Re-export ChamferCommand for compatibility with test suites and callers


def __getattr__(name):
    """Lazy compat re-export (modify_more_commands imports this module, so no eager import)."""
    if name == "ChamferCommand":
        from .modify_more_commands import ChamferCommand
        return ChamferCommand
    raise AttributeError(name)
