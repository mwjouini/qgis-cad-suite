# -*- coding: utf-8 -*-
"""
QGIS CAD Suite - Plugin Initialization Module.
Handles QGIS plugin factory, locale detection, and dynamic QTranslator installation.
"""

import os
from .compat import QCoreApplication, QLocale, QSettings, QTranslator

_TRANSLATOR_NAME = "qgis_cad_suite_translator"


def _qgis_locale_name() -> str:
    """
    Locale chosen in QGIS (Settings > Options > General): the user override when
    "Override system locale" is ticked, otherwise the operating-system locale.
    """
    settings = QSettings()

    def _truthy(value) -> bool:
        return str(value).lower() in ("true", "1", "yes")

    system_name = QLocale.system().name() or QLocale().name()
    if _truthy(settings.value("locale/overrideFlag", False)):
        name = settings.value("locale/userLocale", "") or ""
        return str(name) or system_name
    # Legacy behaviour (older profiles only stored userLocale)
    return str(settings.value("locale/userLocale", "") or system_name)


def _qm_path_for(plugin_dir: str, locale_name: str) -> str:
    """Best matching .qm: full locale (fr_FR), language (fr), then English."""
    i18n_dir = os.path.join(plugin_dir, "i18n")
    lang = (locale_name or "en").replace("-", "_")
    for stem in (lang, lang[0:2].lower()):
        cand = os.path.join(i18n_dir, f"qgis_cad_suite_{stem}.qm")
        if os.path.exists(cand):
            return cand
    return os.path.join(i18n_dir, "qgis_cad_suite_en.qm")


def _remove_localization():
    """Remove every translator installed by this plugin (also after a module reload)."""
    app = QCoreApplication.instance()
    if app is None:
        return
    for old in app.findChildren(QTranslator, _TRANSLATOR_NAME):
        try:
            QCoreApplication.removeTranslator(old)
            old.setParent(None)
            old.deleteLater()
        except Exception:
            pass


def _setup_localization(plugin_dir: str, locale_name: str = ""):
    """
    Load the .qm matching the QGIS locale and install it. Replaces (never stacks
    on top of) a translator left by a previous load of this plugin.
    ``locale_name`` forces a locale (tests); default: QGIS settings.
    """
    app = QCoreApplication.instance()
    if app is None:
        return None
    _remove_localization()

    qm_path = _qm_path_for(plugin_dir, locale_name or _qgis_locale_name())
    if os.path.exists(qm_path):
        translator = QTranslator(app)
        translator.setObjectName(_TRANSLATOR_NAME)
        if translator.load(qm_path):
            QCoreApplication.installTranslator(translator)
            return translator
        translator.deleteLater()
    return None


def classFactory(iface):
    """
    Entry point invoked by QGIS Plugin Manager to instantiate QGIS CAD Suite.
    :param iface: A QgisInterface instance providing hooks into QGIS GUI.
    :return: QgisCadSuitePlugin instance.
    """
    plugin_dir = os.path.dirname(os.path.abspath(__file__))
    _setup_localization(plugin_dir)

    from .qgis_cad_suite import QgisCadSuitePlugin
    return QgisCadSuitePlugin(iface)
