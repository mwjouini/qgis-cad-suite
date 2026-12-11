# -*- coding: utf-8 -*-
"""
AutoCAD-like annotation commands for QGIS CAD Suite:
TEXT, MTEXT, DIMENSION (DIMLINEAR, DIMALIGNED, DIMRADIUS, DIMANGULAR),
LEADER (MLEADER, GISLEADER), and TABLE (AutoCAD BOM schedule generation & inspection).
"""

import math
import uuid
import re
from typing import Optional, List, Dict, Any, Tuple
from qgis.core import (
    QgsPointXY,
    QgsGeometry,
    QgsFeature,
    QgsVectorLayer,
    QgsFeatureRequest,
)

from .base_command import CadCommand, GEOM_LINE, GEOM_POLYGON, GEOM_POINT


def _create_arrowhead(tip: QgsPointXY, direction_angle: float, size: float) -> List[QgsPointXY]:
    """
    Constructs a closed filled triangular arrowhead pointing in direction_angle towards tip.
    Returns:
        List of [tip, wing1, wing2, tip] representing the closed triangle polygon/polyline.
    """
    half_ang = math.radians(16.0)
    back1 = direction_angle + math.pi - half_ang
    back2 = direction_angle + math.pi + half_ang
    w1 = QgsPointXY(tip.x() + size * math.cos(back1), tip.y() + size * math.sin(back1))
    w2 = QgsPointXY(tip.x() + size * math.cos(back2), tip.y() + size * math.sin(back2))
    return [tip, w1, w2, tip]


def extract_municipal_attributes(feat: QgsFeature, layer: QgsVectorLayer) -> Dict[str, Any]:
    """
    Intelligently inspect and parse municipal engineering attributes from a QGIS feature:
    - Node / Manhole / Regard: TN (Terrain Naturel / Tampon), Fe (Fil d'eau / Radier), Pr (Profondeur = TN - Fe).
    - Pipeline / Conduite / Collecteur: Diamètre (Ø / DN), Matériau, Pente, Longueur.
    - Identity / Designation: Code, Numéro, Type d'ouvrage.
    Formats a clean multi-line label matching real municipal engineering plans.
    """
    res: Dict[str, Any] = {
        "id_val": str(feat.id()),
        "designation": "",
        "tn": None,
        "fe": None,
        "pr": None,
        "diametre": None,
        "materiau": None,
        "longueur": None,
        "pente": None,
        "lines": [],
        "formatted_text": "",
        "summary": "",
    }

    if not feat.isValid() or not layer or not layer.isValid():
        return res

    fnames = {f.name().lower(): f.name() for f in layer.fields()}

    def get_attr(*candidates: str) -> Optional[Any]:
        for cand in candidates:
            cand_l = cand.lower()
            if cand_l in fnames:
                v = feat[fnames[cand_l]]
                if v is not None and str(v).strip() != "" and str(v).lower() != "null":
                    return v
        return None

    def parse_float(val: Any) -> Optional[float]:
        if val is None:
            return None
        try:
            s = str(val).replace(",", ".").strip()
            # extract first numeric float in string if mixed (e.g. "124.50 m")
            m = re.search(r"[-+]?\d*\.?\d+", s)
            if m:
                flt = float(m.group(0))
                return flt if not math.isnan(flt) else None
        except Exception:
            pass
        return None

    # 1. Identification
    id_cand = get_attr("code_ouv", "code_cana", "id_sig", "numero", "identifiant", "code", "ref", "id", "fid")
    if id_cand is not None:
        res["id_val"] = str(id_cand)

    desig_cand = get_attr("type_ouvrage", "designation", "type", "nom", "libelle", "nature", "fonction")
    if desig_cand is not None:
        res["designation"] = str(desig_cand)

    # 2. Elevation attributes (TN, Fe, Pr)
    tn_raw = get_attr("z_tampon", "tn", "z_tn", "cote_tn", "cot_tn", "alt_tn", "z_sol", "altitude_tampon", "tampon", "z_couvercle", "z_surface", "cote_tampon", "z_haut")
    res["tn"] = parse_float(tn_raw)

    fe_raw = get_attr("z_radier", "fe", "z_fe", "cote_fe", "cot_fe", "alt_fe", "z_radier_m", "fil_eau", "cote_fil_eau", "z_fond", "radier", "cote_radier", "z_bas")
    res["fe"] = parse_float(fe_raw)

    pr_raw = get_attr("profondeur", "prof", "pr", "h_chute", "hauteur", "prof_m", "chute")
    res["pr"] = parse_float(pr_raw)

    # Auto-calculate depth Pr = abs(TN - Fe) if both exist and Pr not directly given
    if res["pr"] is None and res["tn"] is not None and res["fe"] is not None:
        res["pr"] = round(abs(res["tn"] - res["fe"]), 2)

    # 3. Network attributes (Diamètre, Matériau, Longueur, Pente)
    diam_raw = get_attr("diametre", "diam_mm", "diam", "dn", "diametre_nom", "dimension", "diameter", "diam_ext")
    if diam_raw is not None:
        d_val = parse_float(diam_raw)
        if d_val is not None:
            if d_val >= 10.0:
                res["diametre"] = f"Ø {int(round(d_val))} mm"
            elif d_val > 0.0:
                # e.g. 0.30 m
                res["diametre"] = f"Ø {int(round(d_val * 1000))} mm"
            else:
                res["diametre"] = str(diam_raw)
        else:
            s_diam = str(diam_raw).strip()
            if not s_diam.startswith("Ø") and not s_diam.upper().startswith("DN"):
                s_diam = f"Ø {s_diam}"
            res["diametre"] = s_diam

    mat_raw = get_attr("materiau", "material", "mat", "code_mat", "materiel")
    if mat_raw is not None:
        s_mat = str(mat_raw).strip()
        mat_map = {
            "00": "Indéterminé",
            "01": "Béton",
            "02": "Béton armé",
            "03": "Fonte",
            "04": "PVC",
            "05": "PEHD",
            "06": "Grès",
            "07": "Acier",
            "08": "Fibre ciment",
        }
        res["materiau"] = mat_map.get(s_mat, s_mat)

    len_raw = get_attr("longueur_m", "longueur", "length", "len")
    if len_raw is not None:
        l_val = parse_float(len_raw)
        if l_val is not None:
            res["longueur"] = f"L = {l_val:.2f} m"
    elif feat.hasGeometry() and feat.geometry().type() == GEOM_LINE:
        glen = feat.geometry().length()
        if glen > 0.0:
            res["longueur"] = f"L = {glen:.2f} m"

    pente_raw = get_attr("pente", "pente_pourcent", "slope")
    if pente_raw is not None:
        p_val = parse_float(pente_raw)
        if p_val is not None:
            res["pente"] = f"Pente = {p_val:.1f} %"
        else:
            res["pente"] = f"Pente = {pente_raw}"

    # 4. Assemble Multi-line Plan Label
    lines: List[str] = []

    # Header / Title line
    is_node = any(k in fnames for k in ("z_tampon", "z_radier", "code_ouv", "type_ouvrage")) or (
        feat.hasGeometry() and feat.geometry().type() == GEOM_POINT
    )
    is_network = any(k in fnames for k in ("code_cana", "diametre", "diam_mm", "fonccanass")) or (
        feat.hasGeometry() and feat.geometry().type() == GEOM_LINE
    )

    if is_node:
        prefix = "Regard" if "regard" in res["designation"].lower() or "ouv" in fnames else "Ouvrage"
        header = f"{prefix} n° {res['id_val']}"
        if res["designation"] and res["designation"].lower() != prefix.lower():
            header += f" [{res['designation']}]"
        lines.append(header)
    elif is_network:
        lines.append(f"Collecteur {res['id_val']}")
    else:
        title = res["designation"] or res["id_val"]
        lines.append(f"[{layer.name()}] {title}")

    # Elevation data
    if res["tn"] is not None:
        lines.append(f"TN : {res['tn']:.2f} m")
    if res["fe"] is not None:
        lines.append(f"Fe : {res['fe']:.2f} m")
    if res["pr"] is not None:
        lines.append(f"Pr : {res['pr']:.2f} m")

    # Network data
    if res["diametre"]:
        lines.append(f"Diamètre : {res['diametre']}")
    if res["materiau"] and res["materiau"].lower() not in ("indéterminé", "non renseigné"):
        lines.append(f"Matériau : {res['materiau']}")
    if res["pente"]:
        lines.append(res["pente"])
    if res["longueur"]:
        lines.append(res["longueur"])

    # Fallback to general attributes if nothing specific was found
    if len(lines) <= 1:
        general_candidates = ["nom", "name", "section", "numero", "surface", "libelle", "ref", "commune"]
        for gc in general_candidates:
            if gc in fnames:
                v = feat[fnames[gc]]
                if v is not None and str(v).strip():
                    lines.append(f"{fnames[gc]}: {v}")
                    if len(lines) >= 3:
                        break

    res["lines"] = lines
    res["formatted_text"] = "\n".join(lines)
    res["summary"] = " | ".join(lines)
    return res


