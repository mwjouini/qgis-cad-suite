# -*- coding: utf-8 -*-
"""
Compatibility layer for Qt5 (QGIS 3.x) and Qt6 (QGIS 4.x).
Ensures seamless execution across QGIS 3.22+ and QGIS 4.x.
"""
# ruff: noqa: F401  (this module intentionally re-exports Qt names for the whole plugin)

# Attempt importing through qgis.PyQt, which is the official QGIS proxy
try:
    from qgis.PyQt import QtCore, QtGui, QtWidgets
    from qgis.PyQt.QtCore import (
        Qt,
        QCoreApplication,
        QLocale,
        QSettings,
        QTranslator,
        pyqtSignal,
        QObject,
        QPoint,
        QPointF,
        QRectF,
        QSize,
    )
    from qgis.PyQt.QtWidgets import (
        QDockWidget,
        QToolBar,
        QMenu,
        QToolButton,
        QLineEdit,
        QTextEdit,
        QPlainTextEdit,
        QPushButton,
        QLabel,
        QWidget,
        QVBoxLayout,
        QHBoxLayout,
        QSplitter,
        QComboBox,
        QSpinBox,
        QDoubleSpinBox,
        QCheckBox,
        QTabWidget,
        QTableWidget,
        QTableWidgetItem,
        QHeaderView,
        QMessageBox,
        QInputDialog,
        QFileDialog,
        QMainWindow,
        QStatusBar,
        QFrame,
        QStackedWidget,
        QTabBar,
        QScrollArea,
        QDialog,
        QRadioButton,
        QDialogButtonBox,
        QGroupBox,
        QButtonGroup,
        QSizePolicy,
        QCompleter,
    )
    from qgis.PyQt.QtGui import (
        QIcon,
        QPixmap,
        QImage,
        QColor,
        QFont,
        QPen,
        QBrush,
        QPainter,
        QCursor,
        QPainterPath,
        QPolygonF,
        QKeySequence,
    )
    QAction = getattr(QtGui, "QAction", getattr(QtWidgets, "QAction", None))
except ImportError:
    # Fallback to direct PyQt6 or PyQt5
    try:
        from PyQt6 import QtCore, QtGui, QtWidgets
        from PyQt6.QtCore import (
            Qt,
            QCoreApplication,
            QLocale,
            QSettings,
            QTranslator,
            pyqtSignal,
            QObject,
            QPoint,
            QPointF,
            QRectF,
            QSize,
        )
        from PyQt6.QtGui import (
            QAction,
            QIcon,
            QPixmap,
            QImage,
            QColor,
            QFont,
            QPen,
            QBrush,
            QPainter,
            QCursor,
            QPainterPath,
            QPolygonF,
            QKeySequence,
        )
        from PyQt6.QtWidgets import (
            QDockWidget,
            QToolBar,
            QMenu,
            QToolButton,
            QLineEdit,
            QTextEdit,
            QPlainTextEdit,
            QPushButton,
            QLabel,
            QWidget,
            QVBoxLayout,
            QHBoxLayout,
            QSplitter,
            QComboBox,
            QSpinBox,
            QDoubleSpinBox,
            QCheckBox,
            QTabWidget,
            QTableWidget,
            QTableWidgetItem,
            QHeaderView,
            QMessageBox,
            QInputDialog,
            QFileDialog,
            QMainWindow,
            QStatusBar,
            QFrame,
            QStackedWidget,
            QTabBar,
            QScrollArea,
            QDialog,
            QRadioButton,
            QDialogButtonBox,
            QGroupBox,
            QButtonGroup,
            QSizePolicy,
            QCompleter,
        )
    except ImportError:
        from PyQt5 import QtCore, QtGui, QtWidgets
        from PyQt5.QtCore import (
            Qt,
            QCoreApplication,
            QLocale,
            QSettings,
            QTranslator,
            pyqtSignal,
            QObject,
            QPoint,
            QPointF,
            QRectF,
            QSize,
        )
        from PyQt5.QtGui import (
            QIcon,
            QPixmap,
            QImage,
            QColor,
            QFont,
            QPen,
            QBrush,
            QPainter,
            QCursor,
            QPainterPath,
            QPolygonF,
            QKeySequence,
        )
        from PyQt5.QtWidgets import (
            QAction,
            QDockWidget,
            QToolBar,
            QMenu,
            QToolButton,
            QLineEdit,
            QTextEdit,
            QPlainTextEdit,
            QPushButton,
            QLabel,
            QWidget,
            QVBoxLayout,
            QHBoxLayout,
            QSplitter,
            QComboBox,
            QSpinBox,
            QDoubleSpinBox,
            QCheckBox,
            QTabWidget,
            QTableWidget,
            QTableWidgetItem,
            QHeaderView,
            QMessageBox,
            QInputDialog,
            QFileDialog,
            QMainWindow,
            QStatusBar,
            QFrame,
            QStackedWidget,
            QTabBar,
            QScrollArea,
            QDialog,
            QRadioButton,
            QDialogButtonBox,
            QGroupBox,
            QButtonGroup,
            QSizePolicy,
            QCompleter,
        )

