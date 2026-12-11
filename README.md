# 📐 QGIS CAD Suite 2025

<p align="center">
  <img src="plugin_qgis_cad_suite/icon.png" width="128" height="128" alt="QGIS CAD Suite Logo">
</p>

<p align="center">
  <b>La Suite Professionnelle de Dessin Assisté par Ordinateur (CAO/CAD) & SIG pour QGIS 3.x et 4.x (Qt6)</b>
</p>

<p align="center">
  <a href="https://qgis.org"><img src="https://img.shields.io/badge/QGIS-3.22_%7C_3.40_LTR_%7C_4.x-589632.svg?logo=qgis&logoColor=white" alt="QGIS Support"></a>
  <a href="https://www.python.org"><img src="https://img.shields.io/badge/Python-3.9_%7C_3.10_%7C_3.11_%7C_3.12-3776AB.svg?logo=python&logoColor=white" alt="Python Support"></a>
  <a href="https://github.com/mwjouini/qgis-cad-suite/releases"><img src="https://img.shields.io/badge/Version-0.1.0-blue.svg" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL_v3-yellow.svg" alt="License: GPL v3"></a>
  <a href="https://github.com/mwjouini"><img src="https://img.shields.io/badge/Auteur-Mohamed%20Wael%20JOUINI-darkblue.svg" alt="Author"></a>
</p>

---

## 🌟 Présentation

**QGIS CAD Suite** transforme QGIS en un véritable environnement de conception et de dessin assisté par ordinateur (CAO) moderne, répliquant fidèlement l'ergonomie, la précision et l'expérience utilisateur d'**AutoCAD 2024 / 2025** au cœur du système d'information géographique (SIG).

Développé pour les ingénieurs SIG, techniciens VRD, géomètres-topographes et dessinateurs-projeteurs, ce plugin élimine la rupture traditionnelle entre la CAO et le SIG en intégrant :
- Un studio plein écran dédié avec **Ruban AutoCAD 2025**.
- Des **marqueurs visuels d'accrochage aux objets (OSNAP)** en temps réel sur le canevas.
- Une **ligne de commande flottante** translucide avec autocomplétion intelligente (`QCompleter`).
- Une **détection heuristique automatique du SCR** (Système de Coordonnées) lors de l'import DWG/DXF avec choix exclusif entre conservation du système natif et conversion géométrique.
- Une palette de propriétés **ByLayer** (DuCalque).
- Des cartouches techniques normalisés **ISO 7200** (A3 et A4 paysage).

---

## 🚀 Fonctionnalités Clés

### 1. 🎛️ Espace de Travail "AutoCAD 2025 Studio"
- **Ruban Moderne & Ergonomique (Ribbon UI)** : Onglets thématiques (*Début, Insertion, Annoter, Vue, Sortie, Outils CAO*) et panneaux spécialisés (*Dessin, Modification, Annotation, Calques, Propriétés ByLayer, Utilitaires*).
- **Canevas Anthracite Haute Précision** : Fond sombre `#1E1E1E`, réticule infini, repère WCS/UCS dynamique (axes X rouge, Y vert), disque boussole et HUD de contrôle de vue `[-][Haut][Filaire 2D]`.
- **Barre d'État AutoCAD Complète** : Coordonnées dynamiques XYZ, affichage direct du SCR actif, et bascules rapides :
  - `F3` : Accrochage aux objets (OSNAP) avec menu de sélection
  - `F7` : Affichage de la Grille
  - `F8` : Mode Orthogonal (ORTHO)
  - `F10` : Repérage Polaire (POLAR)
  - `Ctrl+0` : Mode Écran Propre (Clean Screen)

### 2. 🧲 Accrochage Visuel AutoCAD OSNAP
- Détection ultra-rapide des points d'intérêt géométriques lors du survol.
- Glyphes visuels vert néon `#00ff66` fidèles à AutoCAD :
  - **Extrémité / Sommet (Endpoint)** : Carré `□`
  - **Milieu / Arête (Midpoint / Edge)** : Croix `✕`
  - **Centre / Cercle (Center)** : Cercle `○`
  - **Intersection** : Croix `+`

