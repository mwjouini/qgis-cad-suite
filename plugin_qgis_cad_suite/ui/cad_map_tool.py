# -*- coding: utf-8 -*-
"""
Interactive map canvas tool for QGIS CAD Suite.

Routes clicks / moves to the active CadCommand with:
- OSNAP glyphs (AutoCAD shapes) driven by the canvas' QGIS snapping utilities
  (i.e. the project snapping configuration);
- Ortho (F8), polar (F10) and IsoDraft constraints + green tracking ray;
- live coordinates (project CRS, degrees or projected units) in the status bar;
- AutoCAD Dynamic Input: Distance/Angle (or X/Y) boxes near the cursor, typing
  goes into the focused box, Tab locks it, Enter commits through the command line;
- idle selection (window / crossing / pickbox) and cold / warm / hot grips with
  vertex stretching on the active layer;
- type-ahead: typing on the canvas goes to the command line when no DYN input applies.
"""

import math
from typing import Dict, List, Optional

from qgis.gui import QgsMapTool, QgsMapMouseEvent, QgsVertexMarker
from qgis.core import QgsPointXY, QgsPointLocator
from ..compat import Qt, QCursor, QColor, QEvent, QMenu, QPointF, qenum, is_deleted, safe_disconnect, tr
from .cad_crosshair import CadCrosshairOverlay, osnap_label


def _key(name):
    return qenum(Qt, "Key", name)


_MAX_GRIP_FEATURES = 200
_MAX_GRIPS = 3000
_GRIP_HIT_PX = 6.0

# QgsPointLocator match type -> AutoCAD OSNAP glyph (checked in this order)
_MATCH_KINDS = (
    ("LineEndpoint", "endpoint"),
    ("MiddleOfSegment", "midpoint"),
    ("Centroid", "center"),
    ("Vertex", "endpoint"),
    ("Edge", "nearest"),
    ("Area", "area"),
)