# Identify Qt major version
QT_VERSION_STR = QtCore.qVersion()
QT_VERSION_MAJOR = int(QT_VERSION_STR.split('.')[0])
IS_QT6 = QT_VERSION_MAJOR >= 6

# QVariant compatibility: Qt5 has QtCore.QVariant, Qt6 uses Python native types directly
QVariant = getattr(QtCore, "QVariant", object)

# QShortcut compatibility across PyQt5 and PyQt6
QShortcut = getattr(QtWidgets, "QShortcut", getattr(QtGui, "QShortcut", None))


def get_dock_area_left():
    """Return LeftDockWidgetArea compatible with Qt5 and Qt6."""
    if IS_QT6:
        return Qt.DockWidgetArea.LeftDockWidgetArea
    return Qt.LeftDockWidgetArea


def get_dock_area_bottom():
    """Return BottomDockWidgetArea compatible with Qt5 and Qt6."""
    if IS_QT6:
        return Qt.DockWidgetArea.BottomDockWidgetArea
    return Qt.BottomDockWidgetArea


def get_dock_area_right():
    """Return RightDockWidgetArea compatible with Qt5 and Qt6."""
    if IS_QT6:
        return Qt.DockWidgetArea.RightDockWidgetArea
    return Qt.RightDockWidgetArea


def exec_dialog(dialog):
    """Execute dialog safely in Qt5 (exec_) and Qt6 (exec)."""
    if hasattr(dialog, 'exec'):
        return dialog.exec()
    return dialog.exec_()


def exec_menu(menu, global_pos):
    """Execute a QMenu at ``global_pos`` safely in Qt5 (exec_) and Qt6 (exec)."""
    if hasattr(menu, 'exec'):
        return menu.exec(global_pos)
    return menu.exec_(global_pos)


# ---------------------------------------------------------------------------
# Additional helpers (Qt5 / Qt6 agnostic). All additive: existing names above
# keep their signatures.
# ---------------------------------------------------------------------------
QApplication = QtWidgets.QApplication
QPalette = QtGui.QPalette
QFontDatabase = QtGui.QFontDatabase
QEvent = QtCore.QEvent
QTimer = QtCore.QTimer
QStringListModel = QtCore.QStringListModel
QStandardItemModel = QtGui.QStandardItemModel
QStandardItem = QtGui.QStandardItem
QTreeWidget = QtWidgets.QTreeWidget
QTreeWidgetItem = QtWidgets.QTreeWidgetItem
QWidgetAction = QtWidgets.QWidgetAction
QAbstractItemView = QtWidgets.QAbstractItemView


def qenum(owner, scoped: str, name: str):
    """
    Resolve a Qt enum value on both PyQt5 (unscoped, ``Qt.AlignCenter``) and
    PyQt6 (scoped, ``Qt.AlignmentFlag.AlignCenter``).

    Example: ``qenum(Qt, "AlignmentFlag", "AlignCenter")``
    """
    scope = getattr(owner, scoped, None)
    if scope is not None and hasattr(scope, name):
        return getattr(scope, name)
    return getattr(owner, name)


def tr(text: str, context: str = "QgisCadSuite") -> str:
    """Translate a user-visible UI string through the plugin's QTranslator."""
    try:
        return QCoreApplication.translate(context, text)
    except Exception:
        return text


def is_deleted(obj) -> bool:
    """True when the wrapped C++ object of ``obj`` was already destroyed."""
    if obj is None:
        return True
    try:
        from qgis.PyQt import sip  # type: ignore
    except Exception:
        try:
            import sip  # type: ignore
        except Exception:
            return False
    try:
        return sip.isdeleted(obj)
    except Exception:
        return False


