# QGIS CAD Suite

**QGIS CAD Suite** est une extension full-CAD professionnelle pour QGIS, conçue par une équipe d'ingénieurs experts en AutoCAD, ArcGIS Pro et PyQGIS. Elle apporte une véritable expérience de dessin et d'édition assistée par ordinateur (CAO) au cœur de l'écosystème SIG QGIS.

---

## Points forts et Fonctionnalités

1. **Ligne de commande AutoCAD-like (`ui/command_line_dock.py`)** :
   - Console dockable en bas de fenêtre avec thème sombre inspiré des terminaux CAO classiques.
   - Saisie de coordonnées absolues (`X,Y`), relatives (`@dX,dY`) et polaires (`Dist<Angle`).
   - Historique des commandes avec navigation fléchée (Haut/Bas).
   - Boutons interactifs et cliquables pour les options de commandes (ex. `[Close]`, `[Undo]`, `[Radius]`, `[Diameter]`).
   - Raccourci d'activation global : **Ctrl+Alt+9** dans la fenêtre QGIS (Ctrl+9 y est réservé au panneau Ordre des couches) ; **Ctrl+9** dans CAD Studio, comme AutoCAD.

2. **Moteur géométrique CAD (`core/cadengine.py`)** :
   - Primitives de dessin : Lignes (`LINE` / `L`), Polylignes continues (`PLINE` / `PL`), Cercles (`CIRCLE` / `C`), Rectangles (`RECTANG`), Arcs 3 points.
   - Outils de modification CAO : Décaler (`OFFSET` / `O`), Raccorder/Congé (`FILLET` / `F`), Ajuster (`TRIM` / `TR`), Prolonger (`EXTEND` / `EX`), Rotation (`ROTATE` / `RO`), Échelle (`SCALE` / `SC`), Miroir (`MIRROR` / `MI`), Réseaux rectangulaires et polaires (`ARRAY`).

3. **Intégration native avec l'édition QGIS (`edit/transaction_manager.py`)** :
   - Utilisation stricte de la pile d'annulation native `QgsUndoStack` (`beginEditCommand` / `endEditCommand`).
   - Sécurité des données : pas de corruption de couches, traçabilité complète de chaque segment ou modification.
   - Auto-création de couche temporaire de dessin CAD si aucune couche éditable n'est active.

4. **Gestion des CRS et unités de dessin (`crs_units/crs_units.py`)** :
   - Pont transparent entre unités de dessin CAO (millimètres, centimètres, mètres, pieds, pouces) et coordonnées projetées cartographiques (Lambert-93, UTM, Web Mercator).
   - Décodage des codes `$INSUNITS` AutoCAD à l'import DWG/DXF pour éviter toute incohérence de surface ou d'échelle.

5. **Cotes, Hachures et Mise en page (`styles_layout/`)** :
   - Styles de cotation (`DIMLINEAR`, `DIMALIGNED`) avec lignes d'attache, flèches et textes orientés.
   - Motifs de hachures CAD (`ANSI31`, `ANSI37`, `SOLID`, `GRID`) traduits en symboles de remplissage QGIS.
   - Modèles de mise en page pour le gestionnaire d'impressions avec cartouche professionnel normalisé.

6. **Interopérabilité CAD↔GIS (`interop/cad_import_export.py`)** :
   - Importation DWG/DXF avec séparation automatique par géométrie et calques.
   - Exportation DXF native via `QgsDxfExport` préservant symbologie et couches.
   - Exportation de mises en page en PDF vectoriel haute définition (300 DPI).

7. **Compatibilité bi-version QGIS 3.x et QGIS 4.x / Qt6 (`compat.py`)** :
   - Couche d'abstraction transparente absorbant la migration PyQt5 -> PyQt6 (`QAction`, signaux, boîtes de dialogue, enums).

8. **Internationalisation dynamique (`i18n/`)** :
   - Synchronisation automatique sur la langue configurée dans QGIS (`locale/userLocale`).
   - Support bilingue natif Français (`qgis_cad_suite_fr.qm`) et Anglais (`qgis_cad_suite_en.qm`).

---

## Structure du Plugin

```text
plugin_qgis_cad_suite/
├── README.md
├── __init__.py
├── compat.py
├── icon.png
├── metadata.txt
├── qgis_cad_suite.py
├── commands/
│   ├── __init__.py
│   ├── annotation_commands.py
│   ├── base_command.py
│   ├── circle_command.py
│   ├── draw_commands.py
│   ├── interop_commands.py
│   ├── line_command.py
│   ├── modify_commands.py
│   ├── modify_more_commands.py
│   ├── polyline_command.py
│   ├── registry.py
│   └── utility_commands.py
├── core/
│   ├── __init__.py
│   ├── cadengine.py
│   └── geometry_utils.py
├── crs_units/
│   ├── __init__.py
│   └── crs_units.py
├── edit/
│   ├── __init__.py
│   └── transaction_manager.py
├── i18n/
│   ├── qgis_cad_suite_en.qm
│   └── qgis_cad_suite_fr.qm
├── interop/
│   ├── __init__.py
│   ├── cad_crs_dialog.py
│   ├── cad_geometry.py
│   ├── cad_georef.py
│   ├── cad_gis_bridge.py
│   ├── cad_import_export.py
│   ├── cad_symbology.py
│   └── dxf_block_export.py
├── styles_layout/
│   ├── __init__.py
│   ├── dimension_styles.py
│   ├── hatch_styles.py
│   ├── label_styles.py
│   └── layout_templates.py
└── ui/
    ├── __init__.py
    ├── cad_canvas_widgets.py
    ├── cad_crosshair.py
    ├── cad_floating_cli.py
    ├── cad_icons.py
    ├── cad_map_tool.py
    ├── cad_ribbon.py
    ├── cad_studio_window.py
    ├── cad_theme.py
    ├── cad_toolbar.py
    ├── command_line_dock.py
    └── properties_dock.py
```

---

## Installation

Dans QGIS, ouvrez **Extensions > Installer / Gérer les extensions > Installer depuis un fichier ZIP** et choisissez l'archive `qgis_cad_suite_latest.zip` publiée sur https://github.com/mwjouini/qgis-cad-suite/releases. Vous pouvez aussi copier ce dossier `plugin_qgis_cad_suite` dans le dossier `python/plugins` de votre profil QGIS, puis activer **QGIS CAD Suite** dans le gestionnaire d'extensions.
