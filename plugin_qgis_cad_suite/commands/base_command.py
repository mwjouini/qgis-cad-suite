# -*- coding: utf-8 -*-
"""
Base CadCommand abstract class defining the interactive CAD command workflow:
Prompting, multi-step input handling, coordinate parsing, dynamic rubberband preview,
and transaction commit/rollback.
"""

from abc import ABC, abstractmethod
from typing import List, Optional, Tuple
import math
import re

from qgis.core import (
    QgsPointXY,
    QgsGeometry,
    QgsVectorLayer,
    QgsFeature,
    QgsFeatureRequest,
    QgsWkbTypes,
    QgsMessageLog,
    QgsProject,
    QgsCoordinateTransform,
    QgsCoordinateReferenceSystem,
    Qgis,
)
from qgis.gui import QgsRubberBand

from ..compat import tr


def _geom_enum(name: str):
    """Geometry-type enum valid on QGIS 3.x and 4.x ('Line', 'Polygon', 'Point')."""
    gt = getattr(Qgis, "GeometryType", None)
    if gt is not None and hasattr(gt, name):
        return getattr(gt, name)
    return getattr(QgsWkbTypes, name + "Geometry")


GEOM_LINE = _geom_enum("Line")
GEOM_POLYGON = _geom_enum("Polygon")
GEOM_POINT = _geom_enum("Point")

_NUM = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_POLAR_RE = re.compile(r"^(@?)\s*(" + _NUM + r")\s*<\s*(" + _NUM + r")$")