def safe_disconnect(signal, slot=None, owner=None) -> bool:
    """
    Disconnect a signal without raising if it was not connected.

    A bound PyQt signal does not expose the object it belongs to, and on PyQt6
    disconnecting a signal whose C++ sender is already destroyed is an access
    violation (not a catchable error). Pass ``owner`` (the QObject emitting the
    signal) whenever it may already be deleted: the call is then skipped safely.
    A slot that is a bound method of a destroyed QObject is skipped as well.
    """
    if owner is not None and is_deleted(owner):
        return False
    if slot is not None:
        target = getattr(slot, "__self__", None)
        if target is not None and isinstance(target, QObject) and is_deleted(target):
            return False
    try:
        if slot is None:
            signal.disconnect()
        else:
            signal.disconnect(slot)
        return True
    except (TypeError, RuntimeError):
        return False


def fixed_font(point_delta: float = 0.0):
    """System monospace font (respects the platform / QGIS font settings)."""
    font = QFontDatabase.systemFont(qenum(QFontDatabase, "SystemFont", "FixedFont"))
    if point_delta:
        size = font.pointSizeF() if font.pointSizeF() > 0 else 9.0
        font.setPointSizeF(max(6.0, size + point_delta))
    return font


def font_weight_bold():
    """QFont bold weight compatible with Qt5 (int) and Qt6 (QFont.Weight)."""
    return qenum(QFont, "Weight", "Bold")


def shortcut_in_use(main_window, sequence: str, ignore=None) -> bool:
    """
    Return True when ``sequence`` is already bound to an action of the QGIS main
    window (or registered in QgsShortcutsManager), ignoring ``ignore``.
    """
    if not sequence:
        return False
    if is_qgis_default_shortcut(sequence):
        return True
    seq = QKeySequence(sequence)
    try:
        from qgis.gui import QgsGui
        mgr = QgsGui.shortcutsManager()
        if mgr is not None:
            obj = mgr.objectForSequence(seq)
            if obj is not None and obj is not ignore:
                return True
    except Exception:
        pass
    if main_window is None:
        return False
    try:
        for act in main_window.findChildren(QAction):
            if act is ignore:
                continue
            for s in act.shortcuts():
                if not s.isEmpty() and s.matches(seq) == qenum(QKeySequence, "SequenceMatch", "ExactMatch"):
                    return True
    except Exception:
        pass
    return False


def register_main_window_action(iface, action, default_shortcut: str = "") -> str:
    """
    Register ``action`` with QGIS' shortcut manager (Settings > Keyboard
    Shortcuts) so the user can rebind it. The default shortcut is only applied
    when it does not collide with an existing QGIS binding. Returns the shortcut
    actually applied ("" when none).
    """
    applied = ""
    main_window = iface.mainWindow() if iface is not None and hasattr(iface, "mainWindow") else None
    if default_shortcut and not shortcut_in_use(main_window, default_shortcut, ignore=action):
        applied = default_shortcut
    try:
        if iface is not None and hasattr(iface, "registerMainWindowAction"):
            iface.registerMainWindowAction(action, applied)
            return applied
    except Exception:
        pass
    if applied:
        action.setShortcut(QKeySequence(applied))
    return applied


