# -*- coding: utf-8 -*-
"""
Transaction and Undo/Redo integration for QGIS CAD Suite.
Ensures every CAD operation directly registers onto the native QgsUndoStack,
preserving consistency across single and multi-layer edits.

Geometries handed to add_geometry / modify_geometry are expressed in the map canvas
CRS (or in ``source_crs`` when given) and are transformed into the target layer CRS.
"""

from contextlib import contextmanager
from typing import List, Optional
from qgis.core import (
    QgsVectorLayer,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsMessageLog,
    Qgis,
    QgsWkbTypes,
    QgsField,
    QgsCoordinateTransform,
    QgsCoordinateReferenceSystem,
    QgsVectorLayerUtils,
)


from ..compat import is_deleted


def _field_type(kind: str):
    """Return a QgsField type token valid on both QGIS 3 (QVariant) and QGIS 4 (QMetaType)."""
    names = {"double": ("Double", 6), "int": ("Int", 2), "string": ("String", 10)}
    attr, fallback = names.get(kind, ("String", 10))
    try:
        from qgis.PyQt.QtCore import QVariant
        if hasattr(QVariant, attr):
            return getattr(QVariant, attr)
        if hasattr(QVariant, "Type") and hasattr(QVariant.Type, attr):
            return getattr(QVariant.Type, attr)
    except Exception:
        pass
    try:
        from qgis.PyQt.QtCore import QMetaType
        meta_attr = "QString" if kind == "string" else attr
        t = getattr(QMetaType, "Type", None)
        if t is not None and hasattr(t, meta_attr):
            return getattr(t, meta_attr)
        if hasattr(QMetaType, meta_attr):
            return getattr(QMetaType, meta_attr)
    except Exception:
        pass
    return fallback


