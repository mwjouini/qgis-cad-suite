# -*- coding: utf-8 -*-
"""
CAD <-> GIS bridge commands for QGIS CAD Suite:

* EXPORTSIG   (GISEXPORT)  : round-trip export of GIS layers to DXF / DWG
                             (true curves, styles, XDATA + uid, georeferencing, labels).
* SYNCCAO     (CADSYNC)    : apply the edits made in AutoCAD to the active layer
                             (dry-run summary first, then Appliquer / Annuler; one undo step).
* NETTOYERCAO (CADCLEAN)   : clean CAD linework (snap, close, dedupe, merge) and
                             optionally polygonize it.
* ASSOCTEXTE  (TEXTASSOC)  : CAD texts placed near objects become an attribute.

Paths are typed in the command line (FILEDIA=0 style); the "Parcourir" keyword opens a
file dialog when a QGIS main window exists.
"""

import os
from typing import List, Optional

from qgis.core import Qgis, QgsProject, QgsVectorLayer

from .base_command import CadCommand, GEOM_LINE, GEOM_POINT


def _strip_path(text: str) -> str:
    t = (text or "").strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        t = t[1:-1].strip()
    return os.path.expandvars(os.path.expanduser(t))


def _parse_float(text: str) -> Optional[float]:
    try:
        return float((text or "").strip().replace(",", "."))
    except ValueError:
        return None


class _InteropCommand(CadCommand):
    """Shared helpers: target layer, end of command, optional file dialog."""

    def _active_layer(self) -> Optional[QgsVectorLayer]:
        layer = None
        try:
            layer = self.get_target_layer()
        except Exception:
            layer = None
        if layer is None and self.iface is not None:
            try:
                cand = self.iface.activeLayer()
                if isinstance(cand, QgsVectorLayer):
                    layer = cand
            except Exception:
                layer = None
        if isinstance(layer, QgsVectorLayer) and layer.isValid():
            return layer
        return None

    def _main_window(self):
        try:
            from ..compat import QWidget
            win = self.iface.mainWindow() if self.iface is not None else None
            return win if isinstance(win, QWidget) else None
        except Exception:
            return None

    def _browse(self, title: str, filters: str, save: bool) -> str:
        win = self._main_window()
        if win is None:
            self.print_to_console("Aucune fenêtre QGIS : tapez le chemin du fichier dans la ligne de commande.")
            return ""
        from ..compat import QFileDialog
        if save:
            path, _ = QFileDialog.getSaveFileName(win, title, "", filters)
        else:
            path, _ = QFileDialog.getOpenFileName(win, title, "", filters)
        return path or ""

    def _finish(self) -> bool:
        self.is_active = False
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True

    def commit(self) -> bool:
        return self._finish()

    def _refresh(self):
        try:
            if self.canvas is not None:
                self.canvas.refresh()
        except Exception:
            pass