class TextCommand(CadCommand):
    """
    AutoCAD 'TEXT' / 'DTEXT' command: place single-line or multiline text annotation in drawing.
    Prompts for:
    1. Insertion point (clic canvas or X,Y) or options [Hauteur/Rotation/Cadre]
    2. Text Height (in MapUnits)
    3. Rotation angle (degrees)
    4. Text string (supports \\P or \\n for multiline)
    """

    NAME = "TEXT"
    DESCRIPTION = "Creates a single-line or multiline text annotation"
    ALIASES = ["DT", "DTEXT", "T", "TEXT"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.pos: Optional[QgsPointXY] = None
        self.text_content: str = "Texte CAO"
        self.text_height: float = 2.5
        self.text_angle: float = 0.0
        self.text_frame: bool = False
        self.step: int = 0
        self.is_multiline: bool = False

    def start(self):
        super().start()
        self.step = 0
        self.pos = None
        us = self.unit_scale()
        self.text_height = max(0.5 * us, 2.5 * us)
        self.text_angle = 0.0
        self.text_frame = False
        self.init_rubber_band(GEOM_LINE)
        self.set_prompt("TEXT Spécifiez le point d'insertion ou [Hauteur/Rotation/Cadre] :", ["Hauteur", "Rotation", "Cadre"])
        self.print_to_console("TEXT : Cliquez sur le point d'insertion ou tapez X,Y :")

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        t_upper = t.upper()

        # Step 0: Insertion point or options
        if self.step == 0:
            if t_upper in ("H", "HAUTEUR", "HEIGHT"):
                self.set_prompt(f"TEXT Spécifiez la hauteur du texte <{self.text_height:.2f}> :")
                self.print_to_console(f"Spécifiez la hauteur du texte <{self.text_height:.2f}> :")
                self.step = 10  # height prompt
                return True
            elif t_upper in ("R", "ROTATION", "ANGLE"):
                self.set_prompt(f"TEXT Spécifiez l'angle de rotation <{self.text_angle:.1f}°> :")
                self.print_to_console(f"Spécifiez l'angle de rotation <{self.text_angle:.1f}°> :")
                self.step = 20  # angle prompt
                return True
            elif t_upper in ("C", "CADRE", "FRAME"):
                self.text_frame = not self.text_frame
                state = "activé" if self.text_frame else "désactivé"
                self.print_to_console(f"Cadre de texte {state}.")
                return True

            pt = self.parse_coordinate(t)
            if pt:
                return self.handle_canvas_click(pt)
            if not t:
                self.cancel()
                return True
            return False

        # Step 10: Specific height option
        elif self.step == 10:
            try:
                if t:
                    self.text_height = abs(float(t.replace(",", ".")))
                self.print_to_console(f"Hauteur fixée à {self.text_height:.2f} unités.")
            except Exception:
                pass
            self.step = 0
            self.set_prompt("TEXT Spécifiez le point d'insertion :")
            return True

        # Step 20: Specific rotation option
        elif self.step == 20:
            try:
                if t:
                    self.text_angle = float(t.replace(",", ".")) % 360.0
                self.print_to_console(f"Rotation fixée à {self.text_angle:.1f}°.")
            except Exception:
                pass
            self.step = 0
            self.set_prompt("TEXT Spécifiez le point d'insertion :")
            return True

        # Step 1: Height after point
        elif self.step == 1:
            if t:
                try:
                    self.text_height = abs(float(t.replace(",", ".")))
                except Exception:
                    pass
            self.step = 2
            self.set_prompt(f"TEXT Spécifiez l'angle de rotation du texte <{self.text_angle:.1f}°> :")
            self.print_to_console(f"Hauteur : {self.text_height:.2f}. Spécifiez l'angle de rotation <{self.text_angle:.1f}°> :")
            return True

        # Step 2: Rotation after point
        elif self.step == 2:
            if t:
                try:
                    self.text_angle = float(t.replace(",", ".")) % 360.0
                except Exception:
                    pass
            self.step = 3
            self.set_prompt(f"TEXT Entrez le texte <{self.text_content}> :")
            self.print_to_console(f"Angle : {self.text_angle:.1f}°. Tapez le texte (utilisez \\P pour saut de ligne) :")
            return True

        # Step 3: Text content
        elif self.step == 3:
            if t:
                # Standard AutoCAD MTEXT newline separator is \P or \p
                self.text_content = t.replace(r"\P", "\n").replace(r"\p", "\n")
            return self._commit_text()

        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        if self.step == 0:
            self.pos = point
            self.step = 1
            self.set_prompt(f"TEXT Spécifiez la hauteur du texte <{self.text_height:.2f}> :")
            self.print_to_console(f"Point d'insertion : ({point.x():.2f}, {point.y():.2f}). Hauteur <{self.text_height:.2f}> :")
            return True
        elif self.step == 1:
            if self.pos:
                dist = math.hypot(point.x() - self.pos.x(), point.y() - self.pos.y())
                if dist > 1e-4:
                    self.text_height = dist
            self.step = 2
            self.set_prompt(f"TEXT Spécifiez l'angle de rotation <{self.text_angle:.1f}°> :")
            self.print_to_console(f"Hauteur fixée à {self.text_height:.2f}. Spécifiez l'angle (cliquez ou tapez degrés) :")
            return True
        elif self.step == 2:
            if self.pos:
                dx = point.x() - self.pos.x()
                dy = point.y() - self.pos.y()
                if math.hypot(dx, dy) > 1e-4:
                    self.text_angle = math.degrees(math.atan2(dy, dx)) % 360.0
            self.step = 3
            self.set_prompt(f"TEXT Entrez le texte <{self.text_content}> :")
            self.print_to_console(f"Angle fixé à {self.text_angle:.1f}°. Tapez le texte :")
            return True
        elif self.step == 3:
            return self._commit_text()
        return False

    def _commit_text(self) -> bool:
        if not self.pos:
            self.cancel()
            return False

        layer = self.get_target_layer()
        geom = QgsGeometry.fromPointXY(self.pos)
        is_multi = "\n" in self.text_content or self.is_multiline
        cad_type = "MTEXT" if is_multi else "TEXT"

        attrs = {
            "Entity_Type": cad_type,
            "Cad_Type": cad_type,
            "Text": self.text_content,
            "Note": self.text_content,
            "Layer": "ANNO_TEXT",
            "Color": "#ffffff",
            "Height": round(self.text_height, 3),
            "Angle": round(self.text_angle, 2),
            "Text_Frame": 1 if self.text_frame else 0,
            "Text_X": self.pos.x(),
            "Text_Y": self.pos.y(),
        }

        mgr = getattr(self.plugin, "transaction_manager", None)
        if mgr is not None:
            point_layer = mgr.get_or_create_cad_layer("Point", preferred=layer)
            frame_geom = self._generate_text_frame() if self.text_frame else None
            line_layer = None
            if frame_geom and not frame_geom.isEmpty():
                line_layer = mgr.get_or_create_cad_layer("LineString", preferred=layer)
            with self.edit_group([point_layer, line_layer], f"CAD Text '{self.text_content[:20]}'"):
                self.add_geom(geom, f"CAD Text '{self.text_content[:20]}'", attributes=attrs, layer=point_layer)
                # Generate geometric text frame box if enabled
                if line_layer is not None:
                    frame_attrs = {
                        "Entity_Type": "TEXT_FRAME",
                        "Cad_Type": "TEXT_FRAME",
                        "Layer": "ANNO_TEXT",
                        "Color": "#ffffff",
                        "Lineweight": 0.25,
                    }
                    self.add_geom(frame_geom, "CAD Text Frame", attributes=frame_attrs, layer=line_layer)
        else:
            self.add_geom(geom, f"CAD Text '{self.text_content[:20]}'", attributes=attrs)

        lines_cnt = len(self.text_content.splitlines())
        frame_msg = " [Cadre actif]" if self.text_frame else ""
        self.print_to_console(
            f"Texte ({cad_type}) placé à ({self.pos.x():.2f}, {self.pos.y():.2f}) "
            f"| H={self.text_height:.2f} | Ang={self.text_angle:.1f}° | Lignes={lines_cnt}{frame_msg}."
        )
        return self.commit()

    def _generate_text_frame(self) -> Optional[QgsGeometry]:
        """Calculates bounding box frame rectangle aligned with text rotation angle."""
        if not self.pos:
            return None
        lines = self.text_content.splitlines() or [self.text_content]
        max_len = max(len(l) for l in lines) if lines else 10
        char_w = 0.65 * self.text_height
        box_w = max_len * char_w + 1.2 * self.text_height
        box_h = len(lines) * self.text_height * 1.35 + 0.8 * self.text_height

        # Unrotated box corners relative to pos (lower-left anchored with slight margin)
        dx_pad = -0.4 * self.text_height
        dy_pad = -0.4 * self.text_height
        corners = [
            (dx_pad, dy_pad),
            (dx_pad + box_w, dy_pad),
            (dx_pad + box_w, dy_pad + box_h),
            (dx_pad, dy_pad + box_h),
            (dx_pad, dy_pad),
        ]

        rad = math.radians(self.text_angle)
        cos_a = math.cos(rad)
        sin_a = math.sin(rad)

        pts = []
        for cx, cy in corners:
            rx = cx * cos_a - cy * sin_a
            ry = cx * sin_a + cy * cos_a
            pts.append(QgsPointXY(self.pos.x() + rx, self.pos.y() + ry))

        return QgsGeometry.fromPolylineXY(pts)

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class MTextCommand(TextCommand):
    """
    AutoCAD 'MTEXT' command:
    Step 0: Specify first corner
    Step 1: Specify opposite corner (bounding box)
    Step 2: Enter multiline text (supports \\P or \\n paragraph formatting)
    """

    NAME = "MTEXT"
    DESCRIPTION = "Creates a multiline text object with first corner, opposite corner, and paragraph formatting"
    ALIASES = ["MT", "MTEXT"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.is_multiline = True
        self.p_first: Optional[QgsPointXY] = None
        self.p_opp: Optional[QgsPointXY] = None
        self.text_width: float = 0.0
        self.text_height_box: float = 0.0
        self.text_content: str = "Texte Multiligne\nAutoCAD"

    def start(self):
        super().start()
        self.p_first = None
        self.p_opp = None
        self.text_width = 0.0
        self.text_height_box = 0.0
        self.init_rubber_band(GEOM_POLYGON)
        self.set_prompt("MTEXT Spécifiez le premier coin :")
        self.print_to_console("MTEXT : Spécifiez le premier coin du rectangle de texte :")

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        if self.step == 0:
            pt = self.parse_coordinate(t)
            if pt:
                return self.handle_canvas_click(pt)
            if not t:
                self.cancel()
                return True
            return False
        elif self.step == 1:
            pt = self.parse_coordinate(t, self.p_first)
            if pt:
                return self.handle_canvas_click(pt)
            try:
                # If numeric value provided (height / dimension)
                self.text_height = abs(float(t.replace(",", ".")))
                self.step = 2
                return True
            except Exception:
                pass
            self.step = 2
            if t:
                self.text_content = t.replace(r"\P", "\n").replace(r"\p", "\n")
                return self._commit_text()
            return True
        elif self.step == 2:
            if t:
                self.text_content = t.replace(r"\P", "\n").replace(r"\p", "\n")
            return self._commit_text()
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        if self.step == 0:
            self.p_first = point
            self.pos = point
            self.step = 1
            self.set_prompt("MTEXT Spécifiez le coin opposé :")
            self.print_to_console(f"Premier coin fixé à ({point.x():.2f}, {point.y():.2f}). Indiquez le coin opposé :")
            return True
        elif self.step == 1:
            self.p_opp = point
            self.text_width = abs(point.x() - self.p_first.x())
            self.text_height_box = abs(point.y() - self.p_first.y())
            self.step = 2
            self.set_prompt(f"MTEXT Entrez le texte multiligne <{self.text_content}> :")
            self.print_to_console(
                f"Rectangle défini (L={self.text_width:.2f}, H={self.text_height_box:.2f}). "
                f"Tapez le texte multiligne (utilisez \\P pour saut de paragraphe) :"
            )
            return True
        elif self.step == 2:
            return self._commit_text()
        return False

    def handle_mouse_move(self, point: QgsPointXY):
        if self.step == 1 and self.p_first and self.rubber_band:
            x1, y1 = self.p_first.x(), self.p_first.y()
            x2, y2 = point.x(), point.y()
            box_pts = [
                QgsPointXY(x1, y1),
                QgsPointXY(x2, y1),
                QgsPointXY(x2, y2),
                QgsPointXY(x1, y2),
                QgsPointXY(x1, y1),
            ]
            self.rubber_band.setToGeometry(QgsGeometry.fromPolygonXY([box_pts]), None)


class DimensionCommand(CadCommand):
    """
    AutoCAD 'DIMENSION' / 'DIMLINEAR' / 'DIMALIGNED' / 'DIMRADIUS' / 'DIMANGULAR' command.
    Generates authentic AutoCAD dimension geometries:
    - Dimension line
    - Extension lines
    - Closed filled triangular arrowheads
    - Precise measurement labels
    """

    NAME = "DIMENSION"
    DESCRIPTION = "Creates a linear, aligned, radial, diameter, or angular dimension line with arrowheads"
    ALIASES = ["DIM", "DIMENSION"]

    def __init__(self, plugin, iface, mode: str = "LINEAR"):
        super().__init__(plugin, iface)
        self.p1: Optional[QgsPointXY] = None
        self.p2: Optional[QgsPointXY] = None
        self.p3: Optional[QgsPointXY] = None
        self.dim_mode = mode.upper()
        self.step: int = 0

    def start(self):
        super().start()
        self.step = 0
        self.p1 = None
        self.p2 = None
        self.p3 = None
        self.init_rubber_band(GEOM_LINE)

        if self.dim_mode == "RADIUS":
            self.set_prompt("DIMRADIUS Spécifiez le centre ou cliquez sur le cercle/arc :")
            self.print_to_console("DIMRADIUS : Cliquez sur le centre ou le rayon à mesurer.")
        elif self.dim_mode == "DIAMETER":
            self.set_prompt("DIMDIAMETER Spécifiez le centre du cercle/arc (ou premier point du diamètre) :")
            self.print_to_console("DIMDIAMETER : Cliquez sur le centre ou premier bord du diamètre.")
        elif self.dim_mode == "ANGULAR":
            self.set_prompt("DIMANGULAR Spécifiez le sommet de l'angle :")
            self.print_to_console("DIMANGULAR : Cliquez sur le sommet de l'angle.")
        elif self.dim_mode == "ALIGNED":
            self.set_prompt("DIMALIGNED Spécifiez la première origine de la ligne d'attache :")
            self.print_to_console("DIMALIGNED : Cliquez sur le premier point à coter.")
        else:
            self.set_prompt("DIMLINEAR Spécifiez la première origine de la ligne d'attache :")
            self.print_to_console("DIMLINEAR : Cliquez sur le premier point de la cote linéaire.")

    def handle_input(self, text: str) -> bool:
        t = text.strip()
        ref_pt = self.p2 if self.p2 else self.p1
        pt = self.parse_coordinate(t, ref_pt)
        if pt:
            return self.handle_canvas_click(pt)
        if self.step >= 2:
            # Enter validates default placement
            return self._commit_dimension()
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        if self.dim_mode in ("RADIUS", "DIAMETER"):
            if self.p1 is None:
                self.p1 = point
                self.step = 1
                lbl = "DIMDIAMETER" if self.dim_mode == "DIAMETER" else "DIMRADIUS"
                self.set_prompt(f"{lbl} Spécifiez un point sur la circonférence :")
                self.print_to_console(f"Centre défini à ({point.x():.2f}, {point.y():.2f}). Cliquez sur le bord :")
                return True
            else:
                if point == self.p1:
                    self.print_to_console("Rayon nul : choisissez un point différent du centre.")
                    return False
                self.p2 = point
                return self._commit_dimension()

        elif self.dim_mode == "ANGULAR":
            if self.p1 is None:
                self.p1 = point
                self.step = 1
                self.set_prompt("DIMANGULAR Spécifiez le premier point de rayon :")
                self.print_to_console(f"Sommet défini à ({point.x():.2f}, {point.y():.2f}). Cliquez sur le premier rayon :")
                return True
            elif self.p2 is None:
                self.p2 = point
                self.step = 2
                self.set_prompt("DIMANGULAR Spécifiez le second point de rayon :")
                self.print_to_console("Premier rayon défini. Cliquez sur le second rayon :")
                return True
            else:
                self.p3 = point
                return self._commit_dimension()

        else:
            # LINEAR or ALIGNED mode
            if self.p1 is None:
                self.p1 = point
                self.step = 1
                self.set_prompt("Spécifiez la seconde origine de la ligne d'attache :")
                self.print_to_console(f"Premier point : ({point.x():.2f}, {point.y():.2f}). Cliquez sur le second point :")
                return True
            elif self.p2 is None:
                if point == self.p1:
                    self.print_to_console("Les deux origines sont identiques : choisissez un autre point.")
                    return False
                self.p2 = point
                self.step = 2
                return self._commit_dimension()
            else:
                self.p3 = point
                return self._commit_dimension()

    def handle_mouse_move(self, point: QgsPointXY):
        if not self.rubber_band:
            return
        if self.dim_mode in ("RADIUS", "DIAMETER"):
            if self.p1:
                if self.dim_mode == "DIAMETER":
                    opp = QgsPointXY(2.0 * self.p1.x() - point.x(), 2.0 * self.p1.y() - point.y())
                    self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([opp, point]), None)
                else:
                    self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([self.p1, point]), None)
        elif self.dim_mode == "ANGULAR":
            if self.p1 and self.p2:
                self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([self.p2, self.p1, point]), None)
            elif self.p1:
                self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([self.p1, point]), None)
        else:
            if self.p1 and self.p2:
                # Preview dimension line at mouse position
                geom, _ = self._build_linear_geom(self.p1, self.p2, point)
                self.rubber_band.setToGeometry(geom, None)
            elif self.p1:
                self.rubber_band.setToGeometry(QgsGeometry.fromPolylineXY([self.p1, point]), None)

    def _build_linear_geom(
        self, p1: QgsPointXY, p2: QgsPointXY, offset_pt: Optional[QgsPointXY] = None
    ) -> Tuple[QgsGeometry, dict]:
        """Builds AutoCAD dimension line, extension lines, and arrowheads."""
        us = self.unit_scale()
        dist_geom = math.hypot(p2.x() - p1.x(), p2.y() - p1.y())
        if dist_geom <= 1e-9:
            dist_geom = 1.0 * us

        dim_value = self.measure_distance(p1, p2)
        arrow_size = max(0.8 * us, min(2.5 * us, dist_geom * 0.15))
        overshoot = 1.25 * arrow_size

        if self.dim_mode == "LINEAR" and offset_pt is not None:
            mid_x = (p1.x() + p2.x()) / 2.0
            mid_y = (p1.y() + p2.y()) / 2.0
            dx_pull = abs(offset_pt.x() - mid_x)
            dy_pull = abs(offset_pt.y() - mid_y)

            # If pulled horizontally beyond vertical tolerance -> Vertical dimension
            if dx_pull > dy_pull and abs(p2.y() - p1.y()) > 1e-4:
                dim_x = offset_pt.x()
                dim_val = abs(p2.y() - p1.y())
                dim_p1 = QgsPointXY(dim_x, p1.y())
                dim_p2 = QgsPointXY(dim_x, p2.y())
                sign_x = 1.0 if dim_x >= mid_x else -1.0
                ext1 = [p1, QgsPointXY(dim_x + sign_x * overshoot, p1.y())]
                ext2 = [p2, QgsPointXY(dim_x + sign_x * overshoot, p2.y())]
                dim_line = [dim_p1, dim_p2]
                arr_sz = max(0.8 * us, min(2.5 * us, dim_val * 0.15))
                arrow1 = _create_arrowhead(dim_p1, math.pi / 2.0 if p1.y() < p2.y() else -math.pi / 2.0, arr_sz)
                arrow2 = _create_arrowhead(dim_p2, -math.pi / 2.0 if p1.y() < p2.y() else math.pi / 2.0, arr_sz)
                geom = QgsGeometry.fromMultiPolylineXY([dim_line, ext1, ext2, arrow1, arrow2])
                attrs = {
                    "Entity_Type": "DIMENSION",
                    "Cad_Type": "DIMLINEAR",
                    "Text": f"{dim_val:.2f}",
                    "Note": f"{dim_val:.2f}",
                    "Layer": "ANNO_DIMS",
                    "Color": "#ffff00",
                    "Lineweight": 0.25,
                    "Length_m": round(dim_val, 3),
                    "Text_X": dim_x,
                    "Text_Y": mid_y,
                }
                return geom, attrs
            elif abs(p2.x() - p1.x()) > 1e-4:
                # Horizontal dimension
                dim_y = offset_pt.y()
                dim_val = abs(p2.x() - p1.x())
                dim_p1 = QgsPointXY(p1.x(), dim_y)
                dim_p2 = QgsPointXY(p2.x(), dim_y)
                sign_y = 1.0 if dim_y >= mid_y else -1.0
                ext1 = [p1, QgsPointXY(p1.x(), dim_y + sign_y * overshoot)]
                ext2 = [p2, QgsPointXY(p2.x(), dim_y + sign_y * overshoot)]
                dim_line = [dim_p1, dim_p2]
                arr_sz = max(0.8 * us, min(2.5 * us, dim_val * 0.15))
                arrow1 = _create_arrowhead(dim_p1, 0.0 if p1.x() < p2.x() else math.pi, arr_sz)
                arrow2 = _create_arrowhead(dim_p2, math.pi if p1.x() < p2.x() else 0.0, arr_sz)
                geom = QgsGeometry.fromMultiPolylineXY([dim_line, ext1, ext2, arrow1, arrow2])
                attrs = {
                    "Entity_Type": "DIMENSION",
                    "Cad_Type": "DIMLINEAR",
                    "Text": f"{dim_val:.2f}",
                    "Note": f"{dim_val:.2f}",
                    "Layer": "ANNO_DIMS",
                    "Color": "#ffff00",
                    "Lineweight": 0.25,
                    "Length_m": round(dim_val, 3),
                    "Text_X": mid_x,
                    "Text_Y": dim_y,
                }
                return geom, attrs

        if offset_pt is not None:
            # Perpendicular projection of offset_pt onto line p1->p2
            vx = p2.x() - p1.x()
            vy = p2.y() - p1.y()
            nx = -vy / dist_geom
            ny = vx / dist_geom
            offset_dist = (offset_pt.x() - p1.x()) * nx + (offset_pt.y() - p1.y()) * ny
            if abs(offset_dist) < 0.5 * us:
                offset_dist = 6.0 * us if offset_dist >= 0 else -6.0 * us
        else:
            offset_dist = 6.0 * us

        nx = -(p2.y() - p1.y()) / dist_geom * offset_dist
        ny = (p2.x() - p1.x()) / dist_geom * offset_dist

        dim_p1 = QgsPointXY(p1.x() + nx, p1.y() + ny)
        dim_p2 = QgsPointXY(p2.x() + nx, p2.y() + ny)

        ext_dir_x = nx / (math.hypot(nx, ny) or 1.0)
        ext_dir_y = ny / (math.hypot(nx, ny) or 1.0)

        ext1 = [p1, QgsPointXY(dim_p1.x() + ext_dir_x * overshoot, dim_p1.y() + ext_dir_y * overshoot)]
        ext2 = [p2, QgsPointXY(dim_p2.x() + ext_dir_x * overshoot, dim_p2.y() + ext_dir_y * overshoot)]
        dim_line = [dim_p1, dim_p2]

        # Arrowheads at dim_p1 (pointing towards dim_p1 from dim_p2) and dim_p2
        angle_p1_p2 = math.atan2(dim_p2.y() - dim_p1.y(), dim_p2.x() - dim_p1.x())
        arrow1 = _create_arrowhead(dim_p1, angle_p1_p2 + math.pi, arrow_size)
        arrow2 = _create_arrowhead(dim_p2, angle_p1_p2, arrow_size)

        geom = QgsGeometry.fromMultiPolylineXY([dim_line, ext1, ext2, arrow1, arrow2])
        text_x = (dim_p1.x() + dim_p2.x()) / 2.0
        text_y = (dim_p1.y() + dim_p2.y()) / 2.0

        attrs = {
            "Entity_Type": "DIMENSION",
            "Cad_Type": "DIMALIGNED" if self.dim_mode == "ALIGNED" else "DIMLINEAR",
            "Text": f"{dim_value:.2f}",
            "Note": f"{dim_value:.2f}",
            "Layer": "ANNO_DIMS",
            "Color": "#ffff00",
            "Lineweight": 0.25,
            "Length_m": round(dim_value, 3),
            "Text_X": text_x,
            "Text_Y": text_y,
        }
        return geom, attrs

    def _commit_dimension(self) -> bool:
        if self.dim_mode == "RADIUS":
            if not self.p1 or not self.p2:
                self.cancel()
                return False
            radius = self.measure_distance(self.p1, self.p2)
            us = self.unit_scale()
            arrow_size = max(0.8 * us, min(2.5 * us, radius * 0.15))
            ang = math.atan2(self.p2.y() - self.p1.y(), self.p2.x() - self.p1.x())
            arrow = _create_arrowhead(self.p2, ang, arrow_size)
            geom = QgsGeometry.fromMultiPolylineXY([[self.p1, self.p2], arrow])
            dim_text = f"R {radius:.2f}"
            attrs = {
                "Entity_Type": "DIMENSION",
                "Cad_Type": "DIMRADIUS",
                "Text": dim_text,
                "Note": dim_text,
                "Layer": "ANNO_DIMS",
                "Color": "#ffff00",
                "Lineweight": 0.25,
                "Length_m": round(radius, 3),
                "Text_X": self.p2.x(),
                "Text_Y": self.p2.y(),
            }
            if hasattr(self.plugin, "transaction_manager"):
                self.add_geom(geom, f"CAD Cote Rayon ({dim_text})", attributes=attrs)
            self.print_to_console(f"Cote de rayon créée avec flèche : {dim_text}.")
            return self.commit()

        elif self.dim_mode == "DIAMETER":
            if not self.p1 or not self.p2:
                self.cancel()
                return False
            radius = self.measure_distance(self.p1, self.p2)
            diameter = 2.0 * radius
            us = self.unit_scale()
            arrow_size = max(0.8 * us, min(2.5 * us, radius * 0.15))
            opp = QgsPointXY(2.0 * self.p1.x() - self.p2.x(), 2.0 * self.p1.y() - self.p2.y())
            ang = math.atan2(self.p2.y() - opp.y(), self.p2.x() - opp.x())
            arrow1 = _create_arrowhead(opp, ang + math.pi, arrow_size)
            arrow2 = _create_arrowhead(self.p2, ang, arrow_size)
            geom = QgsGeometry.fromMultiPolylineXY([[opp, self.p2], arrow1, arrow2])
            dim_text = f"Ø {diameter:.2f}"
            attrs = {
                "Entity_Type": "DIMENSION",
                "Cad_Type": "DIMDIAMETER",
                "Text": dim_text,
                "Note": dim_text,
                "Layer": "ANNO_DIMS",
                "Color": "#ffff00",
                "Lineweight": 0.25,
                "Length_m": round(diameter, 3),
                "Text_X": self.p1.x(),
                "Text_Y": self.p1.y(),
            }
            if hasattr(self.plugin, "transaction_manager"):
                self.add_geom(geom, f"CAD Cote Diamètre ({dim_text})", attributes=attrs)
            self.print_to_console(f"Cote de diamètre créée avec flèches : {dim_text}.")
            return self.commit()

        elif self.dim_mode == "ANGULAR":
            if not self.p1 or not self.p2 or not self.p3:
                self.cancel()
                return False
            v = self.p1
            a1 = math.atan2(self.p2.y() - v.y(), self.p2.x() - v.x())
            a2 = math.atan2(self.p3.y() - v.y(), self.p3.x() - v.x())
            sweep = (a2 - a1 + math.pi) % (2.0 * math.pi) - math.pi
            deg = abs(math.degrees(sweep))
            a2 = a1 + sweep
            dim_text = f"{deg:.1f}°"

            r = min(math.hypot(self.p2.x() - v.x(), self.p2.y() - v.y()), math.hypot(self.p3.x() - v.x(), self.p3.y() - v.y()))
            if r <= 1e-4:
                r = 10.0 * self.unit_scale()

            steps = 20
            arc_pts = []
            for i in range(steps + 1):
                t = a1 + (a2 - a1) * (i / steps)
                arc_pts.append(QgsPointXY(v.x() + r * math.cos(t), v.y() + r * math.sin(t)))

            us = self.unit_scale()
            arrow_size = max(0.8 * us, min(2.5 * us, r * 0.15))
            arrow1 = _create_arrowhead(arc_pts[0], a1 - math.pi / 2.0 if sweep > 0 else a1 + math.pi / 2.0, arrow_size)
            arrow2 = _create_arrowhead(arc_pts[-1], a2 + math.pi / 2.0 if sweep > 0 else a2 - math.pi / 2.0, arrow_size)

            geom = QgsGeometry.fromMultiPolylineXY([arc_pts, arrow1, arrow2])
            mid_angle = (a1 + a2) / 2.0
            text_x = v.x() + r * 1.15 * math.cos(mid_angle)
            text_y = v.y() + r * 1.15 * math.sin(mid_angle)

            attrs = {
                "Entity_Type": "DIMENSION",
                "Cad_Type": "DIMANGULAR",
                "Text": dim_text,
                "Note": dim_text,
                "Layer": "ANNO_DIMS",
                "Color": "#ffff00",
                "Lineweight": 0.25,
                "Length_m": round(deg, 2),
                "Text_X": text_x,
                "Text_Y": text_y,
            }
            if hasattr(self.plugin, "transaction_manager"):
                self.add_geom(geom, f"CAD Cote Angulaire ({dim_text})", attributes=attrs)
            self.print_to_console(f"Cote angulaire créée avec flèches : {dim_text}.")
            return self.commit()

        else:
            if not self.p1 or not self.p2:
                self.cancel()
                return False
            geom, attrs = self._build_linear_geom(self.p1, self.p2, self.p3)
            dim_text = attrs["Text"]
            if hasattr(self.plugin, "transaction_manager"):
                self.add_geom(geom, f"CAD Cote ({dim_text})", attributes=attrs)
            self.print_to_console(f"Cote linéaire créée avec attaches et flèches : {dim_text}.")
            return self.commit()

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class DimLinearCommand(DimensionCommand):
    """AutoCAD 'DIMLINEAR' / 'DIMLIN' command."""
    NAME = "DIMLINEAR"
    ALIASES = ["DIMLINEAR", "DIMLIN", "DLI"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface, mode="LINEAR")