class CadCommand(ABC):
    """
    Abstract base class for all AutoCAD-like commands in QGIS CAD Suite.
    """

    NAME = "BASE"
    DESCRIPTION = "Base CAD Command"
    ALIASES: List[str] = []

    def __init__(self, plugin, iface):
        """
        Initialize the command.
        :param plugin: Reference to QgisCadSuitePlugin instance
        :param iface: QgisInterface instance
        """
        self.plugin = plugin
        self.iface = iface
        if hasattr(plugin, "studio_window") and plugin.studio_window and plugin.studio_window.isVisible():
            self.canvas = plugin.studio_window.canvas
        elif hasattr(plugin, "canvas") and plugin.canvas:
            self.canvas = plugin.canvas
        elif iface:
            self.canvas = iface.mapCanvas()
        else:
            self.canvas = None
        engine = getattr(plugin, "cad_engine", None)
        from ..core.cadengine import CadEngine
        if isinstance(engine, CadEngine):
            self.engine = engine
        else:
            self.engine = CadEngine()
        self.is_active = False
        self.step = 0
        self.rubber_band: Optional[QgsRubberBand] = None
        self._current_prompt = ""
        self._options: List[str] = []

    def log(self, message: str, level=Qgis.Info):
        """Log message to QGIS CAD Suite panel."""
        QgsMessageLog.logMessage(f"[{self.NAME}] {message}", "QGIS CAD Suite", level)

    def print_to_console(self, message: str):
        """Print output directly to CAD command line dock or Studio floating CLI."""
        message = tr(message)
        if hasattr(self.plugin, "command_dock") and self.plugin.command_dock:
            self.plugin.command_dock.append_history(message)
        if hasattr(self.plugin, "studio_window") and self.plugin.studio_window and self.plugin.studio_window.floating_cli:
            self.plugin.studio_window.floating_cli.append_log(message)

    def set_prompt(self, prompt: str, options: Optional[List[str]] = None):
        """Update the prompt shown on the command line."""
        prompt = tr(prompt)
        self._options = list(options or [])
        # AutoCAD style: the option list lives INSIDE the prompt, once ("... [A/B] :").
        # Callers that already wrote "[A/B]" in the prompt are never given a second list.
        if self._options and "[" not in prompt:
            base = prompt.rstrip()
            tail = ""
            if base.endswith(":"):
                base, tail = base[:-1].rstrip(), " :"
            prompt = f"{base} [{'/'.join(self._options)}]{tail}"
        self._current_prompt = prompt
        if hasattr(self.plugin, "command_dock") and self.plugin.command_dock:
            self.plugin.command_dock.set_prompt(prompt, self._options)
        if hasattr(self.plugin, "studio_window") and self.plugin.studio_window and self.plugin.studio_window.floating_cli:
            self.plugin.studio_window.floating_cli.set_prompt(prompt)

    def get_prompt(self) -> str:
        """Return the current prompt string."""
        return self._current_prompt

    def get_options(self) -> List[str]:
        """Return list of active option keywords."""
        return self._options

    def init_rubber_band(self, geom_type=GEOM_LINE):
        """Create or reset canvas rubberband for interactive dynamic preview."""
        if self.rubber_band is not None:
            self.rubber_band.reset(geom_type)
        elif self.canvas:
            self.rubber_band = QgsRubberBand(self.canvas, geom_type)
        if self.rubber_band is not None:
            from ..compat import QColor
            self.rubber_band.setColor(QColor(255, 140, 0, 180))
            self.rubber_band.setWidth(2)

    def clear_rubber_band(self):
        """Clear and remove temporary rubberband from canvas."""
        if self.rubber_band is not None:
            rb = self.rubber_band
            self.rubber_band = None
            try:
                rb.reset()
                scene = rb.scene()
                if scene is not None:
                    scene.removeItem(rb)
            except Exception:
                pass
        if self.canvas:
            self.canvas.refresh()

    def parse_coordinate(self, text: str, last_point: Optional[QgsPointXY] = None) -> Optional[QgsPointXY]:
        """
        Parse CAD coordinate syntax:
        - Absolute Cartesian: 'X,Y' or '#X,Y' (e.g. 1500.5,2300.2)
        - Relative Cartesian: '@dX,dY' (e.g. @10,-25)
        - Polar: 'Dist<AngleDeg', '@Dist<AngleDeg', or '#Dist<AngleDeg' (absolute from origin)
        """
        raw = (text or "").strip()
        if not raw:
            return None

        force_absolute = raw.startswith("#")
        if force_absolute:
            raw = raw[1:].strip()

        # Polar format: [@]Distance<Angle
        polar_match = _POLAR_RE.match(raw)
        if polar_match:
            dist = float(polar_match.group(2))
            angle_deg = float(polar_match.group(3))
            if not (math.isfinite(dist) and math.isfinite(angle_deg)):
                return None
            rad = math.radians(angle_deg)
            if force_absolute:
                base = QgsPointXY(0.0, 0.0)
            else:
                base = last_point if last_point else QgsPointXY(0.0, 0.0)
            return QgsPointXY(base.x() + dist * math.cos(rad), base.y() + dist * math.sin(rad))

        relative = raw.startswith("@") and not force_absolute
        if relative:
            if not last_point:
                return None
            raw = raw[1:]

        # Cartesian: X,Y (an optional Z is ignored); tolerate spaces and ';'
        parts = [p.strip() for p in re.split(r"[,;]", raw)]
        if len(parts) in (2, 3):
            try:
                x, y = float(parts[0]), float(parts[1])
            except ValueError:
                return None
            if not (math.isfinite(x) and math.isfinite(y)):
                return None
            if relative:
                return QgsPointXY(last_point.x() + x, last_point.y() + y)
            return QgsPointXY(x, y)

        return None

    def resolve_direct_distance(
        self,
        text: str,
        last_point: Optional[QgsPointXY],
        cursor_pt: Optional[QgsPointXY] = None,
    ) -> Optional[QgsPointXY]:
        """
        AutoCAD Direct Distance Entry (DDE):
        When the user types a single numeric distance, project it from ``last_point``
        along the current cursor/polar/ortho vector (defaulting to +X if no cursor movement).
        """
        if last_point is None:
            return None
        raw = (text or "").strip()
        if not raw or "," in raw or ";" in raw or "<" in raw or "@" in raw or "#" in raw:
            return None
        try:
            dist = float(raw)
        except ValueError:
            return None
        if not math.isfinite(dist) or dist <= 0.0:
            return None
        if cursor_pt is not None and (cursor_pt.x() != last_point.x() or cursor_pt.y() != last_point.y()):
            ang = math.atan2(cursor_pt.y() - last_point.y(), cursor_pt.x() - last_point.x())
        else:
            ang = 0.0
        return QgsPointXY(last_point.x() + dist * math.cos(ang), last_point.y() + dist * math.sin(ang))

    # ------------------------------------------------------------------
    # CRS / unit / picking helpers shared by all commands
    # ------------------------------------------------------------------
    def canvas_crs(self) -> QgsCoordinateReferenceSystem:
        """CRS in which clicked / typed points are expressed (map canvas CRS)."""
        try:
            if self.canvas is not None:
                crs = self.canvas.mapSettings().destinationCrs()
                if crs.isValid():
                    return crs
        except Exception:
            pass
        return QgsProject.instance().crs()

    def is_geographic(self) -> bool:
        crs = self.canvas_crs()
        return bool(crs.isValid() and crs.isGeographic())

    def unit_scale(self) -> float:
        """Multiplier converting metres into canvas map units (1 projected, ~1/111320 for degrees)."""
        return 1.0 / 111320.0 if self.is_geographic() else 1.0

    # --- local metric frame (direction-aware metres <-> degrees) -------------
    def local_scales(self, pt: QgsPointXY) -> Tuple[float, float]:
        """
        Map units per metre (kx, ky) in the east-west and north-south directions at `pt`.
        (1, 1) on a projected canvas; on a geographic canvas kx = deg / (N cos(lat)) and
        ky = deg / M (ellipsoid of the project, WGS84 fallback), so a typed length in metres
        keeps its true ground size in both directions.
        """
        if not self.is_geographic():
            return 1.0, 1.0
        a, b = 6378137.0, 6356752.314245
        try:
            from ..core.geometry_utils import make_distance_area
            da = make_distance_area(self.canvas_crs())
            sa, sb = float(da.ellipsoidSemiMajor()), float(da.ellipsoidSemiMinor())
            if sa > 1.0 and sb > 1.0:
                a, b = sa, sb
        except Exception:
            pass
        e2 = 1.0 - (b / a) ** 2
        try:
            lat = math.radians(max(-89.5, min(89.5, float(pt.y()))))
        except Exception:
            lat = 0.0
        w = math.sqrt(1.0 - e2 * math.sin(lat) ** 2)
        n_rad = a / w
        m_rad = a * (1.0 - e2) / (w ** 3)
        return math.degrees(1.0 / (n_rad * math.cos(lat))), math.degrees(1.0 / m_rad)

    def metric_point(self, origin: QgsPointXY, dx_m: float, dy_m: float) -> QgsPointXY:
        """Point at (dx_m east, dy_m north) metres from `origin`, in canvas map units."""
        kx, ky = self.local_scales(origin)
        return QgsPointXY(origin.x() + dx_m * kx, origin.y() + dy_m * ky)

    def to_metric_pt(self, pt: QgsPointXY, origin: QgsPointXY) -> QgsPointXY:
        kx, ky = self.local_scales(origin)
        return QgsPointXY((pt.x() - origin.x()) / kx, (pt.y() - origin.y()) / ky)

    def from_metric_pt(self, pt: QgsPointXY, origin: QgsPointXY) -> QgsPointXY:
        kx, ky = self.local_scales(origin)
        return QgsPointXY(origin.x() + pt.x() * kx, origin.y() + pt.y() * ky)

    def to_metric_geom(self, geom: QgsGeometry, origin: QgsPointXY) -> QgsGeometry:
        """Copy of `geom` in a local metre frame centred on `origin` (identity when projected)."""
        if geom is None or geom.isNull() or not self.is_geographic():
            return geom
        kx, ky = self.local_scales(origin)
        from ..core.cadengine import CadEngine
        return CadEngine._map_vertices(geom, lambda x, y: ((x - origin.x()) / kx, (y - origin.y()) / ky))

    def from_metric_geom(self, geom: Optional[QgsGeometry], origin: QgsPointXY) -> Optional[QgsGeometry]:
        """Inverse of to_metric_geom."""
        if geom is None or geom.isNull() or not self.is_geographic():
            return geom
        kx, ky = self.local_scales(origin)
        from ..core.cadengine import CadEngine
        return CadEngine._map_vertices(geom, lambda x, y: (origin.x() + x * kx, origin.y() + y * ky))

    def metric_circle(self, center: QgsPointXY, radius_m: float, segments: int = 72) -> QgsGeometry:
        """True metric circle of radius_m metres (an ellipse in degrees on a geographic canvas)."""
        kx, ky = self.local_scales(center)
        pts = []
        for i in range(segments):
            ang = 2.0 * math.pi * i / segments
            pts.append(QgsPointXY(center.x() + radius_m * math.cos(ang) * kx,
                                  center.y() + radius_m * math.sin(ang) * ky))
        pts.append(pts[0])
        return QgsGeometry.fromPolylineXY(pts)

    def pick_tolerance(self, pixels: float = 10.0, max_map_units: Optional[float] = None) -> float:
        """
        Selection tolerance in canvas map units.
        Capped to a safe maximum (default 50-100 map units or geographic equivalent)
        to prevent runaway bounding boxes and GUI freezes when canvas is zoomed out.
        """
        tol = 5.0 * self.unit_scale()
        try:
            if self.canvas is not None:
                mupp = float(self.canvas.mapUnitsPerPixel())
                if math.isfinite(mupp) and mupp > 0:
                    tol = mupp * pixels
        except Exception:
            pass

        # Determine safe maximum in canvas map units (50-100 map units or degree equivalent)
        max_units = 100.0 if max_map_units is None else max_map_units
        safe_max = max_units * self.unit_scale()
        if safe_max > 0 and tol > safe_max:
            tol = safe_max

        return max(tol, 1e-12)

    def measure_distance(self, p1: QgsPointXY, p2: QgsPointXY) -> float:
        """Distance in metres on a geographic canvas (ellipsoidal), in map units otherwise."""
        if self.is_geographic():
            try:
                from ..core.geometry_utils import make_distance_area
                return make_distance_area(self.canvas_crs()).measureLine(p1, p2)
            except Exception:
                pass
        return math.hypot(p2.x() - p1.x(), p2.y() - p1.y())

    def _xform(self, src, dst):
        if src is None or dst is None or not src.isValid() or not dst.isValid() or src == dst:
            return None
        return QgsCoordinateTransform(src, dst, QgsProject.instance())

    def geom_to_canvas(self, layer: QgsVectorLayer, geom: QgsGeometry) -> QgsGeometry:
        """Copy of a layer-CRS geometry expressed in canvas CRS."""
        g = QgsGeometry(geom)
        xf = self._xform(layer.crs(), self.canvas_crs())
        if xf is not None:
            try:
                g.transform(xf)
            except Exception:
                pass
        return g

    def point_to_layer(self, layer: QgsVectorLayer, pt: QgsPointXY) -> QgsPointXY:
        xf = self._xform(self.canvas_crs(), layer.crs())
        if xf is None:
            return QgsPointXY(pt)
        try:
            return xf.transform(pt)
        except Exception:
            return QgsPointXY(pt)

    def pick_feature(
        self,
        layer: QgsVectorLayer,
        point: QgsPointXY,
        exclude=(),
        pixels: float = 10.0,
        max_candidates: int = 50,
        max_map_units: Optional[float] = None,
    ) -> Optional[QgsFeature]:
        """
        Nearest feature of ``layer`` within a screen tolerance of the canvas-CRS ``point``.
        Safely limits candidate search and uses ExactIntersect filter to avoid GUI freezes.
        """
        if layer is None or not layer.isValid():
            return None
        if not math.isfinite(point.x()) or not math.isfinite(point.y()):
            return None
        try:
            if layer.featureCount() == 0:
                return None
        except Exception:
            pass

        tol = self.pick_tolerance(pixels, max_map_units=max_map_units)
        lp = self.point_to_layer(layer, point)
        if not math.isfinite(lp.x()) or not math.isfinite(lp.y()):
            return None

        ltol = tol
        if self._xform(self.canvas_crs(), layer.crs()) is not None:
            try:
                lp2 = self.point_to_layer(layer, QgsPointXY(point.x() + tol, point.y()))
                transformed_tol = math.hypot(lp2.x() - lp.x(), lp2.y() - lp.y())
                if math.isfinite(transformed_tol) and transformed_tol > 0:
                    ltol = transformed_tol
            except Exception:
                pass

        # Determine safe maximum in layer CRS units to avoid multi-km tolerances
        layer_is_geo = bool(layer.crs().isValid() and layer.crs().isGeographic())
        layer_scale = (1.0 / 111320.0) if layer_is_geo else 1.0
        max_units = 100.0 if max_map_units is None else max_map_units
        safe_max_ltol = max_units * layer_scale
        if safe_max_ltol > 0 and ltol > safe_max_ltol:
            ltol = safe_max_ltol
        ltol = max(ltol, 1e-12)

        pg = QgsGeometry.fromPointXY(lp)
        rect = pg.boundingBox()
        rect.grow(ltol)
        if rect.isNull() or rect.isEmpty():
            return None

        req = QgsFeatureRequest().setFilterRect(rect)
        if hasattr(QgsFeatureRequest, "ExactIntersect"):
            req.setFlags(QgsFeatureRequest.ExactIntersect)
        elif hasattr(QgsFeatureRequest, "Flag") and hasattr(QgsFeatureRequest.Flag, "ExactIntersect"):
            req.setFlags(QgsFeatureRequest.Flag.ExactIntersect)

        exclude_set = set(exclude) if exclude else set()
        try:
            req.setLimit(max(100, max_candidates * 2 + len(exclude_set)))
        except Exception:
            pass

        best, best_d = None, None
        evaluated = 0
        try:
            for f in layer.getFeatures(req):
                fid = f.id()
                if fid in exclude_set:
                    continue
                g = f.geometry()
                if g is None or g.isNull() or g.isEmpty():
                    continue
                evaluated += 1
                if evaluated > max_candidates:
                    break
                d = g.distance(pg)
                if d <= ltol and (best_d is None or d < best_d):
                    best, best_d = QgsFeature(f), d
        except Exception as e:
            self.log(f"pick_feature iteration error: {e}", Qgis.Warning)

        return best

    def add_geom(self, geometry, title, attributes=None, layer=None, template=None) -> bool:
        """Add a canvas-CRS geometry through the transaction manager (CRS/type safe)."""
        mgr = getattr(self.plugin, "transaction_manager", None)
        if mgr is None:
            return False
        if layer is None:
            layer = self.get_target_layer()
        return mgr.add_geometry(
            geometry, title, attributes=attributes, source_crs=self.canvas_crs(),
            target_layer=layer, template_feature=template,
        )

    def modify_geom(self, layer, fid, geometry, title) -> bool:
        """Replace feature geometry (canvas-CRS geometry) through the transaction manager."""
        mgr = getattr(self.plugin, "transaction_manager", None)
        if mgr is None:
            return False
        return mgr.modify_geometry(layer, fid, geometry, title, source_crs=self.canvas_crs())

    def edit_group(self, layers, title):
        """Context manager grouping several edits into one undo step."""
        mgr = getattr(self.plugin, "transaction_manager", None)
        if mgr is None or not hasattr(mgr, "edit_group"):
            from contextlib import nullcontext
            return nullcontext()
        return mgr.edit_group(layers, title)

    def get_target_layer(self) -> Optional[QgsVectorLayer]:
        """Retrieve active editable vector layer or request user to select one."""
        layer = None
        if hasattr(self.plugin, "studio_window") and self.plugin.studio_window:
            canvas = getattr(self.plugin.studio_window, "canvas", None)
            if canvas and canvas.currentLayer():
                layer = canvas.currentLayer()
        if not layer and hasattr(self.plugin, "canvas") and self.plugin.canvas:
            layer = self.plugin.canvas.currentLayer()
        if not layer and self.iface:
            try:
                layer = self.iface.activeLayer()
            except Exception:
                pass
        if isinstance(layer, QgsVectorLayer):
            return layer
        return None

    @abstractmethod
    def start(self):
        """Initialize the command execution lifecycle."""
        self.is_active = True
        self.step = 0

    @abstractmethod
    def handle_input(self, text: str) -> bool:
        """
        Handle text entered in the command line.
        :param text: Raw user string input
        :return: True if input was processed successfully, False otherwise
        """
        pass

    def handle_canvas_click(self, point: QgsPointXY) -> bool:
        """
        Handle map canvas mouse clicks.
        :param point: Clicked point in map canvas CRS coordinates
        :return: True if click was handled
        """
        return False

    def handle_mouse_move(self, point: QgsPointXY):
        """Handle map canvas mouse movement for dynamic rubberband preview."""
        pass

    @abstractmethod
    def commit(self) -> bool:
        """Commit created or modified geometries into the active QGIS layer."""
        pass

    def cancel(self):
        """Cancel and abort the command, clearing rubberbands and states."""
        self.is_active = False
        self.clear_rubber_band()
        self.print_to_console(f"Commande « {self.NAME} » annulée.")
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()