class ExportSigCommand(_InteropCommand):
    """EXPORTSIG: GIS layers -> DXF / DWG with full round-trip information."""

    NAME = "EXPORTSIG"
    DESCRIPTION = "Exports GIS layers to DXF/DWG (curves, styles, attributes, georeferencing)"
    ALIASES = ["EXPORTSIG", "GISEXPORT", "EXPORTGIS", "EXSIG"]

    def start(self):
        super().start()
        self.layers: List[QgsVectorLayer] = []
        self.use_offset = True
        self.set_prompt("EXPORTSIG Calques à exporter [Actif/Visibles/Tous] <Actif> :")
        self.print_to_console(
            "EXPORTSIG : export SIG -> DXF/DWG aller-retour (courbes, styles, attributs, SCR). "
            "Choisissez les calques [Actif/Visibles/Tous] <Actif> :"
        )

    def _visible_layers(self) -> List[QgsVectorLayer]:
        out = []
        try:
            root = QgsProject.instance().layerTreeRoot()
            for node in root.findLayers():
                lyr = node.layer()
                if node.isVisible() and isinstance(lyr, QgsVectorLayer) and lyr.isValid() and lyr.isSpatial():
                    out.append(lyr)
        except Exception:
            pass
        return out

    def _ask_path(self):
        self.step = 1
        names = ", ".join(lyr.name() for lyr in self.layers[:5]) + (" ..." if len(self.layers) > 5 else "")
        self.print_to_console(f"EXPORTSIG : {len(self.layers)} calque(s) : {names}")
        self.set_prompt("EXPORTSIG Fichier de sortie (.dxf ou .dwg) ou [Parcourir/Origine] :")

    def handle_input(self, text: str) -> bool:
        t = (text or "").strip()
        u = t.upper()
        if self.step == 0:
            if u in ("", "A", "ACTIF", "ACTIVE", "C", "COURANT"):
                lyr = self._active_layer()
                self.layers = [lyr] if lyr is not None and lyr.isSpatial() else []
            elif u in ("V", "VISIBLES", "VISIBLE"):
                self.layers = self._visible_layers()
            elif u in ("T", "TOUS", "ALL"):
                self.layers = [lyr for lyr in QgsProject.instance().mapLayers().values()
                               if isinstance(lyr, QgsVectorLayer) and lyr.isValid() and lyr.isSpatial()]
            else:
                self.print_to_console("EXPORTSIG : option inconnue. Tapez Actif, Visibles ou Tous.")
                return False
            if not self.layers:
                self.print_to_console("EXPORTSIG : aucun calque vectoriel à exporter.")
                return self._finish()
            self._ask_path()
            return True

        if not t:
            self.print_to_console("EXPORTSIG annulé : aucun fichier indiqué.")
            return self._finish()
        if u in ("P", "PARCOURIR", "BROWSE"):
            path = self._browse("Exporter vers DXF / DWG", "AutoCAD DXF (*.dxf);;AutoCAD DWG (*.dwg)", True)
            if not path:
                return True
            return self._export(path)
        if u in ("O", "ORIGINE", "OFFSET"):
            self.use_offset = not self.use_offset
            self.print_to_console(
                "EXPORTSIG : origine locale automatique "
                + ("activée (coordonnées > 100 000 ramenées près de 0, géoréférencement conservé)."
                   if self.use_offset else "désactivée (coordonnées réelles).")
            )
            return True
        return self._export(_strip_path(t))

    def _export(self, path: str) -> bool:
        from ..interop.cad_import_export import CadInteropManager
        ext = os.path.splitext(path)[1].lower()
        fmt = "dwg" if ext == ".dwg" else "dxf"
        if ext not in (".dxf", ".dwg"):
            path += ".dxf"
        crs = QgsProject.instance().crs()
        ok = CadInteropManager.export_gis_to_cad(self.layers, path, crs if crs.isValid() else None, fmt,
                                                 {"offset": self.use_offset})
        if ok:
            st = CadInteropManager.last_export_stats or {}
            n = sum(s.get("features", 0) for s in st.get("gis_layers", []))
            off = st.get("offset", (0.0, 0.0))
            self.print_to_console(
                f"EXPORTSIG terminé : {os.path.basename(path)} ({fmt.upper()}) — {n} objet(s) SIG, "
                f"origine locale ({off[0]:.0f}, {off[1]:.0f})."
            )
            self.log(f"Export CAO aller-retour : {path}")
        else:
            self.print_to_console(f"EXPORTSIG échec : {CadInteropManager.last_error or 'erreur inconnue'}")
        return self._finish()