### 3. ⌨️ Ligne de Commande Flottante & Autocomplétion
- Widget flottant translucide ancré en bas de canevas (`Ctrl+9` pour masquer/afficher).
- **Autocomplétion intelligente (`QCompleter`)** sur plus de 70 commandes et raccourcis AutoCAD (`LINE` / `L`, `PLINE` / `PL`, `CIRCLE` / `C`, `RECTANGLE` / `REC`, `OFFSET` / `O`, `TRIM` / `TR`, `EXTEND` / `EX`, `MOVE` / `M`, `COPY` / `CO`, etc.).
- Prise en charge des coordonnées absolues (`X,Y`), relatives (`@dX,dY`) et polaires (`@Distance<AngleDeg`).
- Historique interactif avec rappel des commandes par les flèches Haut / Bas.

### 4. 🧭 Détection Intelligente du SCR & Reprojection CAO↔SIG
- **Analyse heuristique automatique** croisant :
  - L'emprise métrique et la signature des coordonnées $X, Y$ (ex: $Y \in [8.1\text{M} - 8.3\text{M}]$ pour le Conique Conforme CC49).
  - Les mentions textuelles dans le nom de fichier et le dossier source.
- **Dialogue de confirmation pré-import** :
  - Indice de fiabilité chiffré (ex: *99% - Haute Précision*).
  - **Mode A : Conserver le système d'origine (Recommandé)** pour préserver l'intégrité métrique native.
  - **Mode B : Convertir et Reprojeter géométriquement** vers un autre système (RGF93 / Lambert-93 EPSG:2154, SCR du projet ou SCR personnalisé).
- Génération automatique des fichiers de projection `.qpj` et `.prj` pour éliminer tout avertissement QGIS de "SCR non défini".

### 5. 📑 Mises en Page & Cartouches Techniques ISO 7200
- Génération automatisée de feuilles d'impression prêtes à tracer :
  - **Format A3 Paysage (420 x 297 mm)**
  - **Format A4 Paysage (297 x 210 mm)**
- Cartouche d'ingénierie normalisé avec :
  - Maître d'Ouvrage / Collectivité
  - Titre du Projet
  - Auteur / Concepteur (*Mohamed Wael JOUINI*)
  - Échelle graphique et date dynamique du tracé
  - Indication du SCR officiel

---

## 📥 Installation

### Option 1 : Via l'archive ZIP (Recommandé)
1. Téléchargez la dernière version [`qgis_cad_suite_latest.zip`](https://github.com/mwjouini/qgis-cad-suite/releases/latest).
2. Dans QGIS, ouvrez le menu **Extensions > Installer / Gérer les extensions**.
3. Sélectionnez l'onglet **Installer depuis un fichier ZIP**.
4. Pointez vers l'archive téléchargée et cliquez sur **Installer l'extension**.
5. Le menu **QGIS CAD Suite** apparaît instantanément dans la barre de menus supérieure de QGIS.

### Option 2 : Installation manuelle pour développeurs
Clonez ce dépôt, puis copiez le dossier `plugin_qgis_cad_suite` dans le dossier des extensions de votre profil QGIS :

```powershell
git clone https://github.com/mwjouini/qgis-cad-suite.git
Copy-Item -Recurse qgis-cad-suite\plugin_qgis_cad_suite "$env:APPDATA\QGIS\QGIS3\profiles\default\python\plugins\"
```

Sous QGIS 4, le profil se trouve dans `%APPDATA%\QGIS\QGIS4\profiles\default\python\plugins`.

---

## 🛠️ Prérequis Facultatifs (Fichiers DWG natifs)

Pour la lecture directe des fichiers AutoCAD au format binaire propriétaire **.DWG**, installez l'utilitaire gratuit officiel de l'Open Design Alliance :
- **[ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter)** (Version 20.x ou supérieure).
- QGIS CAD Suite détecte automatiquement son emplacement sous `C:\Program Files\ODA` et convertit les fichiers en arrière-plan sans aucune manipulation requise.
- Les fichiers au format **.DXF** sont gérés nativement sans aucun prérequis externe.

---


## 👤 Auteur & Maintenance

**Mohamed Wael JOUINI**  
*Responsable SIG & Développeur Géomatique*  
- 💼 [LinkedIn](https://linkedin.com/in/mohamed-wael-jouini)
- 🐙 [GitHub: @mwjouini](https://github.com/mwjouini)
- 📧 Email : [mohamed.wael.jouini@gmail.com](mailto:mohamed.wael.jouini@gmail.com)

*Auteur des extensions officielles QGIS : **OpenGeoData France**, **GeoBan France**, et **QGIS CAD Suite**.*

---

## 📄 Licence

Ce projet est distribué sous licence **GNU General Public License v3.0 (GPL-3.0)**. Consultez le fichier [LICENSE](LICENSE) pour plus de détails.
