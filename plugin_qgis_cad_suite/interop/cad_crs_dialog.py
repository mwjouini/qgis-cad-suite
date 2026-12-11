# -*- coding: utf-8 -*-
"""
AutoCAD-styled intelligent CRS configuration dialog for CAD drawings (DWG/DXF).
Supports:
- Automatic coordinate analysis & CRS heuristic detection with confidence score.
- Manual override of the source CRS if the automatic detection is incorrect.
- Full EPSG projection search via QgsProjectionSelectionWidget.
- Choice between keeping native coordinates or reprojecting/converting.
- Choice between memory layers and persistent GeoPackage (.gpkg) storage.
"""

import os
from typing import Optional

from qgis.core import (
    QgsProject,
    QgsCoordinateReferenceSystem,
    Qgis,
    QgsMessageLog,
)
from qgis.gui import QgsProjectionSelectionWidget

from ..compat import (
    QDialog,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QGroupBox,
    QRadioButton,
    QCheckBox,
    QPushButton,
    QButtonGroup,
    QComboBox,
    QLineEdit,
    QFileDialog,
)


class CadCrsImportDialog(QDialog):
    """
    Intelligent CRS configuration and confirmation dialog for CAD drawings (DWG/DXF).
    """

    def __init__(self, file_path: str, project_crs: Optional[QgsCoordinateReferenceSystem] = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Système de Coordonnées (SCR) — Analyse & Importation CAO")
        self.setMinimumWidth(680)
        self.file_path = file_path
        self.project_crs = project_crs if (project_crs and project_crs.isValid()) else QgsProject.instance().crs()
        if not self.project_crs or not self.project_crs.isValid():
            self.project_crs = QgsCoordinateReferenceSystem("EPSG:2154")

        # Run intelligent heuristic detection
        from .cad_import_export import CadInteropManager
        try:
            # georeferencing stored in the drawing (XRECORD / GEODATA / .prj) first, heuristics otherwise
            self.detection = CadInteropManager.detect_drawing_georef(file_path)
        except Exception as e:  # never block the import dialog on a detection failure
            QgsMessageLog.logMessage(f"Détection SCR impossible : {e}", CadInteropManager.LOG_TAG, Qgis.Warning)
            self.detection = {"crs": self.project_crs, "confidence": 0, "reason": f"Détection impossible : {e}"}
        if file_path.lower().endswith(".dwg") and not self.detection.get("converted_dxf_path"):
            # DWG could not be converted (ODA missing...): tell the user now, not after import
            self.detection["reason"] = (
                f"{CadInteropManager.last_error or 'Conversion DWG impossible.'} "
                f"Le SCR n'a pas pu être analysé."
            )
            self.detection["confidence"] = 0
        self.is_local = bool(self.detection.get("is_local"))
        det = self.detection.get("crs")
        self.detected_crs = det if (det is not None and det.isValid()) else self.project_crs

        self._setup_ui()

    def _setup_ui(self):
        self.setStyleSheet("""
            QDialog {
                background-color: #212121;
                color: #e0e0e0;
                font-family: 'Segoe UI', sans-serif;
            }
            QLabel {
                color: #e0e0e0;
            }
            QGroupBox {
                border: 1px solid #383838;
                border-radius: 4px;
                margin-top: 14px;
                padding-top: 14px;
                color: #007acc;
                font-weight: bold;
                font-size: 9pt;
            }
            QRadioButton {
                color: #cccccc;
                font-size: 9pt;
                padding: 3px;
            }
            QRadioButton:checked {
                color: #007acc;
                font-weight: bold;
            }
            QCheckBox {
                color: #999999;
                font-size: 8.5pt;
                padding: 3px;
            }
            QComboBox, QLineEdit {
                background-color: #262626;
                color: #ffffff;
                border: 1px solid #383838;
                border-radius: 3px;
                padding: 4px 8px;
                font-size: 8.5pt;
            }
            QComboBox:hover, QLineEdit:hover {
                border-color: #007acc;
            }
            QPushButton {
                background-color: #2b2b2b;
                color: #cccccc;
                border: 1px solid #383838;
                border-radius: 3px;
                padding: 6px 16px;
                font-size: 9pt;
            }
            QPushButton:hover {
                background-color: #383838;
                border-color: #007acc;
                color: #ffffff;
            }
            QPushButton#PrimaryButton {
                background-color: #0e639c;
                color: #ffffff;
                font-weight: bold;
                border: 1px solid #1177bb;
            }
            QPushButton#PrimaryButton:hover {
                background-color: #1177bb;
                border-color: #007acc;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        base_name = os.path.basename(self.file_path)
        ext = os.path.splitext(base_name)[1].upper()
        size_kb = os.path.getsize(self.file_path) / 1024 if os.path.exists(self.file_path) else 0

        # -------------------------------------------------------------
        # Header Info Banner (Detected Metrics)
        # -------------------------------------------------------------
        header_widget = QWidget(self)
        header_widget.setStyleSheet("background-color: #2b2b2b; border: 1px solid #383838; border-radius: 4px;")
        h_layout = QVBoxLayout(header_widget)
        h_layout.setContentsMargins(12, 10, 12, 10)
        h_layout.setSpacing(4)

        lbl_title = QLabel(f"<b>📄 Fichier CAO :</b> {base_name} <span style='color:#858585;'>({ext}, {size_kb:.1f} Ko)</span>", header_widget)
        lbl_title.setStyleSheet("font-size: 10pt; color: #007acc;")
        h_layout.addWidget(lbl_title)

        conf = self.detection.get("confidence", 50)
        badge_color = "#238636" if conf >= 90 else ("#d29922" if conf >= 70 else ("#858585" if conf >= 50 else "#da3633"))
        det_name = self.detected_crs.description()
        det_auth = self.detected_crs.authid()

        lbl_detection = QLabel(
            f"<b>🎯 Détection Automatique du SCR :</b> <span style='color:#ffffff; font-size:10pt;'>{det_name} ({det_auth})</span> "
            f"<span style='background-color:{badge_color}; color:#ffffff; padding:2px 6px; border-radius:10px; font-size:8pt; font-weight:bold;'>Fiabilité {conf}%</span>",
            header_widget
        )
        h_layout.addWidget(lbl_detection)

        reason = self.detection.get("reason", "")
        lbl_reason = QLabel(f"💡 <i>{reason}</i>", header_widget)
        lbl_reason.setWordWrap(True)
        lbl_reason.setStyleSheet("color: #858585; font-size: 8.5pt;")
        h_layout.addWidget(lbl_reason)

        extent = self.detection.get("extent")
        if extent and not extent.isEmpty():
            lbl_coords = QLabel(
                f"📐 <b>Emprise métrique :</b> X: [{extent.xMinimum():,.1f} m → {extent.xMaximum():,.1f} m] | "
                f"Y: [{extent.yMinimum():,.1f} m → {extent.yMaximum():,.1f} m]",
                header_widget
            )
            lbl_coords.setStyleSheet("color: #3794ff; font-size: 8pt; font-family: 'Consolas', monospace;")
            h_layout.addWidget(lbl_coords)

        layout.addWidget(header_widget)

        # -------------------------------------------------------------
        # Section 1: Source CRS Selection & Manual Override
        # -------------------------------------------------------------
        grp_source = QGroupBox("1. Système de Coordonnées Source (Origine du dessin CAO)", self)
        src_layout = QVBoxLayout(grp_source)
        src_layout.setSpacing(6)
        src_layout.setContentsMargins(12, 14, 12, 10)

        self.btn_group_source = QButtonGroup(self)

        # 1A. Use automatically detected CRS
        self.radio_use_detected = QRadioButton(
            f"Utiliser le SCR détecté automatiquement : {det_auth} - {det_name}",
            grp_source
        )
        self.radio_use_detected.setChecked(True)
        self.btn_group_source.addButton(self.radio_use_detected, 1)
        src_layout.addWidget(self.radio_use_detected)

        # 1B. Manual override if detected is not correct
        self.radio_override_source = QRadioButton(
            "Le SCR détecté est incorrect — Définir manuellement le SCR source du fichier :",
            grp_source
        )
        self.btn_group_source.addButton(self.radio_override_source, 2)
        src_layout.addWidget(self.radio_override_source)

        # Manual selector container
        self.manual_src_container = QWidget(grp_source)
        self.manual_src_container.setStyleSheet("margin-left: 20px;")
        m_layout = QVBoxLayout(self.manual_src_container)
        m_layout.setContentsMargins(0, 2, 0, 4)
        m_layout.setSpacing(6)

        # Quick preset dropdown
        row_preset = QHBoxLayout()
        row_preset.addWidget(QLabel("Systèmes fréquents :", self.manual_src_container))
        self.combo_presets = QComboBox(self.manual_src_container)
        self.presets = [
            ("RGF93 v1 / Lambert-93", "EPSG:2154"),
            ("RGF93 v1 / CC42 (Corse-du-Sud)", "EPSG:3942"),
            ("RGF93 v1 / CC43 (Haute-Corse)", "EPSG:3943"),
            ("RGF93 v1 / CC44 (Occitanie / Provence)", "EPSG:3944"),
            ("RGF93 v1 / CC45 (Sud-Centre / Aquitaine)", "EPSG:3945"),
            ("RGF93 v1 / CC46 (Centre / Rhône-Alpes)", "EPSG:3946"),
            ("RGF93 v1 / CC47 (Grand-Ouest / Bretagne)", "EPSG:3947"),
            ("RGF93 v1 / CC48 (Île-de-France / Normandie)", "EPSG:3948"),
            ("RGF93 v1 / CC49 (Oise / Hauts-de-France)", "EPSG:3949"),
            ("RGF93 v1 / CC50 (Nord / Pas-de-Calais)", "EPSG:3950"),
            ("NTF / Lambert II étendu (Ancien cadastre)", "EPSG:27572"),
            ("WGS 84 (GPS / Géographique)", "EPSG:4326"),
            ("WGS 84 / Pseudo-Mercator (Web)", "EPSG:3857"),
            ("Autre projection personnalisée...", "CUSTOM"),
        ]
        for label, epsg in self.presets:
            self.combo_presets.addItem(f"{label} [{epsg}]" if epsg != "CUSTOM" else label, epsg)
        det_auth = self.detected_crs.authid() if self.detected_crs else ""
        for i, (_, p_epsg) in enumerate(self.presets):
            if p_epsg == det_auth:
                self.combo_presets.setCurrentIndex(i)
                break
        self.combo_presets.currentIndexChanged.connect(self._on_preset_changed)
        row_preset.addWidget(self.combo_presets, 1)
        m_layout.addLayout(row_preset)

        # Full QGIS CRS Search Widget
        self.source_crs_widget = QgsProjectionSelectionWidget(self.manual_src_container)
        self.source_crs_widget.setCrs(self.detected_crs)
        m_layout.addWidget(self.source_crs_widget)

        src_layout.addWidget(self.manual_src_container)
        self.manual_src_container.setEnabled(False)
        self.radio_override_source.toggled.connect(self.manual_src_container.setEnabled)

        if self.is_local or conf < 50:
            # Local / unknown coordinates: do not pre-validate a guessed CRS, force an explicit choice.
            lbl_warn = QLabel(
                "⚠ Coordonnées locales ou non géoréférencées : aucun SCR ne correspond de façon fiable. "
                "Choisissez explicitement le SCR source (le dessin ne sera pas placé correctement sinon).",
                grp_source,
            )
            lbl_warn.setWordWrap(True)
            lbl_warn.setStyleSheet("color: #f0883e; font-size: 8.5pt;")
            src_layout.addWidget(lbl_warn)
            self.radio_override_source.setChecked(True)
            self.manual_src_container.setEnabled(True)

        layout.addWidget(grp_source)

        # -------------------------------------------------------------
        # Section 2: Integration & Reprojection Mode
        # -------------------------------------------------------------
        grp_mode = QGroupBox("2. Mode d'Intégration & Reprojection Géométrique", self)
        mode_layout = QVBoxLayout(grp_mode)
        mode_layout.setSpacing(6)
        mode_layout.setContentsMargins(12, 14, 12, 10)

        self.btn_group_mode = QButtonGroup(self)

        # 2A. Keep native coordinates
        self.radio_keep = QRadioButton(
            "Conserver les coordonnées d'origine sans déformation (Recommandé en CAO)",
            grp_mode
        )
        self.radio_keep.setChecked(True)
        self.btn_group_mode.addButton(self.radio_keep, 1)
        mode_layout.addWidget(self.radio_keep)

        self.chk_update_project = QCheckBox(
            "Harmoniser automatiquement le SCR du projet QGIS sur ce système",
            grp_mode
        )
        self.chk_update_project.setChecked(True)
        self.chk_update_project.setStyleSheet("margin-left: 20px; color: #007acc;")
        mode_layout.addWidget(self.chk_update_project)

        # 2B. Convert / Reproject
        self.radio_convert = QRadioButton(
            "Convertir et Reprojeter géométriquement vers un autre système :",
            grp_mode
        )
        self.btn_group_mode.addButton(self.radio_convert, 2)
        mode_layout.addWidget(self.radio_convert)

        self.convert_container = QWidget(grp_mode)
        self.convert_container.setStyleSheet("margin-left: 20px;")
        c_layout = QVBoxLayout(self.convert_container)
        c_layout.setContentsMargins(0, 2, 0, 4)
        c_layout.setSpacing(4)

        self.btn_group_target = QButtonGroup(self.convert_container)
        proj_text = f"SCR du projet actuel : {self.project_crs.description()} ({self.project_crs.authid()})"
        self.radio_target_proj = QRadioButton(proj_text, self.convert_container)
        self.radio_target_proj.setChecked(True)
        self.btn_group_target.addButton(self.radio_target_proj, 1)
        c_layout.addWidget(self.radio_target_proj)

        self.radio_target_l93 = QRadioButton("RGF93 v1 / Lambert-93 (EPSG:2154) - Référence nationale", self.convert_container)
        self.btn_group_target.addButton(self.radio_target_l93, 2)
        c_layout.addWidget(self.radio_target_l93)

        self.radio_target_custom = QRadioButton("Choisir un autre SCR cible...", self.convert_container)
        self.btn_group_target.addButton(self.radio_target_custom, 3)
        c_layout.addWidget(self.radio_target_custom)

        self.target_crs_widget = QgsProjectionSelectionWidget(self.convert_container)
        self.target_crs_widget.setCrs(self.project_crs)
        self.target_crs_widget.setEnabled(False)
        c_layout.addWidget(self.target_crs_widget)

        self.radio_target_custom.toggled.connect(self.target_crs_widget.setEnabled)
        mode_layout.addWidget(self.convert_container)

        self.convert_container.setEnabled(False)
        self.radio_convert.toggled.connect(self.convert_container.setEnabled)

        layout.addWidget(grp_mode)

        # -------------------------------------------------------------
        # Section 3: Storage & GIS Data Format
        # -------------------------------------------------------------
        grp_storage = QGroupBox("3. Format de Stockage & Intégration SIG", self)
        stor_layout = QVBoxLayout(grp_storage)
        stor_layout.setSpacing(6)
        stor_layout.setContentsMargins(12, 14, 12, 10)

        self.btn_group_storage = QButtonGroup(self)

        self.radio_store_memory = QRadioButton(
            "Calques en mémoire (rapide, idéal pour consultation et dessin interactif)",
            grp_storage
        )
        self.radio_store_memory.setChecked(True)
        self.btn_group_storage.addButton(self.radio_store_memory, 1)
        stor_layout.addWidget(self.radio_store_memory)

        self.radio_store_gpkg = QRadioButton(
            "Convertir directement en base GeoPackage SIG (.gpkg) persistante",
            grp_storage
        )
        self.btn_group_storage.addButton(self.radio_store_gpkg, 2)
        stor_layout.addWidget(self.radio_store_gpkg)

        # GeoPackage path selector
        self.gpkg_container = QWidget(grp_storage)
        self.gpkg_container.setStyleSheet("margin-left: 20px;")
        g_layout = QHBoxLayout(self.gpkg_container)
        g_layout.setContentsMargins(0, 2, 0, 2)
        g_layout.setSpacing(6)

        default_gpkg = os.path.splitext(self.file_path)[0] + ".gpkg"
        self.txt_gpkg_path = QLineEdit(default_gpkg, self.gpkg_container)
        g_layout.addWidget(self.txt_gpkg_path, 1)

        btn_browse_gpkg = QPushButton("Parcourir...", self.gpkg_container)
        btn_browse_gpkg.clicked.connect(self._browse_gpkg)
        g_layout.addWidget(btn_browse_gpkg)

        stor_layout.addWidget(self.gpkg_container)
        self.gpkg_container.setEnabled(False)
        self.radio_store_gpkg.toggled.connect(self.gpkg_container.setEnabled)

        layout.addWidget(grp_storage)

        # -------------------------------------------------------------
        # Dialog Action Buttons
        # -------------------------------------------------------------
        btn_layout = QHBoxLayout()
        btn_layout.addStretch(1)

        btn_cancel = QPushButton("Annuler", self)
        btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(btn_cancel)

        btn_ok = QPushButton("Importer le dessin CAO", self)
        btn_ok.setObjectName("PrimaryButton")
        btn_ok.clicked.connect(self.accept)
        btn_layout.addWidget(btn_ok)

        layout.addLayout(btn_layout)

    def _on_preset_changed(self, index: int):
        epsg = self.combo_presets.itemData(index)
        if epsg and epsg != "CUSTOM":
            crs = QgsCoordinateReferenceSystem(epsg)
            if crs.isValid():
                self.source_crs_widget.setCrs(crs)

    def _browse_gpkg(self):
        cur = self.txt_gpkg_path.text()
        path, _ = QFileDialog.getSaveFileName(self, "Choisir le fichier GeoPackage", cur, "Base GeoPackage (*.gpkg)")
        if path:
            if not path.lower().endswith(".gpkg"):
                path += ".gpkg"
            self.txt_gpkg_path.setText(path)

    # -------------------------------------------------------------
    # Public Accessors
    # -------------------------------------------------------------
    def is_conversion_mode(self) -> bool:
        """True if user explicitly wants to reproject coordinates."""
        return self.radio_convert.isChecked()

    def source_crs(self) -> QgsCoordinateReferenceSystem:
        """The true source CRS of the drawing (detected or manually chosen)."""
        if self.radio_use_detected.isChecked():
            return self.detected_crs
        else:
            return self.source_crs_widget.crs()

    def target_crs(self) -> QgsCoordinateReferenceSystem:
        """The target CRS (if conversion mode is enabled)."""
        if not self.is_conversion_mode():
            return self.source_crs()

        if self.radio_target_proj.isChecked():
            return self.project_crs
        elif self.radio_target_l93.isChecked():
            return QgsCoordinateReferenceSystem("EPSG:2154")
        else:
            return self.target_crs_widget.crs()

    def selected_crs(self) -> QgsCoordinateReferenceSystem:
        """Compatibility helper returning effective imported CRS."""
        return self.target_crs() if self.is_conversion_mode() else self.source_crs()

    def should_update_project(self) -> bool:
        return self.chk_update_project.isChecked()

    def is_gpkg_storage(self) -> bool:
        return self.radio_store_gpkg.isChecked()

    def output_gpkg_path(self) -> Optional[str]:
        if self.is_gpkg_storage():
            p = self.txt_gpkg_path.text().strip()
            return p if p else None
        return None