class SyncCaoCommand(_InteropCommand):
    """SYNCCAO: apply AutoCAD edits (DXF/DWG exported by EXPORTSIG) to the active layer."""

    NAME = "SYNCCAO"
    DESCRIPTION = "Synchronizes edits made in a DXF/DWG back into the active GIS layer"
    ALIASES = ["SYNCCAO", "CADSYNC", "SYNCCAD", "SYNCAO"]

    def start(self):
        super().start()
        self.layer = self._active_layer()
        self.dxf_path = ""
        self.delete_missing = False
        self.summary = None
        if self.layer is None:
            self.print_to_console("SYNCCAO : aucun calque SIG actif. Sélectionnez le calque à mettre à jour.")
            self._finish()
            return
        self.set_prompt("SYNCCAO Dessin modifié (.dxf ou .dwg) ou [Parcourir] :")
        self.print_to_console(
            f"SYNCCAO : calque cible « {self.layer.name()} ». Indiquez le dessin DXF/DWG modifié :"
        )

    def _tolerance(self) -> float:
        """Geometry comparison tolerance (safety margin over the 9-decimal DXF precision)."""
        crs = self.layer.crs()
        return 1e-9 if crs.isValid() and crs.isGeographic() else 1e-4

    def _dry_run(self) -> bool:
        from ..interop import cad_gis_bridge
        s = cad_gis_bridge.sync_from_cad(self.layer, self.dxf_path, apply=False,
                                         delete_missing=self.delete_missing,
                                         tolerance=self._tolerance())
        self.summary = s
        if s.errors:
            self.print_to_console("SYNCCAO : " + " ; ".join(str(e) for e in s.errors))
            return self._finish()
        geo = s.get("geometry_updated", 0)
        att = s.get("attributes_updated", 0)
        dele = s.get("deleted", 0)
        self.print_to_console(
            f"SYNCCAO aperçu : {s.updated} objet(s) modifié(s) ({geo} géométrie(s), {att} attribut(s)), "
            f"{s.created} création(s), {len(s.conflicts)} objet(s) absent(s) du dessin"
            + (f" ({dele} suppression(s))" if self.delete_missing else " (conservés)")
            + f", {s.skipped} ignoré(s)."
        )
        if not (s.updated or s.created or (self.delete_missing and dele)):
            self.print_to_console("SYNCCAO : aucune modification à appliquer.")
            return self._finish()
        self.step = 2
        self.set_prompt("SYNCCAO Appliquer les modifications ? [Appliquer/Annuler/Supprimer] <Annuler> :")
        return True

    def handle_input(self, text: str) -> bool:
        t = (text or "").strip()
        u = t.upper()
        if self.layer is None:
            return self._finish()
        if self.step == 0:
            if not t:
                self.print_to_console("SYNCCAO annulé : aucun dessin indiqué.")
                return self._finish()
            if u in ("P", "PARCOURIR", "BROWSE"):
                path = self._browse("Dessin CAO modifié", "Dessins CAO (*.dxf *.dwg)", False)
                if not path:
                    return True
            else:
                path = _strip_path(t)
            if not os.path.isfile(path):
                self.print_to_console(f"SYNCCAO : fichier introuvable : {path}")
                return False
            if path.lower().endswith(".dwg"):
                from ..interop.cad_import_export import CadInteropManager
                self.print_to_console("SYNCCAO : conversion du DWG (ODA File Converter)...")
                conv = CadInteropManager.convert_dwg_to_dxf(path)
                if not conv:
                    self.print_to_console(f"SYNCCAO : {CadInteropManager.last_error or 'conversion DWG impossible.'}")
                    return self._finish()
                path = conv
            self.dxf_path = path
            return self._dry_run()

        if self.step == 2:
            if u in ("S", "SUPPRIMER", "DELETE"):
                self.delete_missing = not self.delete_missing
                self.print_to_console(
                    "SYNCCAO : les objets absents du dessin seront "
                    + ("SUPPRIMÉS." if self.delete_missing else "conservés.")
                )
                return self._dry_run()
            if u in ("AP", "APPLIQUER", "APPLY", "O", "OUI", "Y", "YES"):
                from ..interop import cad_gis_bridge
                s = cad_gis_bridge.sync_from_cad(self.layer, self.dxf_path, apply=True,
                                                 delete_missing=self.delete_missing,
                                         tolerance=self._tolerance())
                if s.errors:
                    self.print_to_console("SYNCCAO : " + " ; ".join(str(e) for e in s.errors))
                else:
                    self.print_to_console(
                        f"SYNCCAO appliqué : {s.updated} modifié(s), {s.created} créé(s), "
                        f"{s.get('deleted', 0)} supprimé(s). Une seule annulation (Ctrl+Z) défait la "
                        f"synchronisation ; enregistrez le calque pour la valider."
                    )
                    self.log(f"Synchronisation CAO -> SIG appliquée sur {self.layer.name()}", Qgis.Info)
                    self._refresh()
                return self._finish()
            if u in ("", "AN", "ANNULER", "CANCEL", "N", "NON", "NO"):
                self.print_to_console("SYNCCAO annulé : le calque n'a pas été modifié.")
                return self._finish()
            self.print_to_console("SYNCCAO : tapez Appliquer, Annuler ou Supprimer.")
            return False
        return self._finish()