class SelectionCommand(CadCommand):
    """
    Base for commands that act on a selection set (MOVE, COPY, ROTATE, SCALE, MIRROR, ARRAY).
    Step -1 = gathering objects (pre-selected on the layer or clicked), step 0 and later are
    command specific. Subclasses implement ``on_selection_ready``.
    """

    LABEL = ""
    MAX_SELECTION_OBJECTS = 500  # Cap selection set to keep Qt event loop responsive

    def __init__(self, plugin, iface):
        super().__init__(plugin, iface)
        self.selected_fids: List[int] = []
        self.layer: Optional[QgsVectorLayer] = None
        self._cached_preview_geoms: List[QgsGeometry] = []

    def on_selection_ready(self):
        """Called once at least one object is selected (set step + prompt)."""
        self.step = 0
        self._cache_preview_geometries()

    def _cache_preview_geometries(self, max_features: int = 50):
        """Cache canvas-CRS geometries for responsive, lag-free rubber band preview."""
        self._cached_preview_geoms = []
        layer, feats = self.target_features(max_features=max_features)
        if layer and feats:
            for f in feats:
                g = f.geometry()
                if g and not g.isNull() and not g.isEmpty():
                    cg = self.geom_to_canvas(layer, g)
                    if cg and not cg.isNull() and not cg.isEmpty():
                        self._cached_preview_geoms.append(cg)

    def start(self):
        super().start()
        self.layer = self.get_target_layer()
        if self.layer is None or not self.layer.isValid():
            # Check canvas current layer or project layers
            if self.canvas and self.canvas.currentLayer() and isinstance(self.canvas.currentLayer(), QgsVectorLayer):
                self.layer = self.canvas.currentLayer()
            else:
                for lyr in QgsProject.instance().mapLayers().values():
                    if isinstance(lyr, QgsVectorLayer) and lyr.isSpatial():
                        self.layer = lyr
                        break
        if self.layer is None or not self.layer.isValid():
            self.selected_fids = []
            self.step = -1
            self.set_prompt(f"{self.LABEL} Choix des objets (aucun calque vectoriel actif) :")
            self.print_to_console(f"{self.LABEL} : aucun calque vectoriel actif. Sélectionnez un calque.")
            return

        try:
            raw_ids = list(self.layer.selectedFeatureIds())
        except Exception:
            raw_ids = []

        if not raw_ids:
            self.selected_fids = []
            self.step = -1
            self.set_prompt(f"{self.LABEL} Choix des objets (cliquez sur les objets, puis Entrée ou clic-droit) :")
            self.print_to_console(
                f"{self.LABEL} : Aucun objet sélectionné. Cliquez sur les entités puis validez avec Entrée ou clic-droit."
            )
        else:
            if len(raw_ids) > self.MAX_SELECTION_OBJECTS:
                self.selected_fids = raw_ids[:self.MAX_SELECTION_OBJECTS]
                self.print_to_console(
                    f"{self.LABEL} : Grand nombre d'objets sélectionnés ({len(raw_ids)}). "
                    f"Sélection limitée aux {self.MAX_SELECTION_OBJECTS} premiers pour préserver la réactivité."
                )
            else:
                self.selected_fids = raw_ids
            self.on_selection_ready()

    def selection_input(self, text: str) -> Optional[bool]:
        """Handle typed input while step == -1. Returns None when not in selection mode."""
        if self.step != -1:
            return None
        layer = self.layer or self.get_target_layer()
        if layer is not None and layer.isValid():
            self.layer = layer

        raw = (text or "").strip()
        if raw.upper() in ("ALL", "TOUT", "*"):
            if self.layer is not None and self.layer.isValid():
                all_ids = [f.id() for f in self.layer.getFeatures()]
                self.selected_fids = all_ids[:self.MAX_SELECTION_OBJECTS]
                try:
                    self.layer.selectByIds(self.selected_fids)
                except Exception:
                    pass
                self.print_to_console(f"{len(self.selected_fids)} objet(s) sélectionné(s) (TOUT).")
                self.on_selection_ready()
                return True

        if layer is not None and layer.isValid():
            try:
                raw_ids = list(layer.selectedFeatureIds())
                combined = list(dict.fromkeys(self.selected_fids + raw_ids))
                if len(combined) > self.MAX_SELECTION_OBJECTS:
                    self.selected_fids = combined[:self.MAX_SELECTION_OBJECTS]
                    self.print_to_console(
                        f"{self.LABEL} : Sélection limitée aux {self.MAX_SELECTION_OBJECTS} premiers objets (sur {len(combined)})."
                    )
                else:
                    self.selected_fids = combined
            except Exception:
                pass
        if not self.selected_fids:
            self.print_to_console(f"{self.LABEL} annulé (aucun objet sélectionné).")
            self.cancel()
            return False
        self.print_to_console(f"{len(self.selected_fids)} objet(s) sélectionné(s).")
        self.on_selection_ready()
        return True

    def selection_click(self, point: QgsPointXY) -> Optional[bool]:
        """Handle a click while step == -1 (adds the nearest object). None when not selecting."""
        if self.step != -1:
            return None
        layer = self.layer or self.get_target_layer()
        if layer is None or not layer.isValid():
            return False
        self.layer = layer

        if len(self.selected_fids) >= self.MAX_SELECTION_OBJECTS:
            self.print_to_console(
                f"{self.LABEL} : Limite de sélection atteinte ({self.MAX_SELECTION_OBJECTS} objets). Appuyez sur Entrée ou clic-droit pour valider."
            )
            return True

        f = self.pick_feature(layer, point, exclude=self.selected_fids)
        if f is None:
            return False
        fid = f.id()
        if fid not in self.selected_fids:
            self.selected_fids.append(fid)
            try:
                layer.select(fid)
            except Exception:
                pass
            self.print_to_console(
                f"1 objet ajouté ({len(self.selected_fids)} au total). Appuyez sur Entrée ou clic-droit pour valider."
            )
        return True

    def target_features(self, max_features: Optional[int] = None):
        """Valid features of the selection set (re-read from the layer efficiently)."""
        layer = self.layer or self.get_target_layer()
        if layer is None or not layer.isValid():
            return layer, []
        limit = max_features or self.MAX_SELECTION_OBJECTS
        try:
            ids = self.selected_fids or list(layer.selectedFeatureIds())
        except Exception:
            ids = self.selected_fids or []
        if not ids:
            return layer, []
        if len(ids) > limit:
            ids = ids[:limit]

        feats = []
        try:
            req = QgsFeatureRequest().setFilterFids(ids)
            for f in layer.getFeatures(req):
                if f is not None and f.isValid() and f.hasGeometry():
                    feats.append(QgsFeature(f))
                    if len(feats) >= limit:
                        break
        except Exception:
            for fid in ids:
                f = layer.getFeature(fid)
                if f is not None and f.isValid() and f.hasGeometry():
                    feats.append(f)
                    if len(feats) >= limit:
                        break
        return layer, feats

    def finish(self) -> bool:
        self.clear_rubber_band()
        self.is_active = False
        if self.layer is not None and self.layer.isValid():
            try:
                self.layer.removeSelection()
            except Exception:
                pass
        self.selected_fids = []
        if hasattr(self.plugin, "finish_active_command"):
            self.plugin.finish_active_command()
        return True

    def commit(self) -> bool:
        return self.finish()