class DimAlignedCommand(DimensionCommand):
    """AutoCAD 'DIMALIGNED' command."""
    NAME = "DIMALIGNED"
    ALIASES = ["DIMALIGNED", "DIMALIGN", "DAL"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface, mode="ALIGNED")


class DimRadiusCommand(DimensionCommand):
    """AutoCAD 'DIMRADIUS' / 'DIMRAD' command."""
    NAME = "DIMRADIUS"
    ALIASES = ["DIMRADIUS", "DIMRAD", "DRA"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface, mode="RADIUS")


class DimDiameterCommand(DimensionCommand):
    """AutoCAD 'DIMDIAMETER' / 'DDI' command."""
    NAME = "DIMDIAMETER"
    ALIASES = ["DIMDIAMETER", "DIMDIA", "DDI"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface, mode="DIAMETER")


class DimAngularCommand(DimensionCommand):
    """AutoCAD 'DIMANGULAR' / 'DIMANG' command."""
    NAME = "DIMANGULAR"
    ALIASES = ["DIMANGULAR", "DIMANG", "DAN"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface, mode="ANGULAR")


class LeaderCommand(CadCommand):
    """
    AutoCAD 'LEADER' / 'MLEADER' / 'QLEADER' command:
    Creates an authentic multileader annotation with arrowhead, shoulder landing line,
    and attached multi-line note, distinct from simple geometric lines.
    Supports intelligent GIS feature inspection to extract municipal attributes
    (TN, Fe, Pr, Diamètre, Matériau) matching real municipal plans.
    """

    NAME = "LEADER"
    DESCRIPTION = "Creates a multileader arrow with annotation note attached to a feature (MLEADER)"
    ALIASES = ["LEAD", "LEADER", "QLEADER", "LDR"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.p_arrow: Optional[QgsPointXY] = None
        self.p_elbow: Optional[QgsPointXY] = None
        self.note_text: str = "Note CAO"
        self.step: int = 0
        self.gis_target_feat: Optional[QgsFeature] = None
        self.gis_target_layer_name: Optional[str] = None
        self.gis_target_layer_id: Optional[str] = None
        self.gis_target_pk_name: Optional[str] = None
        self.gis_target_pk_val: Optional[str] = None
        self.gis_target_feat_id: Optional[int] = None
        self.municipal_attrs: Dict[str, Any] = {}

    def start(self):
        super().start()
        self.step = 0
        self.p_arrow = None
        self.p_elbow = None
        self.note_text = "Note CAO"
        self.gis_target_feat = None
        self.gis_target_layer_name = None
        self.gis_target_layer_id = None
        self.gis_target_pk_name = None
        self.gis_target_pk_val = None
        self.gis_target_feat_id = None
        self.municipal_attrs = {}
        self.init_rubber_band(GEOM_LINE)
        self.set_prompt("LEADER Spécifiez le point de la flèche (cible) :")
        self.print_to_console("LEADER (MLEADER): Cliquez sur la cible pour placer la pointe de flèche :")

    def handle_input(self, text: str) -> bool:
        cmd_text = text.strip()
        if self.step == 0:
            pt = self.parse_coordinate(cmd_text)
            if pt:
                return self.handle_canvas_click(pt)
            return False
        elif self.step == 1:
            pt = self.parse_coordinate(cmd_text, self.p_arrow)
            if pt:
                return self.handle_canvas_click(pt)
            return False
        elif self.step == 2:
            if cmd_text:
                self.note_text = cmd_text.replace(r"\P", "\n").replace(r"\p", "\n")
            return self._commit_leader()
        return False

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        if self.step == 0:
            self.p_arrow = point
            self.step = 1
            # Check if clicked point hits a GIS feature to pre-fill note
            self._detect_gis_feature(point)
            self.set_prompt("LEADER Spécifiez le point d'épaulement (coude) :")
            self.print_to_console(f"Pointe de flèche : ({point.x():.2f}, {point.y():.2f}). Indiquez le coude du repère :")
            return True
        elif self.step == 1:
            self.p_elbow = point
            self.step = 2
            default_preview = self.note_text.replace("\n", " | ")
            self.set_prompt(f"LEADER Entrez le texte de la note <{default_preview}> :")
            self.print_to_console(f"Coude positionné. Validez la note (Entrée pour <{default_preview}> ou tapez un texte) :")
            return True
        elif self.step == 2:
            return self._commit_leader()
        return False

    def _detect_gis_feature(self, point: QgsPointXY):
        """Intelligently inspect active or visible GIS layers under point to pre-fill note."""
        try:
            canvas = getattr(self.iface, "mapCanvas", lambda: None)()
            if not canvas:
                return
            layers = canvas.layers() if hasattr(canvas, "layers") else []

            # Prioritize active layer if valid, then other layers
            active = self.iface.activeLayer() if self.iface else None
            search_layers = []
            if active and active in layers:
                search_layers.append(active)
            for lyr in layers:
                if lyr not in search_layers:
                    search_layers.append(lyr)

            for lyr in search_layers:
                if isinstance(lyr, QgsVectorLayer) and lyr.isValid() and not lyr.name().startswith("CAD_"):
                    hit = self.pick_feature(lyr, point, pixels=14)
                    if hit is not None:
                        self.gis_target_feat = hit
                        self.gis_target_layer_name = lyr.name()
                        self.gis_target_layer_id = lyr.id()
                        self.gis_target_feat_id = hit.id()

                        # Detect primary key
                        pk_indexes = lyr.primaryKeyAttributes() if hasattr(lyr, "primaryKeyAttributes") else []
                        fnames = {field.name().lower(): field.name() for field in lyr.fields()}
                        if pk_indexes and pk_indexes[0] < lyr.fields().count():
                            self.gis_target_pk_name = lyr.fields().at(pk_indexes[0]).name()
                        else:
                            self.gis_target_pk_name = "id"
                            for cand in ["id", "fid", "id_sig", "code", "identifiant", "gid", "numero"]:
                                if cand in fnames:
                                    self.gis_target_pk_name = fnames[cand]
                                    break
                        self.gis_target_pk_val = str(hit[self.gis_target_pk_name]) if self.gis_target_pk_name in fnames else str(hit.id())

                        # Extract rich municipal network attributes
                        mun_data = extract_municipal_attributes(hit, lyr)
                        self.municipal_attrs = mun_data
                        if mun_data.get("formatted_text"):
                            self.note_text = mun_data["formatted_text"]
                        else:
                            self.note_text = f"[{lyr.name()}] ID: {hit.id()}"

                        self.print_to_console(f"Entité SIG détectée pour repère :\n{self.note_text}")
                        return
        except Exception:
            pass

    def handle_mouse_move(self, point: QgsPointXY):
        if self.step == 1 and self.p_arrow and self.rubber_band:
            geom, _ = self._build_leader_geom(self.p_arrow, point)
            self.rubber_band.setToGeometry(geom, None)

    def _build_leader_geom(self, p_arrow: QgsPointXY, p_elbow: QgsPointXY) -> Tuple[QgsGeometry, dict]:
        """Constructs multileader geometry: arrowhead at target, leader line, shoulder landing line."""
        us = self.unit_scale()
        dist = math.hypot(p_elbow.x() - p_arrow.x(), p_elbow.y() - p_arrow.y())
        if dist <= 1e-6 * us:
            dist = 10.0 * us

        arrow_size = max(1.5 * us, min(dist * 0.15, 8.0 * us))
        landing_length = max(6.0 * us, min(dist * 0.25, 20.0 * us))

        # Horizontal landing direction based on elbow position relative to target
        landing_dir = 1.0 if p_elbow.x() >= p_arrow.x() else -1.0
        landing_end = QgsPointXY(p_elbow.x() + landing_dir * landing_length, p_elbow.y())

        # Leader polyline: [target, elbow, landing_end]
        leader_pts = [p_arrow, p_elbow, landing_end]

        # Arrowhead calculation pointing towards target_point:
        dx = p_arrow.x() - p_elbow.x()
        dy = p_arrow.y() - p_elbow.y()
        angle = math.atan2(dy, dx)
        arrow_head = _create_arrowhead(p_arrow, angle, arrow_size)

        geom = QgsGeometry.fromMultiPolylineXY([leader_pts, arrow_head])

        attrs = {
            "Entity_Type": "MLEADER",
            "Cad_Type": "MLEADER",
            "Text": self.note_text,
            "Note": self.note_text,
            "Arrowhead": "ClosedFilled",
            "Layer": "ANNO_LEADERS",
            "Color": "#00e5ff",
            "Lineweight": 0.25,
            "Length_m": round((dist + landing_length) / us, 3),
            "Text_X": landing_end.x(),
            "Text_Y": landing_end.y(),
        }
        return geom, attrs

    def _commit_leader(self) -> bool:
        if not self.p_arrow or not self.p_elbow:
            self.cancel()
            return False

        geom, attrs = self._build_leader_geom(self.p_arrow, self.p_elbow)
        attrs["cad_id"] = str(uuid.uuid4())
        attrs["entity_semantic"] = "LEADER"

        # Stamp structured municipal attributes if available
        if self.municipal_attrs:
            for k in ("tn", "fe", "pr", "diametre", "materiau"):
                v = self.municipal_attrs.get(k)
                if v is not None:
                    attrs[k.capitalize()] = v

        # Bidirectional GIS Synchronization provenance
        if getattr(self, "gis_target_layer_id", None) and getattr(self, "gis_target_pk_name", None):
            attrs["source_layer_id"] = self.gis_target_layer_id
            attrs["source_layer_name"] = self.gis_target_layer_name
            attrs["source_pk_name"] = self.gis_target_pk_name
            attrs["source_pk_val"] = self.gis_target_pk_val
            attrs["GIS_Ref"] = f"{self.gis_target_layer_id}:{self.gis_target_pk_name}={self.gis_target_pk_val}"
            attrs["sync_mode"] = "BIDIRECTIONAL"
        elif self.gis_target_layer_name and self.gis_target_feat_id is not None:
            attrs["GIS_Ref"] = f"{self.gis_target_layer_name}:{self.gis_target_feat_id}"

        if hasattr(self.plugin, "transaction_manager"):
            self.add_geom(geom, "CAD Multileader", attributes=attrs)

        first_line = self.note_text.splitlines()[0] if self.note_text else "Note"
        self.print_to_console(f"Ligne de repère avec note (MLEADER) créée : '{first_line}'.")
        return self.commit()

    def commit(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True


class MLeaderCommand(LeaderCommand):
    """AutoCAD 'MLEADER' command explicit alias."""
    NAME = "MLEADER"
    ALIASES = ["MLEADER", "MLD"]


class GisLeaderCommand(LeaderCommand):
    """Interactive command to annotate GIS features with smart arrows and attribute notes."""
    NAME = "GISLEADER"
    ALIASES = ["GISLEADER", "ANNOFEATURE"]

    def build_note_for_feature(self, feature: QgsFeature, layer: Optional[QgsVectorLayer] = None) -> str:
        """Extract municipal engineering attributes and build multi-line note."""
        lyr = layer or self.get_target_layer()
        info = extract_municipal_attributes(feature, lyr)
        if info and info.get("formatted_text"):
            return info["formatted_text"]
        lines = []
        for field in feature.fields():
            val = feature[field.name()]
            if val is not None and str(val).strip():
                lines.append(f"{field.name()}: {val}")
        return "\\P".join(lines[:4]) if lines else "GIS Feature"


class TableCommand(CadCommand):
    """
    AutoCAD 'TABLE' command:
    - Generates visual AutoCAD BOM (Bill of Materials) schedule table directly on drawing canvas.
    - Inspects / opens active layer attribute table in QGIS.
    """

    NAME = "TABLE"
    DESCRIPTION = "AutoCAD BOM table generation and layer attribute table inspection"
    ALIASES = ["TABLE", "BOM", "NOMENCLATURE"]

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.ins_pt: Optional[QgsPointXY] = None

    def start(self):
        super().start()
        self.ins_pt = None
        self.set_prompt("TABLE Spécifiez le point d'insertion du tableau BOM ou [Inspecter/Options] :", ["Inspecter", "Options"])
        self.print_to_console("TABLE : Cliquez sur le canevas pour placer le tableau BOM (ou tapez 'I' pour inspecter la table des attributs) :")

    def handle_input(self, text: str) -> bool:
        t = text.strip().upper()
        if t in ("I", "INSPECT", "INSPECTER", "OUVRIR", "TABLE"):
            self._open_attribute_table()
            return self.commit()
        pt = self.parse_coordinate(text.strip())
        if pt:
            return self.handle_canvas_click(pt)
        # Default commit if empty
        return self.commit()

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        self.ins_pt = point
        return self._generate_bom_table()

    def _open_attribute_table(self):
        layer = self.get_target_layer()
        if not layer and self.iface:
            layer = self.iface.activeLayer()
        if layer:
            if hasattr(self.plugin, "studio_window") and self.plugin.studio_window:
                self.plugin.studio_window._action_show_attribute_table(layer)
            elif self.iface and hasattr(self.iface, "showAttributeTable"):
                self.iface.showAttributeTable(layer)
            self.print_to_console(f"Table des attributs ouverte pour le calque '{layer.name()}'.")
        else:
            self.print_to_console("TABLE : Aucun calque actif sélectionné pour inspection.")

    def _generate_bom_table(self) -> bool:
        if not self.ins_pt:
            return self.commit()

        us = self.unit_scale()
        top_left = self.ins_pt
        layer = self.get_target_layer() or (self.iface.activeLayer() if self.iface else None)

        # 1. Gather layer / project inventory data for BOM schedule
        rows_data: List[List[str]] = []
        headers = ["N°", "DÉSIGNATION", "TYPE / MATÉRIAU", "QUANTITÉ / LONG."]
        col_widths = [10.0 * us, 35.0 * us, 25.0 * us, 25.0 * us]
        total_width = sum(col_widths)
        row_height = 5.0 * us

        if layer and layer.isValid():
            features = list(layer.getSelectedFeatures()) or list(layer.getFeatures(QgsFeatureRequest().setLimit(15)))
            for i, f in enumerate(features, start=1):
                mun = extract_municipal_attributes(f, layer)
                desig = mun["designation"] or mun["id_val"] or f"Entité {f.id()}"
                mat = mun["materiau"] or mun["diametre"] or (layer.name()[:15])
                quant = mun["longueur"] or (f"{f.geometry().length():.2f} m" if f.hasGeometry() and f.geometry().type() == GEOM_LINE else "1 U")
                rows_data.append([str(i), desig[:22], mat[:16], quant[:15]])

        if not rows_data:
            # No data to tabulate: never invent quantities, leave an explicit empty row
            rows_data = [["1", "(aucune entité)", "-", "-"]]

        # 2. Build Table Geometries (Grid Lines)
        total_rows = len(rows_data) + 2  # Title row + Header row + Data rows
        table_height = total_rows * row_height
        lines_geom: List[List[QgsPointXY]] = []

        x0 = top_left.x()
        y0 = top_left.y()
        x_end = x0 + total_width
        y_end = y0 - table_height

        # Outer border
        lines_geom.append([
            QgsPointXY(x0, y0),
            QgsPointXY(x_end, y0),
            QgsPointXY(x_end, y_end),
            QgsPointXY(x0, y_end),
            QgsPointXY(x0, y0),
        ])

        # Horizontal dividers
        for r in range(1, total_rows):
            curr_y = y0 - r * row_height
            lines_geom.append([QgsPointXY(x0, curr_y), QgsPointXY(x_end, curr_y)])

        # Vertical column dividers (below title row)
        curr_x = x0
        for w in col_widths[:-1]:
            curr_x += w
            lines_geom.append([QgsPointXY(curr_x, y0 - row_height), QgsPointXY(curr_x, y_end)])

        grid_geom = QgsGeometry.fromMultiPolylineXY(lines_geom)

        # 3. Build Table Cell Texts
        cell_texts: List[Tuple[QgsPointXY, str, float]] = []
        # Title
        title_y = y0 - 0.5 * row_height
        title_pt = QgsPointXY(x0 + 0.5 * total_width, title_y)
        layer_title = f" [{layer.name()}]" if layer else ""
        cell_texts.append((title_pt, f"TABLEAU RÉCAPITULATIF (BOM / NOMENCLATURE){layer_title}", 2.2 * us))

        # Headers
        head_y = y0 - 1.5 * row_height
        curr_x = x0
        for h, w in zip(headers, col_widths):
            pt = QgsPointXY(curr_x + 0.5 * w, head_y)
            cell_texts.append((pt, h, 1.8 * us))
            curr_x += w

        # Data rows
        for r_idx, r_vals in enumerate(rows_data):
            curr_y = y0 - (r_idx + 2.5) * row_height
            curr_x = x0
            for val, w in zip(r_vals, col_widths):
                pt = QgsPointXY(curr_x + 0.5 * w, curr_y)
                cell_texts.append((pt, val, 1.6 * us))
                curr_x += w

        # 4. Commit into Drawing Layer
        mgr = getattr(self.plugin, "transaction_manager", None)
        if mgr is not None:
            line_layer = mgr.get_or_create_cad_layer("LineString", preferred=layer)
            point_layer = mgr.get_or_create_cad_layer("Point", preferred=layer)

            grid_attrs = {
                "Entity_Type": "TABLE_GRID",
                "Cad_Type": "TABLE",
                "Layer": "ANNO_TABLE",
                "Color": "#ffffff",
                "Lineweight": 0.35,
            }
            with self.edit_group([line_layer, point_layer], "CAD Table"):
                self.add_geom(grid_geom, "CAD Table Grid", attributes=grid_attrs, layer=line_layer)

                for pt, txt, sz in cell_texts:
                    pgeom = QgsGeometry.fromPointXY(pt)
                    pattrs = {
                        "Entity_Type": "TABLE_TEXT",
                        "Cad_Type": "TEXT",
                        "Text": txt,
                        "Note": txt,
                        "Layer": "ANNO_TABLE",
                        "Color": "#00e5ff",
                        "Height": round(sz, 2),
                        "Angle": 0.0,
                        "Text_X": pt.x(),
                        "Text_Y": pt.y(),
                    }
                    self.add_geom(pgeom, f"CAD Table Cell '{txt[:10]}'", attributes=pattrs, layer=point_layer)

        self.print_to_console(
            f"Tableau BOM généré avec succès à ({top_left.x():.2f}, {top_left.y():.2f}) "
            f"[{len(rows_data)} ligne(s) d'entités, largeur {total_width:.1f} m]."
        )
        return self.commit()

    def commit(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True