class NettoyerCaoCommand(_InteropCommand):
    """NETTOYERCAO: clean CAD linework, optionally build polygons from it."""

    NAME = "NETTOYERCAO"
    DESCRIPTION = "Cleans CAD linework (snap, close, dedupe) and builds polygons"
    ALIASES = ["NETTOYERCAO", "CADCLEAN", "CLEANCAD", "NETCAO"]

    def start(self):
        super().start()
        self.tolerance = 0.01 * self.unit_scale()
        self.layer = self._active_layer()
        if self.layer is None or self.layer.geometryType() != GEOM_LINE:
            self.print_to_console("NETTOYERCAO : sélectionnez un calque de lignes (calque actif).")
            self.layer = None
            self._finish()
            return
        self.set_prompt(f"NETTOYERCAO Tolérance d'accrochage <{self.tolerance:g}> ou [Polygoniser] :")
        self.print_to_console(
            f"NETTOYERCAO : « {self.layer.name()} » — accrochage des extrémités, fermeture, doublons, "
            f"fusion. Entrée = nettoyer, Polygoniser = nettoyer puis créer les polygones."
        )

    def handle_input(self, text: str) -> bool:
        if self.layer is None:
            return self._finish()
        t = (text or "").strip()
        u = t.upper()
        if u in ("P", "POLYGONISER", "POLYGONIZE"):
            return self._run(polygons=True)
        if not t:
            return self._run(polygons=False)
        v = _parse_float(t)
        if v is None or v < 0:
            self.print_to_console("NETTOYERCAO : tolérance invalide (nombre positif attendu).")
            return False
        self.tolerance = v
        self.set_prompt(f"NETTOYERCAO Tolérance <{self.tolerance:g}> : Entrée = nettoyer ou [Polygoniser] :")
        return True

    def _run(self, polygons: bool) -> bool:
        from ..interop import cad_geometry
        cleaned, stats = cad_geometry.clean_lines(self.layer, self.tolerance, in_place=False)
        if cleaned is None:
            self.print_to_console(f"NETTOYERCAO échec : {cad_geometry.last_error or 'erreur inconnue'}")
            return self._finish()
        QgsProject.instance().addMapLayer(cleaned)
        parts = ", ".join(f"{k}={v}" for k, v in (stats or {}).items())
        self.print_to_console(f"NETTOYERCAO : calque « {cleaned.name()} » créé ({parts}).")
        if polygons:
            poly = cad_geometry.polygonize(cleaned, self.tolerance)
            if poly is not None and poly.isValid():
                QgsProject.instance().addMapLayer(poly)
                self.print_to_console(f"NETTOYERCAO : {poly.featureCount()} polygone(s) dans « {poly.name()} ».")
            else:
                self.print_to_console(f"NETTOYERCAO : polygonisation impossible ({cad_geometry.last_error}).")
        self._refresh()
        return self._finish()