class CadMapTool(QgsMapTool):
    """Map tool capturing canvas events for active CAD commands with OSNAP feedback."""

    def __init__(self, canvas, plugin, parent_window=None):
        super().__init__(canvas)
        self.plugin = plugin
        self.canvas = canvas
        self.parent_window = parent_window

        self.setCursor(QCursor(qenum(Qt, "CursorShape", "BlankCursor")))

        # Fallback OSNAP marker (QGIS canvas item) used only when the vector glyph
        # overlay is unavailable. Its green is asserted by the test-suite.
        self.snap_marker = QgsVertexMarker(self.canvas)
        self.snap_marker.setColor(QColor("#00c853"))
        self.snap_marker.setPenWidth(2)
        self.snap_marker.setIconSize(12)
        self.snap_marker.setIconType(QgsVertexMarker.ICON_BOX)
        self.snap_marker.hide()

        self.crosshair_overlay: Optional[CadCrosshairOverlay] = None
        try:
            if self.canvas is not None and not is_deleted(self.canvas):
                self.crosshair_overlay = CadCrosshairOverlay(self.canvas)
        except Exception:
            self.crosshair_overlay = None

        self._last_snapped_pt: Optional[QgsPointXY] = None
        self._last_snap_kind: str = ""
        self._last_cursor_pt: Optional[QgsPointXY] = None
        self._last_event_pos = None
        self._sel_drag_start_px = None
        self._sel_drag_start_map: Optional[QgsPointXY] = None
        self._dyn_last_prompt: Optional[str] = None
        self._dyn_live = (None, None)

        # Grips
        self._grip_items: List[Dict] = []
        self._grips_dirty = True
        self._grip_screen_key = None
        self._warm_grip = -1
        self._hot_grip = -1

        self._watched = []
        self._connect_canvas()

    # ------------------------------------------------------------------
    # Wiring
    # ------------------------------------------------------------------
    def _connect_canvas(self):
        cv = self.canvas
        if cv is None or is_deleted(cv):
            return
        for sig_name, slot in (
            ("selectionChanged", self._on_selection_changed),
            ("currentLayerChanged", self._on_selection_changed),
            ("extentsChanged", self._on_extent_changed),
            ("rotationChanged", self._on_extent_changed),
        ):
            sig = getattr(cv, sig_name, None)
            if sig is not None:
                try:
                    sig.connect(slot)
                    self._watched.append((sig, slot))
                except Exception:
                    pass
        try:
            cv.installEventFilter(self)
            vp = cv.viewport()
            if vp is not None:
                vp.installEventFilter(self)
        except Exception:
            pass

    def _active_command(self):
        cmd = getattr(self.plugin, "active_command", None)
        if cmd is not None and getattr(cmd, "is_active", False):
            return cmd
        return None

    def _overlay(self) -> Optional[CadCrosshairOverlay]:
        ov = getattr(self, "crosshair_overlay", None)
        if ov is not None and not is_deleted(ov):
            return ov
        return None

    def _is_current_tool(self) -> bool:
        try:
            return self.canvas is not None and not is_deleted(self.canvas) and self.canvas.mapTool() is self
        except Exception:
            return False

    def cleanup(self):
        """Remove canvas items owned by the tool (call before deleting it)."""
        for sig, slot in self._watched:
            safe_disconnect(sig, slot)
        self._watched = []
        try:
            if self.canvas is not None and not is_deleted(self.canvas):
                self.canvas.removeEventFilter(self)
                vp = self.canvas.viewport()
                if vp is not None:
                    vp.removeEventFilter(self)
        except Exception:
            pass
        marker = getattr(self, "snap_marker", None)
        if marker is not None and not is_deleted(marker):
            try:
                marker.hide()
                if self.canvas is not None and not is_deleted(self.canvas):
                    scene = self.canvas.scene()
                    if scene is not None:
                        scene.removeItem(marker)
            except Exception:
                pass
        self.snap_marker = None
        ov = self._overlay()
        if ov is not None:
            try:
                ov.hide()
                ov.deleteLater()
            except Exception:
                pass
        self.crosshair_overlay = None
        self._hide_dynamic_input()

    def deactivate(self):
        if getattr(self, "snap_marker", None) is not None and not is_deleted(self.snap_marker):
            self.snap_marker.hide()
        ov = self._overlay()
        if ov is not None:
            ov.set_active(False)
            ov.clear_grips()
        self._cancel_grip_stretch()
        self._hide_dynamic_input()
        super().deactivate()

    def activate(self):
        super().activate()
        ov = self._overlay()
        if ov is not None:
            ov.set_active(True)
            ov.sync_geometry()
        self._grips_dirty = True
        self._refresh_grips()

    # ------------------------------------------------------------------
    # Event filter: Tab for Dynamic Input (QWidget eats Tab before keyPressEvent),
    # leave/enter to hide the crosshair outside the canvas.
    # ------------------------------------------------------------------
    def eventFilter(self, obj, event):
        try:
            et = event.type()
            if et == qenum(QEvent, "Type", "KeyPress") and self._is_current_tool():
                key = event.key()
                if key in (_key("Key_Tab"), _key("Key_Backtab")):
                    dyn = self._dyn_widget()
                    if dyn is not None and self._active_command() is not None:
                        dyn.cycle_field(backwards=(key == _key("Key_Backtab")))
                        self._refresh_after_dyn_edit()
                        return True
            elif et == qenum(QEvent, "Type", "Leave") and self._is_current_tool():
                ov = self._overlay()
                if ov is not None:
                    ov.set_cursor_pos(None)
                    ov.clear_snap_marker()
                    ov.clear_tracking_guide()
                dyn = self._dyn_widget()
                if dyn is not None and not dyn.has_input():
                    dyn.hide()
        except Exception:
            pass
        return False

    # ------------------------------------------------------------------
    # Mouse
    # ------------------------------------------------------------------
    def canvasPressEvent(self, event: QgsMapMouseEvent):
        pt = self._resolve_snapped_point(event.mapPoint())
        cmd = self._active_command()
        left = event.button() == qenum(Qt, "MouseButton", "LeftButton")
        right = event.button() == qenum(Qt, "MouseButton", "RightButton")
        if left:
            if cmd:
                cmd.handle_canvas_click(pt)
                self._after_command_input()
            elif self._hot_grip >= 0:
                self._apply_grip_stretch(pt)
            elif self._warm_grip >= 0:
                self._start_grip_stretch(self._warm_grip, event.pos())
            else:
                # Idle selection: Window (L->R) / Crossing (R->L) box or pickbox click
                self._sel_drag_start_px = event.pos()
                self._sel_drag_start_map = event.mapPoint()
                ov = self._overlay()
                if ov is not None:
                    ov.set_selection_window(event.pos(), event.pos())
        elif right:
            if self._hot_grip >= 0:
                self._cancel_grip_stretch()
            elif cmd:
                # AutoCAD: right-click acts as Enter while a command runs
                dyn = self._dyn_widget()
                if dyn is not None and dyn.has_input():
                    self._commit_dynamic_input()
                else:
                    cmd.handle_input("")
                    self._after_command_input()
            else:
                self._show_canvas_context_menu(event)

    def canvasReleaseEvent(self, event: QgsMapMouseEvent):
        if event.button() == qenum(Qt, "MouseButton", "LeftButton") and self._sel_drag_start_px is not None:
            start_px = self._sel_drag_start_px
            start_map = self._sel_drag_start_map
            self._sel_drag_start_px = None
            self._sel_drag_start_map = None
            ov = self._overlay()
            if ov is not None:
                ov.clear_selection_window()
            if self._active_command() is None:
                additive = bool(event.modifiers() & qenum(Qt, "KeyboardModifier", "ShiftModifier"))
                self._perform_idle_selection(start_px, event.pos(), start_map, event.mapPoint(), additive)

    def _perform_idle_selection(self, start_px, end_px, start_map: QgsPointXY, end_map: QgsPointXY, additive: bool = False):
        """Idle pickbox click or Window (L->R) / Crossing (R->L) selection on the active vector layer."""
        from qgis.core import QgsVectorLayer, QgsRectangle, QgsGeometry, QgsFeatureRequest
        layer = self.canvas.currentLayer()
        if not isinstance(layer, QgsVectorLayer):
            return
        dx_px = abs(end_px.x() - start_px.x())
        dy_px = abs(end_px.y() - start_px.y())
        if dx_px < 4 and dy_px < 4:
            tol = self.canvas.mapUnitsPerPixel() * 5.0  # 10x10 px pickbox
            rect = QgsRectangle(end_map.x() - tol, end_map.y() - tol, end_map.x() + tol, end_map.y() + tol)
            is_crossing = True
        else:
            rect = QgsRectangle(
                min(start_map.x(), end_map.x()), min(start_map.y(), end_map.y()),
                max(start_map.x(), end_map.x()), max(start_map.y(), end_map.y()),
            )
            is_crossing = end_px.x() < start_px.x()
        # Canvas CRS -> layer CRS (GIS-correct when the layer CRS differs from the project CRS)
        try:
            layer_rect = self.canvas.mapSettings().mapToLayerCoordinates(layer, rect)
        except Exception:
            layer_rect = rect
        rect_geom = QgsGeometry.fromRect(layer_rect)
        request = QgsFeatureRequest().setFilterRect(layer_rect)
        try:
            request.setNoAttributes()
        except Exception:
            pass
        fids = []
        for feat in layer.getFeatures(request):
            g = feat.geometry()
            if g is None or g.isNull():
                continue
            if is_crossing:
                if g.intersects(rect_geom):
                    fids.append(feat.id())
            elif rect_geom.contains(g):
                fids.append(feat.id())
        if additive:
            layer.modifySelection(fids, [])
        else:
            layer.selectByIds(fids)

    def _show_canvas_context_menu(self, event: QgsMapMouseEvent):
        """AutoCAD-like right-click canvas context menu."""
        try:
            menu = QMenu(self.canvas)
            win = self.parent_window
            plugin = self.plugin

            def _run(name):
                return lambda checked=False: plugin.execute_command(name) if hasattr(plugin, "execute_command") else None

            last_cmd = getattr(plugin, "last_command_name", None) or "LIGNE"
            menu.addAction(f"{tr('Répéter')} {last_cmd}").triggered.connect(_run(last_cmd))
            recent = getattr(plugin, "recent_commands", []) or []
            if recent:
                sub_recent = menu.addMenu(tr("Entrée récente"))
                for r_cmd in recent[:5]:
                    sub_recent.addAction(r_cmd).triggered.connect(_run(r_cmd))
            menu.addSeparator()
            menu.addAction(tr("Couper (Ctrl+X)")).triggered.connect(lambda: getattr(win, "_action_cut", lambda: None)())
            menu.addAction(tr("Copier (Ctrl+C)")).triggered.connect(lambda: getattr(win, "_action_copy_clip", lambda: None)())
            menu.addAction(tr("Copier avec point de base (Ctrl+Maj+C)")).triggered.connect(_run("COPYBASE"))
            menu.addAction(tr("Coller (Ctrl+V)")).triggered.connect(lambda: getattr(win, "_action_paste_clip", lambda: None)())
            menu.addSeparator()
            sub_isolate = menu.addMenu(tr("Isoler les objets"))
            sub_isolate.addAction(tr("Masquer les objets non sélectionnés")).triggered.connect(
                lambda: getattr(win, "_action_isolate_selected", lambda: None)())
            sub_isolate.addAction(tr("Terminer l'isolement des objets")).triggered.connect(
                lambda: getattr(win, "_action_unisolate", lambda: None)())
            menu.addSeparator()
            menu.addAction(tr("Sélection rapide... (QSELECT)")).triggered.connect(_run("QSELECT"))
            menu.addAction(tr("Calculatrice rapide... (QUICKCALC)")).triggered.connect(_run("CALC"))
            menu.addSeparator()
            menu.addAction(tr("Zoom étendu (Z, E)")).triggered.connect(self.canvas.zoomToFullExtent)
            menu.addAction(tr("Panoramique (P)")).triggered.connect(_run("PAN"))
            menu.addSeparator()
            menu.addAction(tr("Propriétés (Ctrl+1)")).triggered.connect(
                lambda: getattr(win, "_toggle_properties_dock", lambda: None)())
            g_pos = event.globalPos() if hasattr(event, "globalPos") else self.canvas.mapToGlobal(event.pos())
            if hasattr(menu, "exec"):
                menu.exec(g_pos)
            else:
                menu.exec_(g_pos)
        except Exception:
            pass

    def canvasMoveEvent(self, event: QgsMapMouseEvent):
        raw_pt = event.mapPoint()
        pos = event.pos()
        self._last_event_pos = pos
        self._last_cursor_pt = raw_pt
        cmd = self._active_command()
        pt = self._resolve_snapped_point(raw_pt)

        ov = self._overlay()
        if ov is not None:
            ov.set_cursor_pos(pos)
            if self._sel_drag_start_px is not None and cmd is None:
                ov.set_selection_window(self._sel_drag_start_px, pos)
            self._update_cursor_style(ov, cmd)

        win = self.parent_window
        sb = getattr(win, "cad_status_bar", None) if win is not None else None
        if sb is not None:
            try:
                if hasattr(sb, "set_coordinates"):
                    sb.set_coordinates(pt.x(), pt.y(), 0.0)
                elif hasattr(sb, "update_coords"):
                    sb.update_coords(pt.x(), pt.y())
            except Exception:
                pass

        if cmd:
            cmd.handle_mouse_move(pt)
        elif self._hot_grip >= 0:
            self._update_grip_stretch(pt)
        elif self._grip_items and self._sel_drag_start_px is None:
            self._update_warm_grip(pos)
        self._update_tracking_guide(pt, cmd)
        self._update_dynamic_input(event, pt, cmd)

    def _update_cursor_style(self, ov, cmd):
        """Pickbox when idle / selecting objects; aperture square while picking points with OSNAP."""
        if cmd is None:
            ov.set_show_pickbox(True)
            ov.set_show_aperture(False)
            return
        prompt = ""
        try:
            prompt = (cmd.get_prompt() or "").lower()
        except Exception:
            pass
        selecting = any(k in prompt for k in ("sélection", "selection", "objet", "select"))
        ov.set_show_pickbox(selecting)
        osnap_on = bool(getattr(self.parent_window, "mode_osnap", True)) if self.parent_window else True
        ov.set_show_aperture(osnap_on and not selecting)

    def _update_tracking_guide(self, pt: QgsPointXY, cmd):
        ov = self._overlay()
        if ov is None:
            return
        ref = self._get_command_reference_point() if cmd else None
        win = self.parent_window
        if ref is None or win is None:
            ov.clear_tracking_guide()
            return
        mode = ""
        if getattr(win, "mode_isodraft", False):
            mode = "iso"
        elif getattr(win, "mode_ortho", False):
            mode = "ortho"
        elif getattr(win, "mode_polar", False):
            mode = "polar"
        elif getattr(win, "mode_dyn", False):
            mode = "dim"
        if not mode:
            ov.clear_tracking_guide()
            return
        try:
            r_px = self.toCanvasCoordinates(ref)
            c_px = self.toCanvasCoordinates(pt)
            ov.set_tracking_guide(QPointF(r_px), QPointF(c_px), mode)
        except Exception:
            ov.clear_tracking_guide()

    # ------------------------------------------------------------------
    # Dynamic input (DYN / F12)
    # ------------------------------------------------------------------
    def _dyn_widget(self):
        win = self.parent_window
        if win is None or not getattr(win, "mode_dyn", False):
            return None
        dyn = getattr(win, "dyn_input", None)
        if dyn is None or is_deleted(dyn):
            return None
        return dyn

    def _hide_dynamic_input(self):
        win = self.parent_window
        dyn = getattr(win, "dyn_input", None) if win is not None else None
        if dyn is not None and not is_deleted(dyn):
            if hasattr(dyn, "reset_input"):
                dyn.reset_input()
            dyn.hide()
        self._dyn_last_prompt = None

    def _canvas_crs(self):
        try:
            return self.canvas.mapSettings().destinationCrs()
        except Exception:
            return None

    def _is_geographic(self) -> bool:
        crs = self._canvas_crs()
        return bool(crs is not None and crs.isValid() and crs.isGeographic())

    def _distance_area(self):
        da = getattr(self, "_da", None)
        crs = self._canvas_crs()
        key = crs.authid() if crs is not None else ""
        if da is None or getattr(self, "_da_key", None) != key:
            from qgis.core import QgsDistanceArea, QgsProject
            da = QgsDistanceArea()
            try:
                da.setSourceCrs(crs, QgsProject.instance().transformContext())
                da.setEllipsoid(QgsProject.instance().ellipsoid() or "EPSG:7030")
            except Exception:
                pass
            self._da = da
            self._da_key = key
        return da

    def _metres_per_map_unit(self, ref: QgsPointXY, ux: float, uy: float) -> float:
        """Ellipsoidal metres per map unit along direction (ux, uy) at ``ref`` (geographic CRS)."""
        eps = 1e-3
        try:
            m = self._distance_area().measureLine(ref, QgsPointXY(ref.x() + ux * eps, ref.y() + uy * eps))
            if m > 0:
                return m / eps
        except Exception:
            pass
        return 111320.0

    def _display_distance(self, ref: QgsPointXY, pt: QgsPointXY) -> float:
        """Distance shown in the HUD: map units (projected) or ellipsoidal metres (geographic)."""
        if self._is_geographic():
            try:
                return float(self._distance_area().measureLine(ref, pt))
            except Exception:
                pass
        return math.hypot(pt.x() - ref.x(), pt.y() - ref.y())

    def _project_point(self, ref: QgsPointXY, dist: float, ang_deg: float) -> QgsPointXY:
        """Point at ``dist`` (display units) and map angle ``ang_deg`` from ``ref``."""
        ux, uy = math.cos(math.radians(ang_deg)), math.sin(math.radians(ang_deg))
        d_map = dist
        if self._is_geographic():
            d_map = dist / max(self._metres_per_map_unit(ref, ux, uy), 1e-12)
        return QgsPointXY(ref.x() + ux * d_map, ref.y() + uy * d_map)

    def _update_dynamic_input(self, event, pt: QgsPointXY, cmd):
        dyn = self._dyn_widget()
        if dyn is None:
            self._hide_dynamic_input()
            return
        if cmd is None:
            if dyn.isVisible() or (hasattr(dyn, "has_input") and dyn.has_input()):
                self._hide_dynamic_input()
            return
        prompt = ""
        try:
            prompt = cmd.get_prompt() or ""
        except Exception:
            pass
        if prompt != self._dyn_last_prompt:
            # New prompt (command advanced): typed / locked values no longer apply
            if self._dyn_last_prompt is not None and hasattr(dyn, "reset_input"):
                dyn.reset_input()
            self._dyn_last_prompt = prompt
        options = []
        try:
            options = list(cmd.get_options() or [])
        except Exception:
            pass
        geo = self._is_geographic()
        ref = self._get_command_reference_point()
        if ref is not None:
            dist = self._display_distance(ref, pt)
            ang = math.degrees(math.atan2(pt.y() - ref.y(), pt.x() - ref.x())) % 360.0
            self._dyn_live = (dist, ang)
            val1 = f"{dist:.2f} m" if geo else f"{dist:.3f}"
            val2 = f"{ang:.1f}°"
            mode = "polar"
        else:
            self._dyn_live = (pt.x(), pt.y())
            dec = 6 if geo else 3
            val1, val2, mode = f"{pt.x():.{dec}f}", f"{pt.y():.{dec}f}", "cartesian"
        try:
            pos = event.pos() if hasattr(event, "pos") else event.position().toPoint()
        except Exception:
            pos = self._last_event_pos
        has_opts = bool(options) or ("[" in prompt and "]" in prompt)
        if hasattr(dyn, "show_dynamic"):
            dyn.show_dynamic(pos, prompt, val1, val2, mode=mode, has_options=has_opts)
        else:
            dyn.show_at(pos, prompt, f"{val1}  ∠ {val2}" if mode == "polar" else f"{val1} , {val2}")

    def _refresh_after_dyn_edit(self):
        """Re-evaluate the constrained cursor point after a DYN edit (lock / type)."""
        if self._last_cursor_pt is None or self._last_event_pos is None:
            return
        cmd = self._active_command()
        pt = self._resolve_snapped_point(self._last_cursor_pt)
        if cmd is not None:
            try:
                cmd.handle_mouse_move(pt)
            except Exception:
                pass

        class _Ev:
            def __init__(self, p):
                self._p = p

            def pos(self):
                return self._p
        self._update_dynamic_input(_Ev(self._last_event_pos), pt, cmd)

    def _apply_dyn_locks(self, pt: QgsPointXY) -> QgsPointXY:
        """Constrain the cursor point with typed / locked Dynamic Input values."""
        dyn = self._dyn_widget()
        if dyn is None or not hasattr(dyn, "locked_values") or not dyn.has_input():
            return pt
        if self._active_command() is None:
            return pt
        v1, v2 = dyn.locked_values()
        if v1 is None and v2 is None:
            return pt
        ref = self._get_command_reference_point()
        if ref is None:
            return QgsPointXY(v1 if v1 is not None else pt.x(), v2 if v2 is not None else pt.y())
        dx, dy = pt.x() - ref.x(), pt.y() - ref.y()
        ang = math.degrees(math.atan2(dy, dx)) if (dx or dy) else 0.0
        if v2 is not None:
            ang = v2
        if v1 is not None:
            dist = v1
        else:
            ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
            proj = max(0.0, dx * ux + dy * uy)
            return QgsPointXY(ref.x() + ux * proj, ref.y() + uy * proj)
        return self._project_point(ref, dist, ang)

    def _polar_commit_builder(self, dist: float, ang: float) -> str:
        """Command-line text for a DYN distance/angle; absolute X,Y on a geographic CRS (metres typed)."""
        if not self._is_geographic():
            return ""
        ref = self._get_command_reference_point()
        if ref is None:
            return ""
        p = self._project_point(ref, dist, ang)
        return f"{p.x():.9f},{p.y():.9f}"

    def _submit_text(self, text: str):
        """Same path as the command line: floating CLI submit (echo + signal) or plugin router."""
        win = self.parent_window
        cli = getattr(win, "floating_cli", None) if win is not None else None
        if cli is not None and not is_deleted(cli) and hasattr(cli, "_submit"):
            cli._submit(text, echo=True)
        elif hasattr(self.plugin, "handle_command_line_input"):
            self.plugin.handle_command_line_input(text)

    def _commit_dynamic_input(self) -> bool:
        dyn = self._dyn_widget()
        if dyn is None or not hasattr(dyn, "commit_text") or not dyn.has_input():
            return False
        live1, live2 = self._dyn_live
        text = dyn.commit_text(live1, live2, polar_builder=self._polar_commit_builder)
        dyn.reset_input()
        self._submit_text(text)
        self._after_command_input()
        return True

    def _after_command_input(self):
        """Sync the relative-coordinate reference after a pick / input."""
        win = self.parent_window
        sb = getattr(win, "cad_status_bar", None) if win is not None else None
        if sb is not None and hasattr(sb, "set_coordinate_reference"):
            ref = self._get_command_reference_point()
            if ref is not None:
                sb.set_coordinate_reference(ref.x(), ref.y())
            else:
                sb.set_coordinate_reference(None, None)

    # ------------------------------------------------------------------
    # Snapping
    # ------------------------------------------------------------------
    @staticmethod
    def _match_kind(match) -> str:
        try:
            m_type = match.type()
        except Exception:
            return "endpoint"
        for name, kind in _MATCH_KINDS:
            member = getattr(QgsPointLocator.Type, name, None)
            if member is None:
                member = getattr(QgsPointLocator, name, None)
            if member is not None and m_type == member:
                if name == "Vertex":
                    try:
                        if match.layer() is None:
                            return "intersection"
                    except Exception:
                        pass
                return kind
        return "endpoint"

    def _resolve_snapped_point(self, raw_pt: QgsPointXY) -> QgsPointXY:
        """Evaluate snapping (project config), grid snap, Ortho/Polar and DYN locks."""
        osnap_enabled = True
        if self.parent_window is not None and hasattr(self.parent_window, "mode_osnap"):
            osnap_enabled = self.parent_window.mode_osnap

        ov = self._overlay()
        marker = self.snap_marker
        if osnap_enabled:
            su = self.canvas.snappingUtils()
            if su:
                match = su.snapToMap(raw_pt)
                if match.isValid():
                    snapped = match.point()
                    kind = self._match_kind(match)
                    self._last_snap_kind = kind
                    if ov is not None:
                        if marker is not None:
                            marker.hide()
                        try:
                            ov.set_snap_marker(QPointF(self.toCanvasCoordinates(snapped)), kind, osnap_label(kind))
                        except Exception:
                            pass
                    elif marker is not None:
                        icon = {
                            "nearest": QgsVertexMarker.ICON_X, "area": QgsVertexMarker.ICON_CIRCLE,
                            "center": QgsVertexMarker.ICON_CIRCLE, "intersection": QgsVertexMarker.ICON_X,
                        }.get(kind, QgsVertexMarker.ICON_BOX)
                        marker.setIconType(icon)
                        marker.setCenter(snapped)
                        marker.show()
                    self._last_snapped_pt = snapped
                    return self._apply_dyn_locks(snapped)

        if marker is not None:
            marker.hide()
        if ov is not None:
            ov.clear_snap_marker()
        self._last_snapped_pt = None
        self._last_snap_kind = ""
        if self.parent_window is not None and getattr(self.parent_window, "mode_snap", False):
            step = getattr(self.parent_window, "grid_snap_step", 1.0) or 1.0
            raw_pt = QgsPointXY(round(raw_pt.x() / step) * step, round(raw_pt.y() / step) * step)
        return self._apply_dyn_locks(self._apply_ortho_polar(raw_pt))

    def _apply_ortho_polar(self, pt: QgsPointXY) -> QgsPointXY:
        """Apply Ortho, Polar or IsoDraft constraint relative to the command's last point."""
        ref_pt = self._get_command_reference_point()
        if not ref_pt:
            return pt
        win = self.parent_window
        is_ortho = getattr(win, "mode_ortho", False) if win else False
        is_polar = getattr(win, "mode_polar", False) if win else False
        is_iso = getattr(win, "mode_isodraft", False) if win else False
        dx = pt.x() - ref_pt.x()
        dy = pt.y() - ref_pt.y()
        if is_iso:
            dist = math.hypot(dx, dy)
            if dist > 1e-12:
                angle_deg = math.degrees(math.atan2(dy, dx)) % 360.0
                iso_angles = (30.0, 90.0, 150.0, 210.0, 270.0, 330.0)
                snapped_angle = min(iso_angles, key=lambda a: min(abs(angle_deg - a), 360.0 - abs(angle_deg - a)))
                rad = math.radians(snapped_angle)
                return QgsPointXY(ref_pt.x() + dist * math.cos(rad), ref_pt.y() + dist * math.sin(rad))
        if is_ortho:
            if abs(dx) >= abs(dy):
                return QgsPointXY(pt.x(), ref_pt.y())
            return QgsPointXY(ref_pt.x(), pt.y())
        if is_polar:
            dist = math.hypot(dx, dy)
            if dist > 1e-12:
                angle_deg = math.degrees(math.atan2(dy, dx)) % 360.0
                step = float(getattr(win, "polar_angle_step", 15.0) or 15.0)
                snapped_angle = round(angle_deg / step) * step
                rad = math.radians(snapped_angle)
                return QgsPointXY(ref_pt.x() + dist * math.cos(rad), ref_pt.y() + dist * math.sin(rad))
        return pt

    def _get_command_reference_point(self) -> Optional[QgsPointXY]:
        """Anchor/reference point of the running command (last picked point)."""
        cmd = self._active_command()
        if not cmd:
            return None
        pts = getattr(cmd, "points", None)
        if isinstance(pts, list) and pts:
            last = pts[-1]
            if isinstance(last, QgsPointXY):
                return last
        for attr in ("p_elbow", "p_arrow", "p1", "pos", "center", "base_point", "base_pt", "first_corner", "last_point"):
            val = getattr(cmd, attr, None)
            if isinstance(val, QgsPointXY):
                return val
        return None

    # ------------------------------------------------------------------
    # Grips (selected features of the active layer)
    # ------------------------------------------------------------------
    def _on_selection_changed(self, *args):
        self._grips_dirty = True
        self._cancel_grip_stretch()
        if self._is_current_tool():
            self._refresh_grips()

    def _on_extent_changed(self, *args):
        if self._grip_items and self._is_current_tool():
            self._push_grips_to_overlay()

    def _rebuild_grip_items(self):
        from qgis.core import QgsVectorLayer, QgsCoordinateTransform, QgsProject, QgsFeatureRequest
        self._grip_items = []
        self._grips_dirty = False
        layer = self.canvas.currentLayer() if self.canvas is not None else None
        if not isinstance(layer, QgsVectorLayer):
            return
        n_sel = layer.selectedFeatureCount()
        if n_sel <= 0 or n_sel > _MAX_GRIP_FEATURES:
            return
        dest = self._canvas_crs()
        xform = None
        try:
            if dest is not None and dest.isValid() and layer.crs().isValid() and layer.crs() != dest:
                xform = QgsCoordinateTransform(layer.crs(), dest, QgsProject.instance())
        except Exception:
            xform = None
        request = QgsFeatureRequest().setFilterFids(list(layer.selectedFeatureIds()))
        try:
            request.setNoAttributes()
        except Exception:
            pass
        items = []
        for feat in layer.getFeatures(request):
            geom = feat.geometry()
            if geom is None or geom.isNull():
                continue
            if xform is not None:
                try:
                    geom.transform(xform)
                except Exception:
                    continue
            seen = {}
            prev = None  # (item index, part, ring, QgsPointXY)
            for nr, v in enumerate(geom.vertices()):
                mp = QgsPointXY(v.x(), v.y())
                part = ring = 0
                try:
                    ok, vid = geom.vertexIdFromVertexNr(nr)
                    if ok:
                        part, ring = vid.part, vid.ring
                except Exception:
                    pass
                key = (round(mp.x(), 12), round(mp.y(), 12))
                if key in seen:
                    idx = seen[key]
                    items[idx]["vidx"].append(nr)
                else:
                    idx = len(items)
                    seen[key] = idx
                    items.append({"map": mp, "kind": "vertex", "fid": feat.id(), "vidx": [nr], "layer": layer, "nbrs": []})
                if prev is not None and prev[1] == part and prev[2] == ring and prev[0] != idx:
                    a, b = items[prev[0]], items[idx]
                    a["nbrs"].append(b["map"])
                    b["nbrs"].append(a["map"])
                    mid = QgsPointXY((a["map"].x() + mp.x()) / 2.0, (a["map"].y() + mp.y()) / 2.0)
                    items.append({"map": mid, "kind": "midpoint", "fid": feat.id(),
                                  "vidx": [a["vidx"][0], nr], "ends": [a["map"], mp],
                                  "layer": layer, "nbrs": [a["map"], mp]})
                prev = (idx, part, ring, mp)
                if len(items) >= _MAX_GRIPS:
                    break
            if len(items) >= _MAX_GRIPS:
                break
        self._grip_items = items

    def _push_grips_to_overlay(self):
        ov = self._overlay()
        if ov is None:
            return
        if not self._grip_items:
            ov.clear_grips()
            return
        grips = []
        for i, it in enumerate(self._grip_items):
            px = self.toCanvasCoordinates(it["map"])
            state = "hot" if i == self._hot_grip else ("warm" if i == self._warm_grip else "cold")
            grips.append({"pos": QPointF(px), "kind": it["kind"], "state": state})
        ov.set_grips(grips)

    def _refresh_grips(self):
        if self._active_command() is not None:
            return
        if self._grips_dirty:
            self._warm_grip = -1
            self._hot_grip = -1
            self._rebuild_grip_items()
        self._push_grips_to_overlay()

    def _update_warm_grip(self, pos):
        ov = self._overlay()
        if ov is None:
            return
        grips = ov.grips()
        best, best_d = -1, _GRIP_HIT_PX
        x, y = float(pos.x()), float(pos.y())
        for i, g in enumerate(grips):
            gp = g.get("pos")
            d = max(abs(gp.x() - x), abs(gp.y() - y))
            if d <= best_d:
                best, best_d = i, d
        if best != self._warm_grip:
            if 0 <= self._warm_grip < len(grips):
                ov.set_grip_state(self._warm_grip, "cold")
            if best >= 0:
                ov.set_grip_state(best, "warm")
            self._warm_grip = best

    def _start_grip_stretch(self, index: int, pos):
        if not (0 <= index < len(self._grip_items)):
            return
        self._hot_grip = index
        ov = self._overlay()
        if ov is not None:
            ov.set_grip_state(index, "hot")
            nbrs = [QPointF(self.toCanvasCoordinates(p)) for p in self._grip_items[index]["nbrs"]]
            ov.set_grip_stretch_preview(nbrs, QPointF(pos))
        win = self.parent_window
        if win is not None and hasattr(win, "floating_cli"):
            win.floating_cli.append_log(tr("** ÉTIRER ** Spécifiez le point d'étirement (Échap pour annuler)"))

    def _update_grip_stretch(self, pt: QgsPointXY):
        ov = self._overlay()
        if ov is None or not (0 <= self._hot_grip < len(self._grip_items)):
            return
        it = self._grip_items[self._hot_grip]
        target = QPointF(self.toCanvasCoordinates(pt))
        if it["kind"] == "midpoint":
            dx, dy = pt.x() - it["map"].x(), pt.y() - it["map"].y()
            ends = [QPointF(self.toCanvasCoordinates(QgsPointXY(e.x() + dx, e.y() + dy))) for e in it["ends"]]
            ov.set_grip_stretch_preview(ends, target)
        else:
            ov.set_grip_stretch_preview([QPointF(self.toCanvasCoordinates(p)) for p in it["nbrs"]], target)

    def _cancel_grip_stretch(self):
        if self._hot_grip < 0:
            return
        ov = self._overlay()
        if ov is not None:
            ov.clear_grip_stretch_preview()
            ov.set_grip_state(self._hot_grip, "cold")
        self._hot_grip = -1

    def _apply_grip_stretch(self, pt: QgsPointXY):
        """Move the hot grip's vertex (or segment for a midpoint grip) to ``pt`` in the layer CRS."""
        idx = self._hot_grip
        self._cancel_grip_stretch()
        if not (0 <= idx < len(self._grip_items)):
            return
        it = self._grip_items[idx]
        layer = it.get("layer")
        if layer is None or is_deleted(layer):
            return
        if not layer.isEditable() and not layer.startEditing():
            return
        ms = self.canvas.mapSettings()
        moves = []
        if it["kind"] == "midpoint":
            dx, dy = pt.x() - it["map"].x(), pt.y() - it["map"].y()
            for vnr, end in zip(it["vidx"], it["ends"]):
                moves.append((vnr, QgsPointXY(end.x() + dx, end.y() + dy)))
        else:
            moves = [(vnr, pt) for vnr in it["vidx"]]
        layer.beginEditCommand(tr("Étirer la poignée"))
        ok = True
        for vnr, map_pt in moves:
            lp = ms.mapToLayerCoordinates(layer, map_pt)
            ok = layer.moveVertex(lp.x(), lp.y(), it["fid"], vnr) and ok
        if ok:
            layer.endEditCommand()
        else:
            layer.destroyEditCommand()
        layer.triggerRepaint()
        self._grips_dirty = True
        self._refresh_grips()

    # ------------------------------------------------------------------
    # Keyboard
    # ------------------------------------------------------------------
    def keyPressEvent(self, event):
        key = event.key()
        win = self.parent_window
        cmd = self._active_command()
        dyn = self._dyn_widget() if cmd is not None else None

        if key == _key("Key_Escape"):
            if self._hot_grip >= 0:
                self._cancel_grip_stretch()
                event.accept()
                return
            if cmd is not None:
                if dyn is not None and hasattr(dyn, "reset_input"):
                    dyn.reset_input()
                if hasattr(self.plugin, "cancel_active_command"):
                    self.plugin.cancel_active_command()
                else:
                    self.plugin.active_command.cancel()
                if self.snap_marker is not None:
                    self.snap_marker.hide()
                ov = self._overlay()
                if ov is not None:
                    ov.clear_tracking_guide()
                self._hide_dynamic_input()
                event.accept()
                return
            layer = self.canvas.currentLayer() if self.canvas is not None else None
            if self._grip_items and layer is not None and hasattr(layer, "removeSelection"):
                layer.removeSelection()
                event.accept()
                return
            event.ignore()
            return

        toggles = {
            "Key_F3": "_toggle_osnap", "Key_F7": "_toggle_grid", "Key_F8": "_toggle_ortho",
            "Key_F9": "_toggle_snap", "Key_F10": "_toggle_polar", "Key_F12": "_toggle_dyn",
        }
        if win is not None:
            for kname, meth in toggles.items():
                if key == _key(kname) and hasattr(win, meth):
                    getattr(win, meth)()
                    if kname == "Key_F7":
                        ov = self._overlay()
                        if ov is not None:
                            ov.update()
                    event.accept()
                    return

        # Dynamic Input editing
        if dyn is not None and hasattr(dyn, "type_text"):
            if key in (_key("Key_Tab"), _key("Key_Backtab")):
                dyn.cycle_field(backwards=(key == _key("Key_Backtab")))
                self._refresh_after_dyn_edit()
                event.accept()
                return
            if key == _key("Key_Backspace") and dyn.has_input():
                dyn.backspace()
                self._refresh_after_dyn_edit()
                event.accept()
                return
            if key in (_key("Key_Return"), _key("Key_Enter"), _key("Key_Space")) and dyn.has_input():
                self._commit_dynamic_input()
                event.accept()
                return

        if key in (_key("Key_Return"), _key("Key_Enter"), _key("Key_Space")) and cmd is not None:
            self.plugin.handle_command_line_input("")
            self._after_command_input()
            event.accept()
            return

        text = event.text() if hasattr(event, "text") else ""
        mods = event.modifiers()
        no_mod = mods in (qenum(Qt, "KeyboardModifier", "NoModifier"), qenum(Qt, "KeyboardModifier", "ShiftModifier"))
        if text and text.isprintable() and not text.isspace() and no_mod:
            if dyn is not None and hasattr(dyn, "type_text"):
                sep = "," if getattr(dyn, "mode", "polar") == "cartesian" else "<"
                if text == sep and dyn.is_typing():
                    dyn.cycle_field()
                else:
                    dyn.type_text(text)
                self._refresh_after_dyn_edit()
                event.accept()
                return
            cli = getattr(win, "floating_cli", None) if win is not None else None
            if cli is not None:
                if not cli.isVisible() and hasattr(win, "_toggle_cli_dock"):
                    win._toggle_cli_dock()
                cli.insert_text(text)
                event.accept()
                return
            dock = getattr(self.plugin, "command_dock", None)
            if dock is not None and dock.isVisible():
                dock.input_line.setFocus()
                dock.input_line.insert(text)
                event.accept()
                return

        event.ignore()