class CadTransactionManager:
    """
    Manages transactional geometry commits and modifications onto QGIS layers
    using native beginEditCommand / endEditCommand / destroyEditCommand blocks.
    """

    LOG_TAG = "QGIS CAD Suite :: EditManager"

    def __init__(self, iface):
        self.iface = iface
        self._open_groups = {}   # layer id -> nesting depth of edit_group()
        self.last_layer = None   # layer touched by the last successful add_geometry
        self.last_feature_ids: List[int] = []

    # ------------------------------------------------------------------
    # Helpers: CRS, geometry conformance, nested edit commands
    # ------------------------------------------------------------------
    def canvas_crs(self) -> QgsCoordinateReferenceSystem:
        """CRS of the map canvas (falls back to the project CRS)."""
        try:
            crs = self.iface.mapCanvas().mapSettings().destinationCrs()
            if crs.isValid():
                return crs
        except Exception:
            pass
        return QgsProject.instance().crs()

    def _to_layer_crs(self, geometry: QgsGeometry, layer: QgsVectorLayer, source_crs=None) -> QgsGeometry:
        """Return a copy of geometry (in source_crs / canvas CRS) expressed in the layer CRS."""
        geom = QgsGeometry(geometry)
        src = source_crs if source_crs is not None else self.canvas_crs()
        dst = layer.crs()
        if src is not None and src.isValid() and dst.isValid() and src != dst:
            try:
                xform = QgsCoordinateTransform(src, dst, QgsProject.instance())
                geom.transform(xform)
            except Exception as exc:
                QgsMessageLog.logMessage(f"CRS transform error: {exc}", self.LOG_TAG, Qgis.Warning)
        return geom

    @staticmethod
    def _conform_geometry(layer: QgsVectorLayer, geometry: QgsGeometry) -> List[QgsGeometry]:
        """
        Adapt a geometry to the layer WKB type (curves, multi/single, Z/M).
        Returns a list because a multipart geometry must be split for single-part layers.
        """
        wkb = layer.wkbType()
        geom = QgsGeometry(geometry)
        if QgsWkbTypes.isCurvedType(geom.wkbType()) and not QgsWkbTypes.isCurvedType(wkb):
            geom.convertToStraightSegment()   # in place
        out: List[QgsGeometry] = []
        try:
            keep_multi = layer.dataProvider().name() == "memory" and geom.isMultipart()
        except Exception:
            keep_multi = False
        if keep_multi:
            # scratch (memory) CAD layers store dims / leaders as ONE multipart feature, as always
            out.append(geom)
        elif QgsWkbTypes.isMultiType(wkb):
            if not geom.isMultipart():
                geom.convertToMultiType()
            out.append(geom)
        elif geom.isMultipart():
            for part in geom.asGeometryCollection():
                out.append(QgsGeometry(part))
        else:
            out.append(geom)
        for g in out:
            abs_g = g.get()
            if QgsWkbTypes.hasZ(wkb) and not QgsWkbTypes.hasZ(g.wkbType()):
                abs_g.addZValue(0.0)
            elif not QgsWkbTypes.hasZ(wkb) and QgsWkbTypes.hasZ(g.wkbType()):
                abs_g.dropZValue()
            if QgsWkbTypes.hasM(wkb) and not QgsWkbTypes.hasM(g.wkbType()):
                abs_g.addMValue(0.0)
            elif not QgsWkbTypes.hasM(wkb) and QgsWkbTypes.hasM(g.wkbType()):
                abs_g.dropMValue()
        return out

    def _begin(self, layer: QgsVectorLayer, title: str) -> bool:
        """Open an edit command unless an enclosing edit_group() already did. True if we opened it."""
        if self._open_groups.get(layer.id(), 0) > 0:
            return False
        layer.beginEditCommand(title)
        return True

    @contextmanager
    def edit_group(self, layers, title: str):
        """
        Group several add/modify/delete calls into ONE undo step. Nested add/modify/delete
        calls on these layers skip their own begin/end. The whole group is rolled back if
        an exception escapes.
        """
        uniq = []
        for l in layers:
            if l is not None and all(l.id() != u.id() for u in uniq):
                uniq.append(l)
        opened = []
        active_uniq = []
        for l in uniq:
            if not self._ensure_editable(l):
                continue
            active_uniq.append(l)
            if self._open_groups.get(l.id(), 0) == 0:
                l.beginEditCommand(title)
                opened.append(l)
            self._open_groups[l.id()] = self._open_groups.get(l.id(), 0) + 1
        ok = False
        try:
            yield
            ok = True
        finally:
            for l in active_uniq:
                depth = max(0, self._open_groups.get(l.id(), 1) - 1)
                if depth:
                    self._open_groups[l.id()] = depth
                else:
                    self._open_groups.pop(l.id(), None)
            for l in opened:
                if ok:
                    l.endEditCommand()
                    l.triggerRepaint()
                    self.last_layer = l
                else:
                    l.destroyEditCommand()

    def undo_last(self, layer: Optional[QgsVectorLayer] = None) -> bool:
        """Undo the most recent edit command on layer (default: last edited layer)."""
        layer = layer or self.last_layer
        if layer is None or is_deleted(layer):
            return False
        try:
            stack = layer.undoStack()
            if stack is not None and stack.canUndo():
                stack.undo()
                layer.triggerRepaint()
                return True
        except Exception:
            pass
        return False

    def redo_last(self, layer: Optional[QgsVectorLayer] = None) -> bool:
        """Redo the most recently undone edit command on layer (default: last edited layer)."""
        layer = layer or self.last_layer
        if layer is None or is_deleted(layer):
            return False
        try:
            stack = layer.undoStack()
            if stack is not None and stack.canRedo():
                stack.redo()
                layer.triggerRepaint()
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def _ensure_editable(layer) -> bool:
        if layer is None or not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return False
        if layer.isEditable():
            return True
        return bool(layer.startEditing())

    @staticmethod
    def _measure_layer_geom(layer: QgsVectorLayer, geom: QgsGeometry, area: bool) -> float:
        """Length (m) / area (m2) of a layer-CRS geometry; ellipsoidal when the layer CRS is geographic."""
        try:
            if layer.crs().isValid() and layer.crs().isGeographic():
                from ..core.geometry_utils import make_distance_area
                da = make_distance_area(layer.crs())
                return da.measureArea(geom) if area else da.measureLength(geom)
        except Exception:
            pass
        return geom.area() if area else geom.length()

    # ------------------------------------------------------------------
    # Layer selection / creation
    # ------------------------------------------------------------------
    def get_or_create_cad_layer(
        self, geom_type: str = "LineString", preferred: Optional[QgsVectorLayer] = None
    ) -> Optional[QgsVectorLayer]:
        """
        Return an editable vector layer with a compatible geometry type if available
        (preferred layer, then the active layer, then an existing CAD layer), or
        auto-create a dedicated CAD layer with full schema in the map canvas CRS.
        """
        expected_type = Qgis.GeometryType.Line
        g_lower = geom_type.lower()
        if "poly" in g_lower and "line" not in g_lower:
            expected_type = Qgis.GeometryType.Polygon
        elif "point" in g_lower:
            expected_type = Qgis.GeometryType.Point

        # 1. Check preferred layer (command target), then the currently active layer
        candidates = [preferred]
        if self.iface:
            try:
                candidates.append(self.iface.activeLayer())
            except Exception:
                pass

        for candidate in candidates:
            if isinstance(candidate, QgsVectorLayer) and candidate.isValid():
                if candidate.geometryType() == expected_type and self._ensure_editable(candidate):
                    return candidate

        # 2. Check if a suitable existing CAD layer matches geometry type in the project
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsVectorLayer) and lyr.isValid() and lyr.geometryType() == expected_type:
                lname = lyr.name().lower()
                # name prefixes only: a plain substring test hijacks layers such as "Cadastre"
                is_cad_named = lname.startswith(("cad_", "cad-", "cad ", "dessin", "draft", "repere")) or lname == "cad"
                if is_cad_named or lyr.fields().indexFromName("cad_id") >= 0:
                    if not self._ensure_editable(lyr):
                        continue
                    if self.iface:
                        try:
                            self.iface.setActiveLayer(lyr)
                        except Exception:
                            pass
                    return lyr

        # 3. Create dedicated CAD Memory Layer with full CAD/GIS attribute schema
        crs_obj = self.canvas_crs()
        crs_auth = crs_obj.authid() or QgsProject.instance().crs().authid() or "EPSG:2154"
        layer_display_name = f"CAD_{geom_type}"
        uri = (
            f"{geom_type}?crs={crs_auth}"
            f"&field=cad_id:string&field=Layer:string&field=Color:string"
            f"&field=Linetype:string&field=Lineweight:double&field=Elevation:double"
            f"&field=Cad_Type:string&field=Entity_Type:string&field=Text:string"
            f"&field=Note:string&field=Arrowhead:string&field=GIS_Ref:string"
            f"&field=Length_m:double&field=Area_m2:double"
            f"&field=Text_X:double&field=Text_Y:double"
        )
        cad_layer = QgsVectorLayer(uri, layer_display_name, "memory")

        if cad_layer.isValid():
            try:
                from ..interop.cad_import_export import CadInteropManager
                CadInteropManager.apply_cad_symbology(cad_layer, geom_type)
            except Exception as exc:
                QgsMessageLog.logMessage(f"CAD symbology not applied: {exc}", self.LOG_TAG, Qgis.Warning)

            QgsProject.instance().addMapLayer(cad_layer)
            cad_layer.startEditing()
            if self.iface:
                try:
                    self.iface.setActiveLayer(cad_layer)
                except Exception:
                    pass
            QgsMessageLog.logMessage(
                f"Created active CAD Drafting Layer ({geom_type}) in {crs_auth}",
                self.LOG_TAG,
                Qgis.Info,
            )
            return cad_layer

        return None

    # ------------------------------------------------------------------
    # Feature operations
    # ------------------------------------------------------------------
    def add_geometry(
        self,
        geometry: QgsGeometry,
        command_title: str = "CAD Feature Addition",
        attributes: Optional[dict] = None,
        source_crs: Optional[QgsCoordinateReferenceSystem] = None,
        target_layer: Optional[QgsVectorLayer] = None,
        template_feature: Optional[QgsFeature] = None,
    ) -> bool:
        """
        Add a new geometry to a vector layer within an undoable transaction command.

        :param geometry: geometry in ``source_crs`` (default: map canvas CRS)
        :param attributes: custom CAD/GIS attributes (Entity_Type, Text, Arrowhead...)
        :param target_layer: preferred layer (used when its geometry type fits)
        :param template_feature: feature whose attribute values are copied (COPY, MIRROR, ...)
        """
        if geometry is None or geometry.isNull() or geometry.isEmpty():
            return False

        # Determine geometry type needed
        geom_kind = geometry.type()
        type_str = "LineString"
        if geom_kind == Qgis.GeometryType.Point:
            type_str = "Point"
        elif geom_kind == Qgis.GeometryType.Polygon:
            type_str = "Polygon"

        layer = self.get_or_create_cad_layer(type_str, preferred=target_layer)
        if not layer or not layer.isEditable():
            QgsMessageLog.logMessage("No editable layer available for CAD commit.", self.LOG_TAG, Qgis.Warning)
            return False

        attrs = dict(attributes or {})

        # Missing CAD attribute fields are only auto-created on memory (scratch) layers or on
        # layers that already carry the CAD schema (cad_id / Entity_Type): never alter the
        # schema of a user's survey / database layer behind their back.
        layer_fnames = [f.name() for f in layer.fields()]
        is_cad_schema = "Entity_Type" in layer_fnames or "cad_id" in layer_fnames
        prov = layer.dataProvider()
        can_add = False
        try:
            cap = getattr(getattr(Qgis, "VectorProviderCapability", None), "AddAttributes", None)
            if cap is None:
                cap = prov.AddAttributes
            can_add = prov is not None and bool(prov.capabilities() & cap)
        except Exception:
            can_add = prov is not None and prov.name() == "memory"
        if prov is not None and can_add and (prov.name() == "memory" or is_cad_schema):
            for k, val in attrs.items():
                if k in layer_fnames or val is None:
                    continue
                if isinstance(val, bool):
                    kind = "int"
                elif isinstance(val, float):
                    kind = "double"
                elif isinstance(val, int):
                    kind = "int"
                else:
                    kind = "string"
                layer.addAttribute(QgsField(k, _field_type(kind)))
            layer.updateFields()
        fields = layer.fields()
        layer_fnames = [f.name() for f in fields]

        # Bring the geometry into layer CRS / WKB type
        layer_geom = self._to_layer_crs(geometry, layer, source_crs)
        parts = self._conform_geometry(layer, layer_geom)
        if not parts or any(p.isNull() for p in parts):
            return False

        # Label anchor coordinates travel with the geometry: express them in the layer CRS
        if "Text_X" in attrs and "Text_Y" in attrs:
            try:
                anchor = self._to_layer_crs(
                    QgsGeometry.fromPointXY(QgsPointXY(float(attrs["Text_X"]), float(attrs["Text_Y"]))),
                    layer, source_crs,
                ).asPoint()
                nd = 9 if layer.crs().isValid() and layer.crs().isGeographic() else 3
                attrs["Text_X"], attrs["Text_Y"] = round(anchor.x(), nd), round(anchor.y(), nd)
            except Exception:
                pass

        std = {}
        std["Layer"] = attrs.get("Layer", "0")
        std["Color"] = attrs.get("Color", "#00e5ff")
        std["Linetype"] = attrs.get("Linetype", "Continuous")
        std["Lineweight"] = attrs.get("Lineweight", 0.25)
        std["Cad_Type"] = attrs.get("Cad_Type", command_title)
        kind_default = (
            "LINE" if geom_kind == Qgis.GeometryType.Line
            else ("POLYGON" if geom_kind == Qgis.GeometryType.Polygon else "POINT")
        )
        std["Entity_Type"] = attrs.get("Entity_Type", kind_default)

        pk_idx = set()
        try:
            pk_idx = set(layer.primaryKeyAttributes())
        except Exception:
            pass

        started = self._begin(layer, command_title)
        new_ids: List[int] = []
        ok = True
        try:
            for part in parts:
                values = {}
                # 1) copy attributes from the template feature (non-PK fields, same name)
                if template_feature is not None:
                    tmpl_fields = template_feature.fields()
                    for i, fld in enumerate(fields):
                        if i in pk_idx:
                            continue
                        ti = tmpl_fields.indexFromName(fld.name())
                        if ti >= 0:
                            values[i] = template_feature.attribute(ti)
                else:
                    for k, v in std.items():
                        i = fields.indexFromName(k)
                        if i >= 0 and i not in pk_idx:
                            values[i] = v
                # 2) explicit attributes always win
                for k, v in attrs.items():
                    i = fields.indexFromName(k)
                    if i >= 0 and i not in pk_idx:
                        values[i] = v
                # 3) computed measures
                if part.type() == Qgis.GeometryType.Line:
                    i = fields.indexFromName("Length_m")
                    if i >= 0 and "Length_m" not in attrs:
                        values[i] = round(self._measure_layer_geom(layer, part, False), 3)
                if part.type() == Qgis.GeometryType.Polygon:
                    i = fields.indexFromName("Area_m2")
                    if i >= 0 and "Area_m2" not in attrs:
                        values[i] = round(self._measure_layer_geom(layer, part, True), 3)

                feat = QgsVectorLayerUtils.createFeature(layer, part, values)
                if not layer.addFeature(feat):
                    ok = False
                    break
                new_ids.append(feat.id())
        except Exception as exc:
            QgsMessageLog.logMessage(f"add_geometry failed: {exc}", self.LOG_TAG, Qgis.Critical)
            ok = False

        if ok:
            if started:
                layer.endEditCommand()
            layer.triggerRepaint()
            self.last_layer = layer
            self.last_feature_ids = new_ids
            return True
        if started:
            layer.destroyEditCommand()
        return False

    def modify_geometry(
        self,
        layer: QgsVectorLayer,
        feature_id: int,
        new_geometry: QgsGeometry,
        command_title: str = "CAD Geometry Modification",
        source_crs: Optional[QgsCoordinateReferenceSystem] = None,
    ) -> bool:
        """
        Modify existing feature geometry within an undoable transaction block.
        ``new_geometry`` is in ``source_crs`` (default: map canvas CRS).
        """
        if layer is None or new_geometry is None or new_geometry.isNull() or new_geometry.isEmpty():
            return False
        if not self._ensure_editable(layer):
            return False

        parts = self._conform_geometry(layer, self._to_layer_crs(new_geometry, layer, source_crs))
        if not parts:
            return False
        final_geom = parts[0]
        if len(parts) > 1:  # multipart result into single-part layer: keep as much as possible
            final_geom = QgsGeometry.collectGeometry(parts)
            if not QgsWkbTypes.isMultiType(layer.wkbType()):
                final_geom = parts[0]

        started = self._begin(layer, command_title)
        try:
            success = layer.changeGeometry(feature_id, final_geom)
        except Exception as exc:
            QgsMessageLog.logMessage(f"modify_geometry failed: {exc}", self.LOG_TAG, Qgis.Critical)
            success = False
        if success:
            if started:
                layer.endEditCommand()
            layer.triggerRepaint()
            self.last_layer = layer
            return True
        if started:
            layer.destroyEditCommand()
        return False

    def delete_feature(
        self,
        layer: QgsVectorLayer,
        feature_id: int,
        command_title: str = "CAD Feature Deletion",
    ) -> bool:
        """
        Delete feature from layer within an undoable transaction block.
        """
        return self.delete_features(layer, [feature_id], command_title)

    def delete_features(
        self,
        layer: QgsVectorLayer,
        feature_ids,
        command_title: str = "CAD Feature Deletion",
    ) -> bool:
        """Delete several features in ONE undoable command."""
        ids = list(feature_ids)
        if layer is None or not ids:
            return False
        if not self._ensure_editable(layer):
            return False
        started = self._begin(layer, command_title)
        try:
            success = layer.deleteFeatures(ids)
        except Exception as exc:
            QgsMessageLog.logMessage(f"delete_features failed: {exc}", self.LOG_TAG, Qgis.Critical)
            success = False
        if success:
            if started:
                layer.endEditCommand()
            layer.triggerRepaint()
            self.last_layer = layer
            return True
        if started:
            layer.destroyEditCommand()
        return False