class AssocTexteCommand(_InteropCommand):
    """ASSOCTEXTE: CAD texts near an object (or leader-linked) fill one of its fields."""

    NAME = "ASSOCTEXTE"
    DESCRIPTION = "Turns CAD texts placed near objects into an attribute of those objects"
    ALIASES = ["ASSOCTEXTE", "TEXTASSOC", "ASSOCTEXT", "ATX"]

    _TEXT_FIELDS = ("text", "texte", "txt", "label", "etiquette", "étiquette")

    def _text_layers(self) -> List[QgsVectorLayer]:
        out = []
        for lyr in QgsProject.instance().mapLayers().values():
            if not isinstance(lyr, QgsVectorLayer) or not lyr.isValid() or lyr is self.layer:
                continue
            if lyr.geometryType() != GEOM_POINT:
                continue
            if any(n.lower() in self._TEXT_FIELDS for n in lyr.fields().names()):
                out.append(lyr)
        return out

    def start(self):
        super().start()
        self.layer = self._active_layer()
        self.target_field = "etiquette"
        self.max_distance = 2.0 * self.unit_scale()
        if self.layer is None:
            self.print_to_console("ASSOCTEXTE : sélectionnez le calque des objets à renseigner (calque actif).")
            self._finish()
            return
        cands = self._text_layers()
        self.text_layer = cands[0] if cands else None
        default = self.text_layer.name() if self.text_layer else ""
        self.set_prompt(f"ASSOCTEXTE Calque de textes <{default}> :")
        self.print_to_console(
            f"ASSOCTEXTE : objets de « {self.layer.name()} ». Calques de textes disponibles : "
            + (", ".join(c.name() for c in cands) or "aucun")
        )

    def handle_input(self, text: str) -> bool:
        if self.layer is None:
            return self._finish()
        t = (text or "").strip()
        if self.step == 0:
            if t:
                found = [lyr for lyr in self._text_layers() if lyr.name().lower() == t.lower()] or \
                        [lyr for lyr in QgsProject.instance().mapLayersByName(t) if isinstance(lyr, QgsVectorLayer)]
                if not found:
                    self.print_to_console(f"ASSOCTEXTE : calque « {t} » introuvable.")
                    return False
                self.text_layer = found[0]
            if self.text_layer is None:
                self.print_to_console("ASSOCTEXTE : aucun calque de textes.")
                return self._finish()
            self.step = 1
            self.set_prompt(f"ASSOCTEXTE Champ cible <{self.target_field}> :")
            return True
        if self.step == 1:
            if t:
                self.target_field = t
            self.step = 2
            self.set_prompt(f"ASSOCTEXTE Distance maximale <{self.max_distance:g}> :")
            return True
        if self.step == 2:
            if t:
                v = _parse_float(t)
                if v is None or v <= 0:
                    self.print_to_console("ASSOCTEXTE : distance invalide.")
                    return False
                self.max_distance = v
            return self._run()
        return self._finish()

    def _run(self) -> bool:
        from ..interop import cad_gis_bridge
        n = cad_gis_bridge.associate_texts_to_features(self.layer, self.text_layer, self.target_field,
                                                       self.max_distance, True)
        rep = getattr(cad_gis_bridge, "last_report", {}) or {}
        if n is None or n < 0:
            self.print_to_console(f"ASSOCTEXTE échec : {cad_gis_bridge.last_error or 'erreur inconnue'}")
        else:
            self.print_to_console(
                f"ASSOCTEXTE : {n} objet(s) renseigné(s) dans « {self.target_field} », "
                f"{len(rep.get('unmatched', []))} texte(s) sans objet à moins de {self.max_distance:g}. "
                f"Enregistrez le calque pour valider (Ctrl+Z pour annuler)."
            )
            self._refresh()
        return self._finish()


INTEROP_COMMANDS = [ExportSigCommand, SyncCaoCommand, NettoyerCaoCommand, AssocTexteCommand]


def register_interop_commands(registry) -> None:
    """Register the CAD <-> GIS bridge commands on a CommandRegistry."""
    for cls in INTEROP_COMMANDS:
        registry.register_command(cls)