def unregister_main_window_action(iface, action):
    """Undo :func:`register_main_window_action` (safe on unload)."""
    try:
        if iface is not None and hasattr(iface, "unregisterMainWindowAction"):
            iface.unregisterMainWindowAction(action)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Extended Qt re-exports (resolved lazily across QtCore / QtGui / QtWidgets so
# the same name works on PyQt5 and PyQt6, where e.g. QAction, QShortcut and
# QActionGroup moved from QtWidgets to QtGui).
# ---------------------------------------------------------------------------
def _qt_lookup(name: str):
    for mod in (QtCore, QtGui, QtWidgets):
        obj = getattr(mod, name, None)
        if obj is not None:
            return obj
    return None


QFontMetrics = _qt_lookup("QFontMetrics")
QFontMetricsF = _qt_lookup("QFontMetricsF")
QRect = _qt_lookup("QRect")
QLine = _qt_lookup("QLine")
QLineF = _qt_lookup("QLineF")
QSizeF = _qt_lookup("QSizeF")
QTransform = _qt_lookup("QTransform")
QRegion = _qt_lookup("QRegion")
QPolygon = _qt_lookup("QPolygon")
QUrl = _qt_lookup("QUrl")
QDir = _qt_lookup("QDir")
QFile = _qt_lookup("QFile")
QFileInfo = _qt_lookup("QFileInfo")
QThread = _qt_lookup("QThread")
QMetaType = _qt_lookup("QMetaType")
QEventLoop = _qt_lookup("QEventLoop")
QRegularExpression = _qt_lookup("QRegularExpression")
QSortFilterProxyModel = _qt_lookup("QSortFilterProxyModel")
QActionGroup = _qt_lookup("QActionGroup")
QMenuBar = _qt_lookup("QMenuBar")
QGridLayout = _qt_lookup("QGridLayout")
QFormLayout = _qt_lookup("QFormLayout")
QBoxLayout = _qt_lookup("QBoxLayout")
QSpacerItem = _qt_lookup("QSpacerItem")
QSlider = _qt_lookup("QSlider")
QProgressBar = _qt_lookup("QProgressBar")
QColorDialog = _qt_lookup("QColorDialog")
QStyle = _qt_lookup("QStyle")
QStyleOption = _qt_lookup("QStyleOption")
QToolTip = _qt_lookup("QToolTip")
QGraphicsOpacityEffect = _qt_lookup("QGraphicsOpacityEffect")
QKeyEvent = _qt_lookup("QKeyEvent")
QMouseEvent = _qt_lookup("QMouseEvent")
QWheelEvent = _qt_lookup("QWheelEvent")
QResizeEvent = _qt_lookup("QResizeEvent")
QCloseEvent = _qt_lookup("QCloseEvent")
QValidator = _qt_lookup("QValidator")
QDoubleValidator = _qt_lookup("QDoubleValidator")
QIntValidator = _qt_lookup("QIntValidator")
QRegularExpressionValidator = _qt_lookup("QRegularExpressionValidator")
QTextCursor = _qt_lookup("QTextCursor")
QTextCharFormat = _qt_lookup("QTextCharFormat")
QLinearGradient = _qt_lookup("QLinearGradient")
QPixmapCache = _qt_lookup("QPixmapCache")
QDesktopServices = _qt_lookup("QDesktopServices")
QSvgRenderer = None  # lives in QtSvg; import lazily where needed

IS_QGIS4 = False
QGIS_VERSION_INT = 0
try:
    from qgis.core import Qgis as _Qgis
    QGIS_VERSION_INT = int(_Qgis.versionInt())
    IS_QGIS4 = QGIS_VERSION_INT >= 40000
except Exception:  # pragma: no cover - qgis.core not importable (docs/lint)
    _Qgis = None


def get_dock_area_top():
    """Return TopDockWidgetArea compatible with Qt5 and Qt6."""
    return qenum(Qt, "DockWidgetArea", "TopDockWidgetArea")


def exec_qt(obj, *args):
    """Run ``obj.exec(...)`` (Qt6 / PyQt5 >= 5.?) or ``obj.exec_(...)`` (older PyQt5)."""
    fn = getattr(obj, "exec", None) or getattr(obj, "exec_")
    return fn(*args)


def process_deferred_deletes():
    """Flush pending ``deleteLater()`` calls (used by unload checkers / tests)."""
    app = QCoreApplication.instance()
    if app is None:
        return
    for _ in range(3):
        QCoreApplication.sendPostedEvents(None, qenum(QEvent, "Type", "DeferredDelete"))
        QCoreApplication.processEvents()


# --- Event helpers (QMouseEvent.pos() / QWheelEvent.delta() are gone in Qt6) ---
def event_pos(event):
    """Widget-local position of a mouse / wheel event as ``QPoint``."""
    if hasattr(event, "position"):
        return event.position().toPoint()
    return event.pos()


def event_global_pos(event):
    """Global position of a mouse / wheel event as ``QPoint``."""
    if hasattr(event, "globalPosition"):
        return event.globalPosition().toPoint()
    return event.globalPos()


def wheel_delta(event) -> int:
    """Vertical wheel delta (120 per notch) on Qt5 and Qt6."""
    try:
        return int(event.angleDelta().y())
    except Exception:
        return int(event.delta())


# --- Qt enum shortcuts ------------------------------------------------------
def qt_key(name: str):
    """``qt_key("Key_Escape")`` -> ``Qt.Key.Key_Escape`` / ``Qt.Key_Escape``."""
    return qenum(Qt, "Key", name)


def qt_align(name: str):
    return qenum(Qt, "AlignmentFlag", name)


def qt_modifier(name: str):
    return qenum(Qt, "KeyboardModifier", name)


def qt_button(name: str):
    return qenum(Qt, "MouseButton", name)


def qt_cursor(name: str):
    return qenum(Qt, "CursorShape", name)


def qt_pen_style(name: str):
    return qenum(Qt, "PenStyle", name)


def qt_context(name: str):
    return qenum(Qt, "ShortcutContext", name)


# --- QGIS 3 / QGIS 4 API shims ---------------------------------------------
def msg_level(name: str):
    """``Qgis.MessageLevel`` member (``Info``/``Warning``/``Critical``/``Success``)."""
    if _Qgis is None:
        return 0
    scope = getattr(_Qgis, "MessageLevel", None)
    if scope is not None and hasattr(scope, name):
        return getattr(scope, name)
    return getattr(_Qgis, name)


def log_message(message: str, tag: str = "QGIS CAD Suite", level: str = "Info"):
    """Write to the QGIS message log without ever raising."""
    try:
        from qgis.core import QgsMessageLog
        QgsMessageLog.logMessage(str(message), tag, msg_level(level))
    except Exception:
        pass


def geometry_type(name: str):
    """``Qgis.GeometryType`` (>= 3.30) or ``QgsWkbTypes.<Name>Geometry`` (older)."""
    from qgis.core import Qgis, QgsWkbTypes
    scope = getattr(Qgis, "GeometryType", None)
    if scope is not None and hasattr(scope, name):
        return getattr(scope, name)
    return getattr(QgsWkbTypes, f"{name}Geometry")


def wkb_type(name: str):
    """``Qgis.WkbType.<name>`` (>= 3.30) or ``QgsWkbTypes.<name>`` (older)."""
    from qgis.core import Qgis, QgsWkbTypes
    scope = getattr(Qgis, "WkbType", None)
    if scope is not None and hasattr(scope, name):
        return getattr(scope, name)
    return getattr(QgsWkbTypes, name)


def _wkb_call(fn_name: str, wkb, default=False):
    """Call a static WKB helper from ``QgsWkbTypes`` or (QGIS 4) ``QgsWkbTypes``/``Qgis``."""
    try:
        from qgis.core import QgsWkbTypes
        fn = getattr(QgsWkbTypes, fn_name, None)
        if fn is None:
            from qgis.core import QgsGeometry
            fn = getattr(QgsGeometry, fn_name, None)
        if fn is not None:
            return fn(wkb)
    except Exception:
        pass
    return default


def wkb_has_z(wkb) -> bool:
    return bool(_wkb_call("hasZ", wkb))


def wkb_has_m(wkb) -> bool:
    return bool(_wkb_call("hasM", wkb))


def wkb_is_multi(wkb) -> bool:
    return bool(_wkb_call("isMultiType", wkb))


def wkb_is_curved(wkb) -> bool:
    return bool(_wkb_call("isCurvedType", wkb))


def wkb_flat_type(wkb):
    return _wkb_call("flatType", wkb, wkb)


def wkb_to_single(wkb):
    return _wkb_call("singleType", wkb, wkb)


def wkb_to_multi(wkb):
    return _wkb_call("multiType", wkb, wkb)


def wkb_geometry_type(wkb):
    return _wkb_call("geometryType", wkb, None)


def wkb_display(wkb) -> str:
    return str(_wkb_call("displayString", wkb, str(wkb)))


def layer_is_vector(layer) -> bool:
    """True for QgsVectorLayer regardless of the QgsMapLayerType / Qgis.LayerType rename."""
    try:
        from qgis.core import QgsVectorLayer
        return isinstance(layer, QgsVectorLayer)
    except Exception:
        return False


def _qgsfield_accepts(token) -> bool:
    try:
        from qgis.core import QgsField
        QgsField("probe", token)
        return True
    except Exception:
        return False


_FIELD_KINDS = {
    "string": ("QString", "String"),
    "int": ("Int", "Int"),
    "integer": ("Int", "Int"),
    "longlong": ("LongLong", "LongLong"),
    "double": ("Double", "Double"),
    "bool": ("Bool", "Bool"),
    "date": ("QDate", "Date"),
    "datetime": ("QDateTime", "DateTime"),
}
_FIELD_TYPE_CACHE: dict = {}


def field_type(kind: str = "string"):
    """
    Token for ``QgsField(name, token)``: ``QMetaType.Type`` on QGIS >= 3.38 / 4.x,
    ``QVariant.Type`` on older QGIS 3 (and on QGIS 4, which rejects QVariant/ints).
    ``kind``: string, int, longlong, double, bool, date, datetime.
    """
    kind = (kind or "string").lower()
    if kind in _FIELD_TYPE_CACHE:
        return _FIELD_TYPE_CACHE[kind]
    meta_attr, variant_attr = _FIELD_KINDS.get(kind, _FIELD_KINDS["string"])
    token = None
    mt_scope = getattr(QMetaType, "Type", None) if QMetaType is not None else None
    if mt_scope is not None and hasattr(mt_scope, meta_attr):
        cand = getattr(mt_scope, meta_attr)
        if _qgsfield_accepts(cand):
            token = cand
    if token is None:
        qv = getattr(QtCore, "QVariant", None)
        if qv is not None:
            for owner in (qv, getattr(qv, "Type", None)):
                if owner is not None and hasattr(owner, variant_attr):
                    token = getattr(owner, variant_attr)
                    break
    _FIELD_TYPE_CACHE[kind] = token
    return token


def make_field(name: str, kind: str = "string", length: int = 0, precision: int = 0):
    """Build a ``QgsField`` on QGIS 3 and QGIS 4 without deprecation warnings."""
    from qgis.core import QgsField
    token = field_type(kind)
    try:
        return QgsField(name, token, "", length, precision)
    except TypeError:
        return QgsField(name, token)


# --- Default QGIS main-window shortcuts (QGIS 3.44 / 4.2) -------------------
# Extracted from the QGIS application binaries. Used as a static fallback so a
# plugin shortcut never silently shadows a built-in one, independent of plugin
# load order (QgsShortcutsManager only knows actions registered *so far*).
QGIS_DEFAULT_SHORTCUTS = frozenset({
    "Ctrl+'", "Ctrl+,", "Ctrl+-", "Ctrl+.", "Ctrl+0", "Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+4",
    "Ctrl+5", "Ctrl+6", "Ctrl+7", "Ctrl+8", "Ctrl+9", "Ctrl+;", "Ctrl+=", "Ctrl+A",
    "Ctrl+Alt+-", "Ctrl+Alt+/", "Ctrl+Alt+;", "Ctrl+Alt+=", "Ctrl+Alt+A", "Ctrl+Alt+E",
    "Ctrl+Alt+M", "Ctrl+Alt+P", "Ctrl+Alt+V", "Ctrl+Alt+[", "Ctrl+Alt+]", "Ctrl+B", "Ctrl+C",
    "Ctrl+D", "Ctrl+E", "Ctrl+F", "Ctrl+F3", "Ctrl+F6", "Ctrl+G", "Ctrl+H", "Ctrl+I", "Ctrl+J",
    "Ctrl+K", "Ctrl+L", "Ctrl+M", "Ctrl+N", "Ctrl+O", "Ctrl+P", "Ctrl+Q", "Ctrl+R", "Ctrl+S",
    "Ctrl+Shift+'", "Ctrl+Shift+.", "Ctrl+Shift+;", "Ctrl+Shift+A", "Ctrl+Shift+B",
    "Ctrl+Shift+C", "Ctrl+Shift+D", "Ctrl+Shift+F", "Ctrl+Shift+G", "Ctrl+Shift+H",
    "Ctrl+Shift+I", "Ctrl+Shift+J", "Ctrl+Shift+L", "Ctrl+Shift+M", "Ctrl+Shift+N",
    "Ctrl+Shift+O", "Ctrl+Shift+P", "Ctrl+Shift+R", "Ctrl+Shift+S", "Ctrl+Shift+T",
    "Ctrl+Shift+Tab", "Ctrl+Shift+U", "Ctrl+Shift+V", "Ctrl+Shift+W", "Ctrl+Shift+Z",
    "Ctrl+Shift+[", "Ctrl+Shift+]", "Ctrl+Tab", "Ctrl+V", "Ctrl+W", "Ctrl+X", "Ctrl+Z",
    "Ctrl+[", "Ctrl+]", "Shift+F6", "Shift+O", "Shift+R",
})


def is_qgis_default_shortcut(sequence: str) -> bool:
    """True when ``sequence`` equals a built-in QGIS main-window shortcut."""
    if not sequence:
        return False
    norm = QKeySequence(sequence).toString(qenum(QKeySequence, "SequenceFormat", "PortableText"))
    return norm in QGIS_DEFAULT_SHORTCUTS or sequence in QGIS_DEFAULT_SHORTCUTS
