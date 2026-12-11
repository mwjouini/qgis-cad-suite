# -*- coding: utf-8 -*-
"""
CAD <-> GIS bridge: GIS attributes and feature identity that survive DXF/DWG.

What it does
------------
* Every exported entity carries XDATA under the registered application
  ``QGIS_CAD_SUITE``: source GIS layer, a stable feature UUID (``cad_uid``),
  the original feature id, the entity handle at export time (to recognise
  copies made in AutoCAD) and every attribute with its exact type.
* The field schema of each source layer (order, types, lengths, precision,
  aliases, comments) is stored in an XRECORD under the root dictionary
  (key ``QGIS_CAD_SUITE/<layer>``), so a layer can be rebuilt even when some
  entities lost their XDATA.
* :func:`restore_gis_layers` rebuilds the original GIS layers from a DXF.
* :func:`sync_from_cad` applies CAD edits (moved vertices, edited XDATA,
  new entities, copies, deletions) to the original GIS layer as ONE undo step.
* :func:`associate_texts_to_features` turns loose CAD label texts into an
  attribute of the nearest (or leader-linked) object.

Typed value encoding (XDATA group codes, same layout in XRECORDs with the
codes 1/40/90/3 instead of 1000/1040/1071/1002)::

    1071 kind  then a payload depending on kind
      0 NULL           (no payload; NULL never becomes '')
      1 string         1071 n + n x 1000 chunks (<= 255 UTF-8 bytes, char-safe)
      2 escaped string idem, with \\ \\n \\r \\xHH escapes (DXF forbids newlines)
      3 int32          1071 value
      4 int (big)      1000 decimal text (int64 beyond int32)
      5 double         1040 value
      6 double (text)  1000 repr (nan / inf)
      7 bool           1000 'true' / 'false'
      8 date           1000 ISO 8601
      9 datetime       1000 ISO 8601 with ms (+ offset when not local time)
     10 time           1000 ISO 8601 with ms
     11 list           1002 '{'  values...  1002 '}'
     12 map            string encoding (kind 1/2) of the JSON text

ezdxf is imported lazily: the plugin loads without it; functions then return
None / False / [] and set :data:`last_error` (French).
"""

import json
import math
import uuid
from typing import Dict, List, Optional, Tuple

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsProject,
    QgsVectorLayer,
    QgsWkbTypes,
)

APPID = "QGIS_CAD_SUITE"
SCHEMA_KEY_PREFIX = APPID + "/"
ATTR_XRECORD = "QGIS_CAD_SUITE_ATTRS"   # entity extension-dict overflow record
UID_FIELD = "cad_uid"
XDATA_MAGIC = "QCS1"
SCHEMA_MAGIC = "QCS_SCHEMA1"
ROWS_MAGIC = "QCS_ROWS1"
ROWS_KEY_PREFIX = APPID + "_ROWS/"
LOG_TAG = "QGIS CAD Suite :: Pont CAO-SIG"

# AutoCAD refuses more than 16 KiB of XDATA per entity: above this budget the
# attributes go to an XRECORD in the entity extension dictionary.
XDATA_BUDGET_BYTES = 15000

last_error: str = ""
last_report: dict = {}

# --------------------------------------------------------------------------
# Abstract tag codes -> XDATA / XRECORD group codes
# --------------------------------------------------------------------------
_S, _R, _I, _B = "S", "R", "I", "B"
_XDATA_CODES = {_S: 1000, _R: 1040, _I: 1071, _B: 1002}
_XREC_CODES = {_S: 1, _R: 40, _I: 90, _B: 3}
_FROM_XDATA = {v: k for k, v in _XDATA_CODES.items()}
_FROM_XREC = {v: k for k, v in _XREC_CODES.items()}

K_NULL, K_STR, K_STR_ESC, K_INT, K_INT_S, K_REAL, K_REAL_S = 0, 1, 2, 3, 4, 5, 6
K_BOOL, K_DATE, K_DATETIME, K_TIME, K_LIST, K_MAP = 7, 8, 9, 10, 11, 12

_INT32_MIN, _INT32_MAX = -2147483648, 2147483647
_CHUNK_BYTES = 255


def _set_error(msg: str) -> None:
    global last_error
    last_error = msg
    try:
        from ..compat import log_message
        log_message(msg, LOG_TAG, "Warning")
    except Exception:
        pass


def _ezdxf():
    """Lazy ezdxf import; None (with last_error) when unavailable."""
    try:
        import ezdxf  # noqa: WPS433
        return ezdxf
    except Exception as exc:  # pragma: no cover - depends on install
        _set_error(
            "La bibliothèque ezdxf est introuvable : le pont CAO-SIG (XDATA, schéma, "
            f"synchronisation) est indisponible ({exc})."
        )
        return None


# --------------------------------------------------------------------------
# Qt helpers (Qt5 / Qt6)
# --------------------------------------------------------------------------
def _qt():
    from qgis.PyQt.QtCore import Qt
    return Qt


def _iso_fmt():
    Qt = _qt()
    scope = getattr(Qt, "DateFormat", Qt)
    return getattr(scope, "ISODateWithMs", getattr(scope, "ISODate"))


def _iso_date_fmt():
    Qt = _qt()
    return getattr(getattr(Qt, "DateFormat", Qt), "ISODate")


def _type_code(t) -> int:
    try:
        return int(t)
    except Exception:
        return int(getattr(t, "value", -1))


def _is_null(v) -> bool:
    if v is None:
        return True
    tname = type(v).__name__
    if tname in ("QVariant", "QDate", "QDateTime", "QTime", "QByteArray"):
        try:
            return bool(v.isNull()) or (tname != "QVariant" and tname != "QByteArray" and not v.isValid())
        except Exception:
            return False
    try:
        from qgis.core import NULL
        if v is NULL:
            return True
    except Exception:
        pass
    return False


# --------------------------------------------------------------------------
# Field kinds
# --------------------------------------------------------------------------
_CODE_TO_KIND = {
    1: "bool", 2: "int", 3: "int64", 4: "int64", 5: "int64", 6: "double", 38: "double",
    7: "string", 10: "string", 14: "date", 15: "time", 16: "datetime",
    11: "stringlist", 9: "list", 8: "map", 12: "blob",
}
_LIST_SUB = {2: "intlist", 4: "int64list", 6: "doublelist", 10: "stringlist"}

# kind -> (QMetaType.Type name, QVariant name, sub-kind)
_KIND_TOKENS = {
    "bool": ("Bool", "Bool", None),
    "int": ("Int", "Int", None),
    "int64": ("LongLong", "LongLong", None),
    "double": ("Double", "Double", None),
    "string": ("QString", "String", None),
    "date": ("QDate", "Date", None),
    "time": ("QTime", "Time", None),
    "datetime": ("QDateTime", "DateTime", None),
    "stringlist": ("QStringList", "StringList", "string"),
    "intlist": ("QVariantList", "List", "int"),
    "int64list": ("QVariantList", "List", "int64"),
    "doublelist": ("QVariantList", "List", "double"),
    "list": ("QVariantList", "List", None),
    "map": ("QVariantMap", "Map", None),
}
_TOKEN_CACHE: dict = {}


def field_kind(field: QgsField) -> str:
    """Portable kind name of a QgsField ('int', 'int64', 'double', 'string', ...)."""
    code = _type_code(field.type())
    kind = _CODE_TO_KIND.get(code, "string")
    if kind == "list":
        try:
            kind = _LIST_SUB.get(_type_code(field.subType()), "list")
        except Exception:
            pass
    return kind


def _type_token(name_mt: str, name_qv: str):
    key = (name_mt, name_qv)
    if key in _TOKEN_CACHE:
        return _TOKEN_CACHE[key]
    from qgis.PyQt import QtCore
    token = None
    qmt = getattr(QtCore, "QMetaType", None)
    scope = getattr(qmt, "Type", None) if qmt is not None else None
    if scope is not None and hasattr(scope, name_mt):
        cand = getattr(scope, name_mt)
        try:
            QgsField("probe", cand)
            token = cand
        except Exception:
            token = None
    if token is None:
        qv = getattr(QtCore, "QVariant", None)
        if qv is not None:
            for owner in (getattr(qv, "Type", None), qv):
                if owner is not None and hasattr(owner, name_qv):
                    token = getattr(owner, name_qv)
                    break
    _TOKEN_CACHE[key] = token
    return token


def make_field_of_kind(name: str, kind: str, type_name: str = "", length: int = 0,
                       precision: int = 0, comment: str = "") -> QgsField:
    """Build a QgsField of a portable kind on QGIS 3 (Qt5) and QGIS 4 (Qt6)."""
    mt, qv, sub = _KIND_TOKENS.get(kind, _KIND_TOKENS["string"])
    token = _type_token(mt, qv)
    args = [name, token, type_name or "", int(length or 0), int(precision or 0), comment or ""]
    if sub:
        sub_mt, sub_qv, _ = _KIND_TOKENS[sub]
        args.append(_type_token(sub_mt, sub_qv))
    try:
        return QgsField(*args)
    except TypeError:
        return QgsField(name, token)


# --------------------------------------------------------------------------
# Value encoding
# --------------------------------------------------------------------------
def _chunk_utf8(text: str, limit: int = _CHUNK_BYTES) -> List[str]:
    """Split text into pieces of <= limit UTF-8 bytes without cutting a character."""
    if text == "":
        return [""]
    out, cur, cur_len = [], [], 0
    for ch in text:
        n = len(ch.encode("utf-8", "surrogatepass"))
        if cur_len + n > limit and cur:
            out.append("".join(cur))
            cur, cur_len = [], 0
        cur.append(ch)
        cur_len += n
    if cur:
        out.append("".join(cur))
    return out


def _needs_escape(text: str) -> bool:
    return any(ord(c) < 32 or c == "\x7f" for c in text)


def _escape(text: str) -> str:
    out = []
    for c in text:
        if c == "\\":
            out.append("\\\\")
        elif c == "\n":
            out.append("\\n")
        elif c == "\r":
            out.append("\\r")
        elif ord(c) < 32 or c == "\x7f":
            out.append("\\x%02x" % ord(c))
        else:
            out.append(c)
    return "".join(out)


def _unescape(text: str) -> str:
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            nx = text[i + 1]
            if nx == "n":
                out.append("\n")
                i += 2
                continue
            if nx == "r":
                out.append("\r")
                i += 2
                continue
            if nx == "\\":
                out.append("\\")
                i += 2
                continue
            if nx == "x" and i + 3 < n:
                try:
                    out.append(chr(int(text[i + 2:i + 4], 16)))
                    i += 4
                    continue
                except ValueError:
                    pass
        out.append(c)
        i += 1
    return "".join(out)


def _enc_str(text: str) -> list:
    kind = K_STR
    if _needs_escape(text):
        kind, text = K_STR_ESC, _escape(text)
    chunks = _chunk_utf8(text)
    return [(_I, kind), (_I, len(chunks))] + [(_S, c) for c in chunks]


def encode_value(v) -> list:
    """Typed value -> list of abstract (code, value) tags."""
    if _is_null(v):
        return [(_I, K_NULL)]
    tname = type(v).__name__
    if isinstance(v, bool):
        return [(_I, K_BOOL), (_S, "true" if v else "false")]
    if isinstance(v, int):
        if _INT32_MIN <= v <= _INT32_MAX:
            return [(_I, K_INT), (_I, int(v))]
        return [(_I, K_INT_S), (_S, str(int(v)))]
    if isinstance(v, float):
        if math.isfinite(v):
            return [(_I, K_REAL), (_R, float(v))]
        return [(_I, K_REAL_S), (_S, repr(v))]
    if isinstance(v, str):
        return _enc_str(v)
    if tname == "QDate":
        return [(_I, K_DATE), (_S, v.toString(_iso_date_fmt()))]
    if tname == "QDateTime":
        return [(_I, K_DATETIME), (_S, v.toString(_iso_fmt()))]
    if tname == "QTime":
        return [(_I, K_TIME), (_S, v.toString(_iso_fmt()))]
    import datetime as _dt
    if isinstance(v, _dt.datetime):
        from qgis.PyQt.QtCore import QDateTime
        return encode_value(QDateTime(v))
    if isinstance(v, _dt.date):
        from qgis.PyQt.QtCore import QDate
        return encode_value(QDate(v.year, v.month, v.day))
    if isinstance(v, _dt.time):
        from qgis.PyQt.QtCore import QTime
        return encode_value(QTime(v.hour, v.minute, v.second, v.microsecond // 1000))
    if isinstance(v, (list, tuple)):
        tags = [(_I, K_LIST), (_B, "{")]
        for item in v:
            tags.extend(encode_value(item))
        tags.append((_B, "}"))
        return tags
    if isinstance(v, dict):
        return [(_I, K_MAP)] + _enc_str(json.dumps(v, ensure_ascii=False, default=str, sort_keys=True))
    if tname in ("QByteArray", "bytes", "bytearray", "memoryview"):
        return [(_I, K_NULL)]
    if tname == "QVariant":
        try:
            return encode_value(v.value())
        except Exception:
            return [(_I, K_NULL)]
    return _enc_str(str(v))


class _TagReader:
    def __init__(self, tags):
        self.tags = tags
        self.pos = 0

    def eof(self):
        return self.pos >= len(self.tags)

    def take(self, code=None):
        if self.pos >= len(self.tags):
            raise ValueError("fin inattendue des données étendues")
        c, v = self.tags[self.pos]
        if code is not None and c != code:
            raise ValueError(f"code inattendu {c} (attendu {code})")
        self.pos += 1
        return v


def _decode_str_payload(rd: _TagReader, kind: int) -> str:
    n = int(rd.take(_I))
    text = "".join(str(rd.take(_S)) for _ in range(n))
    return _unescape(text) if kind == K_STR_ESC else text


def decode_value(rd: _TagReader):
    kind = int(rd.take(_I))
    if kind == K_NULL:
        return None
    if kind in (K_STR, K_STR_ESC):
        return _decode_str_payload(rd, kind)
    if kind == K_INT:
        return int(rd.take(_I))
    if kind == K_INT_S:
        return int(str(rd.take(_S)).strip())
    if kind == K_REAL:
        return float(rd.take(_R))
    if kind == K_REAL_S:
        return float(str(rd.take(_S)).strip())
    if kind == K_BOOL:
        return str(rd.take(_S)).strip().lower() in ("true", "1", "yes", "oui", "vrai")
    if kind == K_DATE:
        from qgis.PyQt.QtCore import QDate
        return QDate.fromString(str(rd.take(_S)).strip(), _iso_date_fmt())
    if kind == K_DATETIME:
        from qgis.PyQt.QtCore import QDateTime
        return QDateTime.fromString(str(rd.take(_S)).strip(), _iso_fmt())
    if kind == K_TIME:
        from qgis.PyQt.QtCore import QTime
        return QTime.fromString(str(rd.take(_S)).strip(), _iso_fmt())
    if kind == K_LIST:
        rd.take(_B)
        items = []
        while True:
            c, v = rd.tags[rd.pos]
            if c == _B and str(v).strip() == "}":
                rd.pos += 1
                break
            items.append(decode_value(rd))
        return items
    if kind == K_MAP:
        sub = int(rd.take(_I))
        return json.loads(_decode_str_payload(rd, sub))
    raise ValueError(f"type de valeur inconnu {kind}")


def _encode_pairs(pairs) -> list:
    tags = []
    for name, value in pairs:
        tags.extend(_enc_str(str(name)))
        tags.extend(encode_value(value))
    return tags


def _decode_pairs(rd: _TagReader) -> List[Tuple[str, object]]:
    out = []
    while not rd.eof():
        k = int(rd.take(_I))
        name = _decode_str_payload(rd, k)
        out.append((name, decode_value(rd)))
    return out


def _to_codes(tags, table) -> list:
    return [(table[c], v) for c, v in tags]


def _from_codes(tags, table) -> list:
    out = []
    for t in tags:
        code, value = (t.code, t.value) if hasattr(t, "code") else (t[0], t[1])
        if code in table:
            out.append((table[code], value))
    return out


def _tags_bytes(tags) -> int:
    total = 0
    for _c, v in tags:
        total += (len(v.encode("utf-8", "surrogatepass")) + 2) if isinstance(v, str) else 8
    return total


# --------------------------------------------------------------------------
# Value coercion / comparison for a target field kind
# --------------------------------------------------------------------------
def coerce_to_kind(value, kind: str):
    """Convert a decoded value to the Python/Qt type QGIS expects for `kind`."""
    if _is_null(value):
        return None
    try:
        if kind == "bool":
            if isinstance(value, str):
                return value.strip().lower() in ("true", "1", "yes", "oui", "vrai")
            return bool(value)
        if kind in ("int", "int64"):
            if isinstance(value, bool):
                return int(value)
            if isinstance(value, float):
                return int(round(value))
            return int(str(value).strip()) if isinstance(value, str) else int(value)
        if kind == "double":
            return float(value)
        if kind == "string":
            return value if isinstance(value, str) else str(value)
        if kind == "date":
            from qgis.PyQt.QtCore import QDate
            if type(value).__name__ == "QDateTime":
                return value.date()
            return value if type(value).__name__ == "QDate" else QDate.fromString(str(value), _iso_date_fmt())
        if kind == "datetime":
            from qgis.PyQt.QtCore import QDateTime
            return value if type(value).__name__ == "QDateTime" else QDateTime.fromString(str(value), _iso_fmt())
        if kind == "time":
            from qgis.PyQt.QtCore import QTime
            return value if type(value).__name__ == "QTime" else QTime.fromString(str(value), _iso_fmt())
        if kind in ("stringlist", "intlist", "int64list", "doublelist", "list"):
            seq = value if isinstance(value, (list, tuple)) else [value]
            sub = {"stringlist": "string", "intlist": "int", "int64list": "int64",
                   "doublelist": "double"}.get(kind)
            return [coerce_to_kind(x, sub) if sub else x for x in seq]
        if kind == "map":
            return value if isinstance(value, dict) else json.loads(str(value))
    except Exception:
        return value
    return value


def values_equal(a, b) -> bool:
    na, nb = _is_null(a), _is_null(b)
    if na or nb:
        return na and nb
    if isinstance(a, float) or isinstance(b, float):
        try:
            fa, fb = float(a), float(b)
            if math.isnan(fa) and math.isnan(fb):
                return True
            return fa == fb or abs(fa - fb) <= 1e-12 * max(1.0, abs(fa), abs(fb))
        except Exception:
            return False
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(values_equal(x, y) for x, y in zip(a, b))
    try:
        return bool(a == b)
    except Exception:
        return str(a) == str(b)


# --------------------------------------------------------------------------
# Contract API: APPID, schema, XDATA
# --------------------------------------------------------------------------
def ensure_appid(doc) -> None:
    """Register the QGIS_CAD_SUITE application id in the APPID table (idempotent)."""
    try:
        if APPID not in doc.appids:
            doc.appids.new(APPID)
    except Exception as exc:
        _set_error(f"Impossible d'enregistrer l'APPID {APPID} : {exc}")


def schema_key(layer_name: str) -> str:
    """Root-dictionary key of the schema XRECORD of a GIS layer."""
    bad = '<>\\":;?*|,=`'
    clean = "".join("_" if (c in bad or ord(c) < 32) else c for c in str(layer_name))
    return (SCHEMA_KEY_PREFIX + clean)[:250]


def _record_layer(obj) -> Optional[str]:
    """Layer key stored inside one of our root-dictionary XRECORDs."""
    try:
        tags = _from_codes(obj.tags, _FROM_XREC)
        rd = _TagReader(tags[1:])
        k = int(rd.take(_I))
        if _decode_str_payload(rd, k) != "layer":
            return None
        return decode_value(rd)
    except Exception:
        return None


def _free_key(root, key: str, layer_name: str) -> str:
    """``key``, or a suffixed variant when it holds another layer (names cut at 250 chars)."""
    cand, n = key, 2
    while cand in root:
        obj = root.get(cand)
        if obj is None or obj.dxftype() != "XRECORD" or _record_layer(obj) in (None, layer_name):
            return cand
        suffix = f"~{n}"
        cand = key[:250 - len(suffix)] + suffix
        n += 1
    return cand


def bridge_layer_key(doc, layer: QgsVectorLayer) -> str:
    """
    Unique bridge key of ``layer`` inside ``doc``: its name, or ``"<name> #n"``
    when another exported layer already uses that name. Pass it as
    ``layer_name`` to write_layer_schema / attach_feature_xdata /
    write_table_rows and put the real name in ``source_info['layer_name']``:
    restore_gis_layers gives back the original (duplicate) names.
    """
    reg = getattr(doc, "_qcs_bridge_keys", None)
    if reg is None:
        reg = {}
        try:
            doc._qcs_bridge_keys = reg
        except Exception:
            pass
    lid = layer.id()
    if lid in reg:
        return reg[lid]
    used = set(reg.values())
    key, n = layer.name(), 2
    while key in used:
        key = f"{layer.name()} #{n}"
        n += 1
    reg[lid] = key
    return key


def write_table_rows(doc, layer_name: str, layer: QgsVectorLayer) -> int:
    """
    Store the rows of a geometry-less table (no CAD entity can carry them) in
    an XRECORD ``QGIS_CAD_SUITE_ROWS/<layer>`` of the root dictionary, typed
    like XDATA. restore_gis_layers recreates them. Returns the row count.
    """
    try:
        fields = layer.fields()
        keep = [i for i in range(fields.count()) if field_kind(fields.at(i)) != "blob"]
        rows = [[f.attribute(i) for i in keep] for f in layer.getFeatures()]
        tags = [(_S, ROWS_MAGIC)] + _encode_pairs([
            ("layer", layer_name),
            ("names", [fields.at(i).name() for i in keep]),
            ("rows", rows),
        ])
        root = doc.rootdict
        key = _free_key(root, ROWS_KEY_PREFIX + schema_key(layer_name)[len(SCHEMA_KEY_PREFIX):], layer_name)
        key = key[:250]
        if key in root:
            root.remove(key)
        root.add_xrecord(key).reset(_to_codes(tags, _XREC_CODES))
        return len(rows)
    except Exception as exc:
        _set_error(f"Écriture de la table « {layer_name} » impossible : {exc}")
        return 0


def read_table_rows(doc) -> Dict[str, List[dict]]:
    """{layer key: [ {field: typed value} ]} for tables stored by write_table_rows."""
    out: Dict[str, List[dict]] = {}
    try:
        root = doc.rootdict
        for key in list(root.keys()):
            if not str(key).startswith(ROWS_KEY_PREFIX):
                continue
            obj = root.get(key)
            if obj is None or obj.dxftype() != "XRECORD":
                continue
            tags = _from_codes(obj.tags, _FROM_XREC)
            if not tags or tags[0] != (_S, ROWS_MAGIC):
                continue
            pairs = dict(_decode_pairs(_TagReader(tags[1:])))
            names = pairs.get("names") or []
            out[pairs.get("layer") or str(key)] = [dict(zip(names, r)) for r in (pairs.get("rows") or [])]
    except Exception as exc:
        _set_error(f"Lecture des tables sans géométrie impossible : {exc}")
    return out


def write_layer_schema(doc, layer_name: str, fields: QgsFields, source_info: dict) -> None:
    """
    Store the GIS field schema of ``layer_name`` in an XRECORD under the root
    dictionary (key ``QGIS_CAD_SUITE/<layer>``). Field order, kinds, provider
    type names, lengths, precisions, comments and aliases survive; BLOB
    fields are skipped. ``source_info`` (JSON-serialisable dict) is stored too;
    recognised keys: ``cad_layer`` or ``dxf_layer`` (DXF layer name),
    ``wkb_type`` or ``geometry_type`` (``QgsWkbTypes.displayString``),
    ``export_crs_authid``, ``crs_authid``, ``crs_wkt``, ``layer_id``.
    """
    try:
        ver = str(getattr(doc, "dxfversion", "AC1032"))
        if ver < "AC1015":
            _set_error("Le schéma SIG nécessite un DXF R2000 ou plus récent (XRECORD).")
            return
        ensure_appid(doc)
        field_rows = []
        for i in range(fields.count()):
            f = fields.at(i)
            kind = field_kind(f)
            if kind == "blob":
                continue
            alias = ""
            try:
                alias = f.alias() or ""
            except Exception:
                pass
            field_rows.append([
                f.name(), kind, f.typeName() or "", int(f.length()), int(f.precision()),
                f.comment() or "", alias,
            ])
        info = dict(source_info or {})
        info.setdefault("layer_name", layer_name)
        tags = [(_S, SCHEMA_MAGIC)] + _encode_pairs([
            ("layer", layer_name),
            ("source_info", json.dumps(info, ensure_ascii=False, default=str, sort_keys=True)),
            ("fields", field_rows),
        ])
        root = doc.rootdict
        key = _free_key(root, schema_key(layer_name), layer_name)
        xrec = root.get(key) if key in root else None
        if xrec is None or getattr(xrec, "dxftype", lambda: "")() != "XRECORD":
            if key in root:
                root.remove(key)
            xrec = root.add_xrecord(key)
        xrec.reset(_to_codes(tags, _XREC_CODES))
    except Exception as exc:
        _set_error(f"Écriture du schéma SIG « {layer_name} » impossible : {exc}")


def _parse_schema_record(xrec) -> Optional[Tuple[str, QgsFields, dict]]:
    tags = _from_codes(xrec.tags, _FROM_XREC)
    if not tags or tags[0] != (_S, SCHEMA_MAGIC):
        return None
    pairs = dict(_decode_pairs(_TagReader(tags[1:])))
    layer = pairs.get("layer") or ""
    try:
        info = json.loads(pairs.get("source_info") or "{}")
    except Exception:
        info = {}
    fields = QgsFields()
    for row in pairs.get("fields") or []:
        row = list(row) + [""] * (7 - len(row))
        name, kind, type_name, length, precision, comment, alias = row[:7]
        fld = make_field_of_kind(str(name), str(kind), str(type_name or ""), int(length or 0),
                                 int(precision or 0), str(comment or ""))
        if alias:
            try:
                fld.setAlias(str(alias))
            except Exception:
                pass
        fields.append(fld)
    return layer, fields, info


def read_layer_schemas(doc) -> Dict[str, Tuple[QgsFields, dict]]:
    """All stored GIS layer schemas: {layer_name: (QgsFields, source_info)}."""
    out: Dict[str, Tuple[QgsFields, dict]] = {}
    try:
        root = doc.rootdict
        for key in list(root.keys()):
            if not str(key).startswith(SCHEMA_KEY_PREFIX):
                continue
            obj = root.get(key)
            if obj is None or obj.dxftype() != "XRECORD":
                continue
            try:
                parsed = _parse_schema_record(obj)
            except Exception as exc:
                _set_error(f"Schéma SIG illisible ({key}) : {exc}")
                continue
            if parsed:
                layer, fields, info = parsed
                out[layer or str(key)[len(SCHEMA_KEY_PREFIX):]] = (fields, info)
    except Exception as exc:
        _set_error(f"Lecture des schémas SIG impossible : {exc}")
    return out


def attach_feature_xdata(entity, layer_name: str, feature: QgsFeature, uid: str) -> None:
    """
    Attach the feature identity and typed attributes to a DXF entity as XDATA
    (APPID ``QGIS_CAD_SUITE``). Call it after the entity was added to a layout
    (its handle is recorded so copies made in CAD are recognised). When the
    feature has a ``cad_uid`` field, the uid is also written into the feature
    object (the caller saves it to the layer when the layer is writable; see
    :func:`ensure_feature_uids`). Payloads above the AutoCAD 16 KiB XDATA limit
    go to an XRECORD in the entity extension dictionary.
    """
    try:
        doc = getattr(entity, "doc", None)
        if doc is not None:
            ensure_appid(doc)
        fields = feature.fields()
        uid_idx = fields.indexFromName(UID_FIELD)
        if uid_idx >= 0 and _is_null(feature.attribute(uid_idx)):
            try:
                feature.setAttribute(uid_idx, uid)
            except Exception:
                pass
        attrs = []
        for i in range(fields.count()):
            f = fields.at(i)
            if field_kind(f) == "blob":
                continue
            val = feature.attribute(i)
            if i == uid_idx and _is_null(val):
                val = uid
            attrs.append((f.name(), val))
        handle = ""
        try:
            handle = str(entity.dxf.handle or "")
        except Exception:
            pass
        header = [("__layer", str(layer_name)), ("__uid", str(uid)),
                  ("__fid", int(feature.id())), ("__h", handle)]
        body = _encode_pairs(attrs)
        tags = [(_S, XDATA_MAGIC)] + _encode_pairs(header)
        if _tags_bytes(tags) + _tags_bytes(body) > XDATA_BUDGET_BYTES:
            xdict = entity.get_extension_dict() if entity.has_extension_dict else entity.new_extension_dict()
            if ATTR_XRECORD in xdict:
                xdict.remove(ATTR_XRECORD)
            xrec = xdict.add_xrecord(ATTR_XRECORD)
            xrec.reset(_to_codes(body, _XREC_CODES))
            tags += _encode_pairs([("__ovf", True)])
        else:
            tags += body
        entity.set_xdata(APPID, _to_codes(tags, _XDATA_CODES))
    except Exception as exc:
        _set_error(f"XDATA non attachées à l'entité : {exc}")


def read_feature_xdata(entity) -> Optional[dict]:
    """
    Decode the bridge XDATA of an entity:
    ``{'layer', 'uid', 'fid', 'attrs': {name: typed value}, 'handle', 'is_copy'}``.
    ``is_copy`` is True when the entity handle differs from the one recorded at
    export (the entity was copied in CAD). None when the entity has none.
    """
    try:
        if not entity.has_xdata(APPID):
            return None
        tags = _from_codes(entity.get_xdata(APPID), _FROM_XDATA)
    except Exception:
        return None
    if not tags or tags[0] != (_S, XDATA_MAGIC):
        return None
    try:
        pairs = _decode_pairs(_TagReader(tags[1:]))
    except Exception as exc:
        _set_error(f"XDATA illisibles sur l'entité {getattr(entity.dxf, 'handle', '?')} : {exc}")
        return None
    meta, attrs = {}, {}
    for name, value in pairs:
        if name in ("__layer", "__uid", "__fid", "__h", "__ovf"):
            meta[name] = value
        else:
            attrs[name] = value
    if meta.get("__ovf"):
        try:
            if entity.has_extension_dict:
                xdict = entity.get_extension_dict()
                if ATTR_XRECORD in xdict:
                    body = _from_codes(xdict[ATTR_XRECORD].tags, _FROM_XREC)
                    attrs.update(dict(_decode_pairs(_TagReader(body))))
        except Exception as exc:
            _set_error(f"Attributs étendus illisibles : {exc}")
    handle = ""
    try:
        handle = str(entity.dxf.handle or "")
    except Exception:
        pass
    stored_h = str(meta.get("__h") or "")
    return {
        "layer": meta.get("__layer"),
        "uid": meta.get("__uid"),
        "fid": meta.get("__fid"),
        "attrs": attrs,
        "handle": handle,
        "is_copy": bool(stored_h and handle and stored_h.upper() != handle.upper()),
    }


def ensure_feature_uids(layer: QgsVectorLayer, add_field: bool = True) -> Dict[int, str]:
    """
    Make sure every feature of ``layer`` has a stable UUID in ``cad_uid``
    (adds the field when the provider allows it and ``add_field`` is True;
    writes directly through the data provider). Returns {fid: uid}; when the
    layer is read-only, UUIDs are generated in memory only.
    """
    out: Dict[int, str] = {}
    if layer is None or not layer.isValid():
        return out
    pr = layer.dataProvider()
    idx = layer.fields().indexFromName(UID_FIELD)
    caps = pr.capabilities()
    try:
        from qgis.core import QgsVectorDataProvider as VDP
        cap_add = getattr(VDP, "AddAttributes", None)
        cap_chg = getattr(VDP, "ChangeAttributeValues", None)
        if cap_add is None:
            from qgis.core import Qgis
            cap_add = Qgis.VectorProviderCapability.AddAttributes
            cap_chg = Qgis.VectorProviderCapability.ChangeAttributeValues
        can_add = bool(caps & cap_add)
        can_chg = bool(caps & cap_chg)
    except Exception:
        can_add = can_chg = False
    if idx < 0 and add_field and can_add and not layer.isEditable():
        if pr.addAttributes([make_field_of_kind(UID_FIELD, "string", "", 36)]):
            layer.updateFields()
            idx = layer.fields().indexFromName(UID_FIELD)
    changes = {}
    for f in layer.getFeatures():
        val = f.attribute(idx) if idx >= 0 else None
        if _is_null(val) or str(val) == "":
            val = str(uuid.uuid4())
            if idx >= 0:
                changes[f.id()] = {idx: val}
        out[f.id()] = str(val)
    if changes and can_chg and not layer.isEditable():
        pr.changeAttributeValues(changes)
        layer.reload()
    return out


# --------------------------------------------------------------------------
# Geometry: cad_geometry.dxf_to_qgs when available, private fallback otherwise
# --------------------------------------------------------------------------
def _dxf_to_qgs(entity, keep_curves: bool = True) -> Optional[QgsGeometry]:
    try:
        from . import cad_geometry
        fn = getattr(cad_geometry, "dxf_to_qgs", None)
    except Exception:
        fn = None
    if fn is not None:
        try:
            g = fn(entity, keep_curves=keep_curves)
            if g is not None:
                return g
        except Exception:
            pass
    return _fallback_dxf_to_qgs(entity, keep_curves)


def _arc_mid(p1, p2, bulge):
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    chord = math.hypot(dx, dy)
    if chord == 0:
        return None
    s = bulge * chord / 2.0
    mx, my = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
    return (mx + s * dy / chord, my - s * dx / chord)


def _bulged_curve(pts, closed, keep_curves, z=None):
    """pts: [(x, y, bulge)] -> QgsCurve (CompoundCurve when arcs are kept)."""
    from qgis.core import QgsCircularString, QgsCompoundCurve, QgsLineString, QgsPoint

    def P(x, y):
        return QgsPoint(x, y, z) if z is not None else QgsPoint(x, y)

    seq = list(pts)
    if closed and seq and (seq[0][0], seq[0][1]) != (seq[-1][0], seq[-1][1]):
        seq.append((seq[0][0], seq[0][1], 0.0))
    has_arc = any(abs(b) > 1e-12 for _x, _y, b in seq[:-1])
    if not has_arc:
        return QgsLineString([P(x, y) for x, y, _b in seq])
    if keep_curves:
        cc = QgsCompoundCurve()
        run = [P(seq[0][0], seq[0][1])]
        for i in range(len(seq) - 1):
            x1, y1, b = seq[i]
            x2, y2 = seq[i + 1][0], seq[i + 1][1]
            if abs(b) > 1e-12:
                if len(run) > 1:
                    cc.addCurve(QgsLineString(run))
                mid = _arc_mid((x1, y1), (x2, y2), b)
                cc.addCurve(QgsCircularString(P(x1, y1), P(*mid), P(x2, y2)))
                run = [P(x2, y2)]
            else:
                run.append(P(x2, y2))
        if len(run) > 1:
            cc.addCurve(QgsLineString(run))
        return cc
    out = [P(seq[0][0], seq[0][1])]
    for i in range(len(seq) - 1):
        x1, y1, b = seq[i]
        x2, y2 = seq[i + 1][0], seq[i + 1][1]
        if abs(b) > 1e-12:
            mid = _arc_mid((x1, y1), (x2, y2), b)
            arc = QgsCircularString(P(x1, y1), P(*mid), P(x2, y2)).curveToLine()
            for k in range(1, arc.numPoints()):
                out.append(arc.pointN(k))
        else:
            out.append(P(x2, y2))
    return QgsLineString(out)


def _fallback_dxf_to_qgs(entity, keep_curves: bool = True) -> Optional[QgsGeometry]:
    from qgis.core import QgsCircularString, QgsLineString, QgsPoint, QgsCurvePolygon
    t = entity.dxftype()
    try:
        if t == "POINT":
            x, y, z = entity.dxf.location
            return QgsGeometry(QgsPoint(x, y, z) if z else QgsPoint(x, y))
        if t == "INSERT":
            x, y, z = entity.dxf.insert
            return QgsGeometry(QgsPoint(x, y, z) if z else QgsPoint(x, y))
        if t == "LINE":
            s, e = entity.dxf.start, entity.dxf.end
            if s.z or e.z:
                return QgsGeometry(QgsLineString([QgsPoint(*s), QgsPoint(*e)]))
            return QgsGeometry(QgsLineString([QgsPoint(s.x, s.y), QgsPoint(e.x, e.y)]))
        if t == "LWPOLYLINE":
            pts = [(p[0], p[1], p[2]) for p in entity.get_points("xyb")]
            elev = float(entity.dxf.get("elevation", 0.0) or 0.0)
            return QgsGeometry(_bulged_curve(pts, entity.closed, keep_curves, elev if elev else None))
        if t == "POLYLINE":
            verts = list(entity.vertices)
            is3d = entity.is_3d_polyline
            if is3d:
                pts = [QgsPoint(*v.dxf.location) for v in verts]
                if entity.is_closed and pts:
                    pts.append(QgsPoint(pts[0]))
                return QgsGeometry(QgsLineString(pts))
            pts = [(v.dxf.location.x, v.dxf.location.y, float(v.dxf.get("bulge", 0) or 0)) for v in verts]
            return QgsGeometry(_bulged_curve(pts, entity.is_closed, keep_curves))
        if t in ("CIRCLE", "ARC"):
            c, r = entity.dxf.center, entity.dxf.radius
            if t == "CIRCLE":
                a0, a1 = 0.0, 360.0
            else:
                a0, a1 = entity.dxf.start_angle, entity.dxf.end_angle
                if a1 <= a0:
                    a1 += 360.0
            am = (a0 + a1) / 2.0

            def pt(a):
                return QgsPoint(c.x + r * math.cos(math.radians(a)), c.y + r * math.sin(math.radians(a)))
            if t == "CIRCLE":
                cs = QgsCircularString()
                cs.setPoints([pt(0), pt(180), pt(0)])
            else:
                cs = QgsCircularString(pt(a0), pt(am), pt(a1))
            return QgsGeometry(cs if keep_curves else cs.curveToLine())
        if t == "HATCH":
            rings = []
            for path in entity.paths:
                if hasattr(path, "vertices"):
                    pts = [(v[0], v[1], v[2] if len(v) > 2 else 0.0) for v in path.vertices]
                    rings.append(_bulged_curve(pts, True, keep_curves))
                elif hasattr(path, "edges"):
                    coords = []
                    for edge in path.edges:
                        if hasattr(edge, "start") and hasattr(edge, "end"):
                            coords.append(QgsPoint(edge.start[0], edge.start[1]))
                    if len(coords) > 2:
                        coords.append(QgsPoint(coords[0]))
                        rings.append(QgsLineString(coords))
            if not rings:
                return None
            rings.sort(key=lambda r: -abs(QgsGeometry(_ring_polygon(r)).area()))
            poly = QgsCurvePolygon()
            poly.setExteriorRing(rings[0].clone())
            for r in rings[1:]:
                poly.addInteriorRing(r.clone())
            return QgsGeometry(poly)
    except Exception:
        return None
    return None


# --------------------------------------------------------------------------
# Georeferencing (cad_georef.read_georef when available)
# --------------------------------------------------------------------------
class _PlainGeoRef:
    def __init__(self):
        self.crs = None
        self.source = "none"
        self.confidence = 0.0
        self.insunits = 0
        self.unit_scale = 1.0
        self.offset = (0.0, 0.0)
        self.notes = []


def _read_georef(dxf_path: str, doc=None):
    try:
        from . import cad_georef
        fn_doc = getattr(cad_georef, "read_georef_from_doc", None)
        if doc is not None and fn_doc is not None:
            g = fn_doc(doc, dxf_path, use_heuristics=True)   # no second parse of the file
            if g is not None:
                return g
        fn = getattr(cad_georef, "read_georef", None)
        if fn is not None:
            g = fn(dxf_path)
            if g is not None:
                return g
    except Exception:
        pass
    return _PlainGeoRef()


class _Placement:
    """drawing coords -> target layer coords (unit scale, local offset, CRS)."""

    def __init__(self, georef, target_crs: Optional[QgsCoordinateReferenceSystem]):
        self.scale = float(getattr(georef, "unit_scale", 1.0) or 1.0)
        off = getattr(georef, "offset", (0.0, 0.0)) or (0.0, 0.0)
        self.dx, self.dy = float(off[0]), float(off[1])
        src = getattr(georef, "crs", None)
        self.src_crs = src if (src is not None and src.isValid()) else None
        self.xform = None
        if self.src_crs is not None and target_crs is not None and target_crs.isValid() \
                and self.src_crs != target_crs:
            self.xform = QgsCoordinateTransform(self.src_crs, target_crs, QgsProject.instance())

    def apply(self, geom: QgsGeometry) -> QgsGeometry:
        g = QgsGeometry(geom)
        if self.scale != 1.0 or self.dx or self.dy:
            from qgis.PyQt.QtGui import QTransform
            t = QTransform(self.scale, 0.0, 0.0, self.scale, self.dx, self.dy)
            try:
                g.transform(t, 0.0, self.scale)
            except TypeError:
                g.transform(t)
        if self.xform is not None:
            g.transform(self.xform)
        return g


# --------------------------------------------------------------------------
# Assembly of entity geometries into one feature geometry
# --------------------------------------------------------------------------
def _ring_polygon(ring):
    from qgis.core import QgsCurvePolygon, QgsPolygon
    if ring.hasCurvedSegments():
        p = QgsCurvePolygon()
        p.setExteriorRing(ring.clone())
        return p
    p = QgsPolygon()
    p.setExteriorRing(_as_linestring(ring))
    return p


def _as_linestring(curve):
    from qgis.core import QgsLineString
    if isinstance(curve, QgsLineString):
        return curve.clone()
    return curve.curveToLine()


def _parts(geom: QgsGeometry) -> list:
    """Single-part abstract geometries (clones) of a geometry."""
    if geom is None or geom.isEmpty():
        return []
    ag = geom.constGet()
    if hasattr(ag, "numGeometries"):
        return [ag.geometryN(i).clone() for i in range(ag.numGeometries())]
    return [ag.clone()]


def _geom_family(wkb) -> str:
    gt = QgsWkbTypes.geometryType(wkb)
    name = str(gt).split(".")[-1].lower()
    code = _type_code(gt)
    if "point" in name or code == 0:
        return "point"
    if "line" in name or code == 1:
        return "line"
    if "polygon" in name or code == 2:
        return "polygon"
    return "unknown"


def _assemble(geoms: List[QgsGeometry], family: str, tol: float) -> List[QgsGeometry]:
    """
    Combine converted entity geometries into feature geometries of ``family``
    ('point' | 'line' | 'polygon'). Polygon rings are nested by containment
    (even depth = shell, odd depth = hole), so a polygon with holes exported as
    one closed polyline per ring comes back with its holes.
    Returns a list of single-part geometries.
    """
    from qgis.core import QgsCurvePolygon, QgsPolygon
    out: List[QgsGeometry] = []
    if family == "point":
        for g in geoms:
            for p in _parts(g):
                if QgsWkbTypes.flatType(p.wkbType()) == QgsWkbTypes.flatType(_wkb("Point")):
                    out.append(QgsGeometry(p))
        return out
    if family == "line":
        for g in geoms:
            for p in _parts(g):
                if hasattr(p, "exteriorRing"):
                    ext = p.exteriorRing()
                    if ext is not None:
                        out.append(QgsGeometry(ext.clone()))
                elif hasattr(p, "isClosed"):
                    out.append(QgsGeometry(p))
        return out
    # polygons: collect rings
    rings = []
    for g in geoms:
        for p in _parts(g):
            if hasattr(p, "exteriorRing"):
                if p.exteriorRing() is not None:
                    rings.append(p.exteriorRing().clone())
                for k in range(p.numInteriorRings()):
                    rings.append(p.interiorRing(k).clone())
            elif hasattr(p, "isClosed"):
                if p.numPoints() < 3:
                    continue
                if not p.isClosed():
                    s, e = p.startPoint(), p.endPoint()
                    if math.hypot(s.x() - e.x(), s.y() - e.y()) > max(tol, 1e-9):
                        continue
                rings.append(p)
    if not rings:
        return out
    eps = max(tol, 1e-9)
    items, boxes = [], []
    for r in rings:
        pg = QgsGeometry(_ring_polygon(r))
        area = abs(pg.area())
        if area <= 0:
            continue
        bb = pg.boundingBox()
        box = (bb.xMinimum(), bb.yMinimum(), bb.xMaximum(), bb.yMaximum())
        dup = False
        for (_r2, pg2, a2), b2 in zip(items, boxes):
            # cheap bbox/area filters first: Hausdorff only for real duplicate candidates
            if abs(a2 - area) <= eps * max(1.0, area) and all(abs(u - v) <= eps for u, v in zip(box, b2)) \
                    and (_same_vertices(_r2, r, eps) or pg2.hausdorffDistance(pg) <= eps):
                dup = True
                break
        if not dup:
            items.append((r, pg, area))
            boxes.append(box)
    if not items:
        return out
    order = sorted(range(len(items)), key=lambda k: -items[k][2])
    items = [items[k] for k in order]
    boxes = [boxes[k] for k in order]
    depth, parent = [0] * len(items), [-1] * len(items)
    for i in range(len(items)):
        bi = boxes[i]
        # items are sorted by decreasing area: the first container found walking
        # backwards is the smallest one; bbox inclusion is checked before GEOS
        for j in range(i - 1, -1, -1):
            bj = boxes[j]
            if bj[0] > bi[0] + eps or bj[1] > bi[1] + eps or bj[2] < bi[2] - eps or bj[3] < bi[3] - eps:
                continue
            if items[j][2] > items[i][2] and items[j][1].contains(items[i][1]):
                parent[i] = j
                depth[i] = depth[j] + 1
                break
    shells = {}
    for i, (r, _pg, _a) in enumerate(items):
        if depth[i] % 2 == 0:
            shells[i] = [r]
    for i, (r, _pg, _a) in enumerate(items):
        if depth[i] % 2 == 1 and parent[i] in shells:
            shells[parent[i]].append(r)
    for i in sorted(shells):
        ring_list = shells[i]
        if any(r.hasCurvedSegments() for r in ring_list):
            poly = QgsCurvePolygon()
            poly.setExteriorRing(ring_list[0].clone())
            for h in ring_list[1:]:
                poly.addInteriorRing(h.clone())
        else:
            poly = QgsPolygon()
            poly.setExteriorRing(_as_linestring(ring_list[0]))
            for h in ring_list[1:]:
                poly.addInteriorRing(_as_linestring(h))
        out.append(QgsGeometry(poly))
    # Prefer cad_geometry.curves_to_polygon (exact curve rings) when it agrees with
    # the exact containment nesting above; its fixed 1e-3 segmentization can
    # mis-nest tiny rings (e.g. coordinates in degrees).
    if not any(r.hasCurvedSegments() for r, _pg, _a in items):
        return out   # linear rings: the nesting above is already exact
    try:
        from . import cad_geometry
        c2p = getattr(cad_geometry, "curves_to_polygon", None)
        if c2p is not None:
            pg = c2p([r for r, _pg, _a in items], keep_curves=True)
            got = _parts(pg) if pg is not None else []

            def shape(geoms):
                return sorted((p.numInteriorRings(), round(abs(QgsGeometry(p.clone()).area()), 12))
                              for p in geoms)
            if got and shape(got) == shape([g.constGet() for g in out]):
                return [QgsGeometry(p) for p in got]
    except Exception:
        pass
    return out


def _same_vertices(a, b, eps: float) -> bool:
    """Same ring vertex by vertex (cheap duplicate test before Hausdorff)."""
    try:
        if a.nCoordinates() != b.nCoordinates() or a.hasCurvedSegments() != b.hasCurvedSegments():
            return False
        for p, q in zip(a.vertices(), b.vertices()):
            if abs(p.x() - q.x()) > eps or abs(p.y() - q.y()) > eps:
                return False
        return True
    except Exception:
        return False


def _wkb(name: str):
    try:
        from ..compat import wkb_type
        return wkb_type(name)
    except Exception:
        return getattr(QgsWkbTypes, name)


def _combine(parts: List[QgsGeometry], family: str) -> Optional[QgsGeometry]:
    from qgis.core import (QgsMultiCurve, QgsMultiLineString, QgsMultiPoint,
                           QgsMultiPolygon, QgsMultiSurface)
    if not parts:
        return None
    if len(parts) == 1:
        return QgsGeometry(parts[0])
    curved = any(p.constGet().hasCurvedSegments() for p in parts)
    if family == "point":
        coll = QgsMultiPoint()
    elif family == "line":
        coll = QgsMultiCurve() if curved else QgsMultiLineString()
    else:
        coll = QgsMultiSurface() if curved else QgsMultiPolygon()
    for p in parts:
        part = p.constGet().clone()
        if family == "line" and not curved:
            part = _as_linestring(part)
        coll.addGeometry(part)
    return QgsGeometry(coll)


def _coerce(geom: Optional[QgsGeometry], wkb) -> List[QgsGeometry]:
    if geom is None or geom.isEmpty():
        return []
    try:
        res = [g for g in geom.coerceToType(wkb) if g is not None and not g.isEmpty()]
    except Exception:
        res = [QgsGeometry(geom)]
    # DXF stores no Z for a constant elevation of 0 (and never M): put the
    # dimensions of the stored/target WKB type back so wkbType round-trips.
    for g in res:
        try:
            if QgsWkbTypes.hasZ(wkb) and not QgsWkbTypes.hasZ(g.wkbType()):
                g.get().addZValue(0.0)
            if QgsWkbTypes.hasM(wkb) and not QgsWkbTypes.hasM(g.wkbType()):
                g.get().addMValue(0.0)
        except Exception:
            pass
    return res


def _geoms_close(a: QgsGeometry, b: QgsGeometry, tol: float) -> bool:
    """Tolerance-based geometric equality (vertex-wise, then Hausdorff fallback)."""
    if a is None or b is None:
        return a is None and b is None
    if a.isEmpty() or b.isEmpty():
        return a.isEmpty() and b.isEmpty()
    va, vb = list(a.vertices()), list(b.vertices())
    if len(va) == len(vb):
        same = True
        for p, q in zip(va, vb):
            if abs(p.x() - q.x()) > tol or abs(p.y() - q.y()) > tol:
                same = False
                break
            if p.is3D() and q.is3D() and abs(p.z() - q.z()) > tol:
                same = False
                break
        if same and QgsWkbTypes.flatType(QgsWkbTypes.curveType(a.wkbType())) == \
                QgsWkbTypes.flatType(QgsWkbTypes.curveType(b.wkbType())):
            return True
        if same and a.constGet().hasCurvedSegments() == b.constGet().hasCurvedSegments():
            return True
    try:
        la, lb = QgsGeometry(a.constGet().segmentize()), QgsGeometry(b.constGet().segmentize())
        return la.hausdorffDistance(lb) <= tol and lb.hausdorffDistance(la) <= tol
    except Exception:
        return False


# --------------------------------------------------------------------------
# Reading a drawing
# --------------------------------------------------------------------------
def _open_drawing(path: str):
    """(ezdxf document, DXF path actually read) or (None, None). DWG goes through ODA."""
    ezdxf = _ezdxf()
    if ezdxf is None:
        return None, None
    import os
    src = path
    if str(path).lower().endswith(".dwg"):
        try:
            from .cad_import_export import CadInteropManager
            src = CadInteropManager.convert_dwg_to_dxf(path)
        except Exception as exc:
            _set_error(f"Conversion DWG impossible : {exc}")
            return None, None
        if not src:
            _set_error("Conversion DWG -> DXF impossible (ODA File Converter requis).")
            return None, None
    if not os.path.isfile(src):
        _set_error(f"Fichier DXF introuvable : {src}")
        return None, None
    try:
        return ezdxf.readfile(src), src
    except Exception:
        try:
            from ezdxf import recover
            doc, _auditor = recover.readfile(src)
            return doc, src
        except Exception as exc:
            _set_error(f"Lecture du DXF impossible : {exc}")
            return None, None


_GEOM_TYPES = {"POINT", "INSERT", "LINE", "LWPOLYLINE", "POLYLINE", "CIRCLE", "ARC", "ELLIPSE",
               "SPLINE", "HATCH", "SOLID", "3DFACE"}


def _scan(doc) -> list:
    """[(entity, xdata or None)] for modelspace entities (geometric or carrying bridge XDATA)."""
    out = []
    for e in doc.modelspace():
        xd = read_feature_xdata(e)
        if xd is None and e.dxftype() not in _GEOM_TYPES:
            out.append((e, None))
            continue
        out.append((e, xd))
    return out


_BLOCK_CACHE: Dict[tuple, List[QgsGeometry]] = {}


def _block_geoms(doc, name: str, family: str, keep_curves: bool, depth: int) -> Optional[List[QgsGeometry]]:
    """Geometries of a block definition in block coordinates (cached per drawing)."""
    key = (id(doc), name, family, keep_curves)
    if key in _BLOCK_CACHE:
        return _BLOCK_CACHE[key]
    try:
        blk = doc.blocks.get(name)
    except Exception:
        blk = None
    if blk is None:
        return None
    out: List[QgsGeometry] = []
    for v in blk:
        vt = v.dxftype()
        if vt == "INSERT":
            out.extend(_entity_geoms(v, family, keep_curves, depth + 1))
        elif vt in _GEOM_TYPES:
            g = _dxf_to_qgs(v, keep_curves)
            if g is not None and not g.isEmpty():
                out.append(g)
    _BLOCK_CACHE[key] = out
    return out


def _insert_affine(entity):
    """(QTransform, z scale, z offset) of a planar INSERT with uniform XY scale, else None."""
    try:
        if entity.dxf.get("row_count", 1) > 1 or entity.dxf.get("column_count", 1) > 1:
            return None
        ext = entity.dxf.get("extrusion", (0.0, 0.0, 1.0))
        if abs(ext[0]) > 1e-12 or abs(ext[1]) > 1e-12 or ext[2] <= 0:
            return None
        m = entity.matrix44()
        ux, uy, uz, o = m.get_row(0), m.get_row(1), m.get_row(2), m.get_row(3)
        if abs(ux[2]) > 1e-12 or abs(uy[2]) > 1e-12 or abs(uz[0]) > 1e-12 or abs(uz[1]) > 1e-12:
            return None
        sx, sy = math.hypot(ux[0], ux[1]), math.hypot(uy[0], uy[1])
        # arcs stay circular only under a similarity (uniform scale, rotation, mirror)
        if abs(sx - sy) > 1e-9 * max(1.0, sx) or abs(ux[0] * uy[0] + ux[1] * uy[1]) > 1e-9 * max(1.0, sx * sy):
            return None
        from qgis.PyQt.QtGui import QTransform
        return QTransform(ux[0], ux[1], uy[0], uy[1], o[0], o[1]), uz[2], o[2]
    except Exception:
        return None


def _entity_geoms(entity, family: Optional[str], keep_curves: bool = True, depth: int = 0) -> List[QgsGeometry]:
    """
    Drawing-coordinate geometries of one entity for a target ``family``.
    An INSERT is its insertion point for point layers; for line / polygon
    layers its block content is exploded: each block definition is converted
    once (cached) and placed with the INSERT matrix; non-uniform scaling,
    MINSERT arrays or 3D extrusions use ezdxf ``virtual_entities()``. No hidden
    exploded copy is needed in the drawing.
    """
    if entity.dxftype() == "INSERT" and family in ("line", "polygon") and depth < 8:
        out: List[QgsGeometry] = []
        aff = _insert_affine(entity)
        base = _block_geoms(entity.doc, entity.dxf.name, family, keep_curves, depth) \
            if aff is not None and getattr(entity, "doc", None) is not None else None
        if base is not None:
            t, zs, zo = aff
            for g0 in base:
                g = QgsGeometry(g0)
                try:
                    g.transform(t, zo, zs)
                except TypeError:
                    g.transform(t)
                out.append(g)
        else:
            try:
                vents = list(entity.virtual_entities())
            except Exception:
                vents = []
            for v in vents:
                vt = v.dxftype()
                if vt == "INSERT":
                    out.extend(_entity_geoms(v, family, keep_curves, depth + 1))
                elif vt in _GEOM_TYPES:
                    g = _dxf_to_qgs(v, keep_curves)
                    if g is not None and not g.isEmpty():
                        out.append(g)
        if out:
            return out
    g = _dxf_to_qgs(entity, keep_curves)
    return [g] if g is not None and not g.isEmpty() else []


def _wkb_from_info(info: dict):
    val = (info or {}).get("wkb_type") or (info or {}).get("geometry_type")
    if val in (None, ""):
        return None
    try:
        if isinstance(val, int) or (isinstance(val, str) and val.isdigit()):
            from qgis.core import Qgis
            scope = getattr(Qgis, "WkbType", None)
            return scope(int(val)) if scope is not None else QgsWkbTypes.Type(int(val))
        w = QgsWkbTypes.parseType(str(val))
        if _type_code(w) == 0:
            return None
        return w
    except Exception:
        return None


def _infer_wkb(geoms: List[QgsGeometry]):
    fam_count = {"point": 0, "line": 0, "polygon": 0}
    multi = curved = has_z = False
    for g in geoms:
        fam = _geom_family(g.wkbType())
        if fam in fam_count:
            fam_count[fam] += 1
        multi = multi or QgsWkbTypes.isMultiType(g.wkbType())
        curved = curved or g.constGet().hasCurvedSegments()
        has_z = has_z or QgsWkbTypes.hasZ(g.wkbType())
    fam = max(fam_count, key=lambda k: fam_count[k])
    name = {"point": "Point", "line": "CompoundCurve" if curved else "LineString",
            "polygon": "CurvePolygon" if curved else "Polygon"}[fam]
    if multi and fam == "point":
        name = "MultiPoint"
    elif multi:
        name = {"CompoundCurve": "MultiCurve", "LineString": "MultiLineString",
                "CurvePolygon": "MultiSurface", "Polygon": "MultiPolygon"}[name]
    w = QgsWkbTypes.parseType(name)
    return QgsWkbTypes.addZ(w) if has_z else w


def _crs_from_info(info: dict) -> Optional[QgsCoordinateReferenceSystem]:
    for key in ("export_crs_authid", "crs_authid", "crs_wkt", "crs"):
        val = (info or {}).get(key)
        if not val:
            continue
        crs = QgsCoordinateReferenceSystem.fromWkt(val) if key == "crs_wkt" else QgsCoordinateReferenceSystem(str(val))
        if crs.isValid():
            return crs
    return None


def _entity_anchor(entity):
    """(dxftype, vertex count, x, y of first vertex) in drawing coordinates, or None."""
    g = _dxf_to_qgs(entity, True)
    if g is None or g.isEmpty():
        return None
    vs = list(g.vertices())
    if not vs:
        return None
    return entity.dxftype(), len(vs), vs[0].x(), vs[0].y()


def _copy_batches(copies: list, originals: list) -> List[list]:
    """
    Split the entities copied in CAD from one feature into copy operations:
    entities sharing the same displacement from their matching original
    (same entity type and vertex count) were copied together and form ONE new
    feature. Copies that match no original form one batch.
    """
    if not copies:
        return []
    orig = [a for a in (_entity_anchor(e) for e, _x in originals) if a is not None]
    cands = []
    counts: Dict[tuple, int] = {}
    for e, _x in copies:
        a = _entity_anchor(e)
        keys = set()
        if a is not None:
            for o in orig:
                if o[0] == a[0] and o[1] == a[1]:
                    keys.add((round((a[2] - o[2]) * 1e6), round((a[3] - o[3]) * 1e6)))
        for k in keys:
            counts[k] = counts.get(k, 0) + 1
        cands.append(keys)
    batches: Dict[object, list] = {}
    for item, keys in zip(copies, cands):
        key = max(keys, key=lambda k: (counts[k], k)) if keys else "sans_origine"
        batches.setdefault(key, []).append(item)
    return list(batches.values())


def _cad_layer_of(info: dict) -> Optional[str]:
    """DXF layer of a source layer from its schema info ('cad_layer' or 'dxf_layer')."""
    for key in ("cad_layer", "dxf_layer"):
        val = (info or {}).get(key)
        if val:
            return str(val)
    return None


def _feature_family_geom(geom: QgsGeometry, family: str) -> bool:
    return geom is not None and not geom.isEmpty() and (
        _geom_family(geom.wkbType()) == family
        or (family == "polygon" and _geom_family(geom.wkbType()) == "line")
        or (family == "line" and _geom_family(geom.wkbType()) == "polygon"))


def restore_gis_layers(dxf_path: str, crs: Optional[QgsCoordinateReferenceSystem] = None,
                       keep_curves: bool = True) -> List[QgsVectorLayer]:
    """
    Rebuild the source GIS layers of a DXF/DWG written with bridge XDATA:
    one memory layer per source layer, original name, schema (field order and
    types), typed values (NULL stays NULL), geometry type, CRS and true
    coordinates (unit scale / local offset from the georeferencing).
    Entities of the same uid are merged (rings nested into polygons with
    holes, parts into multi-geometries). Entities without XDATA drawn on a
    source layer's CAD layer are added with NULL attributes.
    """
    doc, src = _open_drawing(dxf_path)
    if doc is None:
        return []
    _BLOCK_CACHE.clear()
    georef = _read_georef(src, doc)
    schemas = read_layer_schemas(doc)
    tables = read_table_rows(doc)
    scanned = _scan(doc)

    groups: Dict[str, Dict[str, list]] = {}
    cad_layers: Dict[str, set] = {}
    for ent, xd in scanned:
        if not xd or not xd.get("layer"):
            continue
        lname = xd["layer"]
        groups.setdefault(lname, {}).setdefault(str(xd.get("uid")), []).append((ent, xd))
        cad_layers.setdefault(lname, set()).add(ent.dxf.layer)
    for lname in tables:
        groups.setdefault(lname, {})
    for lname, (_f, info) in schemas.items():
        groups.setdefault(lname, {})
        if _cad_layer_of(info):
            cad_layers.setdefault(lname, set()).add(_cad_layer_of(info))

    layers: List[QgsVectorLayer] = []
    for lname, by_uid in groups.items():
        fields, info = schemas.get(lname, (None, {}))
        target_crs = crs if (crs is not None and crs.isValid()) else (
            getattr(georef, "crs", None) if getattr(georef, "crs", None) is not None
            and georef.crs.isValid() else _crs_from_info(info))
        placement = _Placement(georef, target_crs)
        tol = 1e-9 * max(1.0, placement.scale)
        hint = _wkb_from_info(info)
        fam_hint = _geom_family(hint) if hint is not None else None
        records = []   # (geometry list, attrs dict)
        for uid, items in by_uid.items():
            originals = [(e, x) for e, x in items if not x["is_copy"]]
            copies = [(e, x) for e, x in items if x["is_copy"]]
            batches = [(originals, False)] + [(b, True) for b in _copy_batches(copies, originals)]
            for batch, is_copy in batches:
                if not batch:
                    continue
                geoms = []
                for e, _x in batch:
                    if e.dxftype() == "HATCH" and any(o.dxftype() != "HATCH" for o, _ in batch):
                        continue
                    for g in _entity_geoms(e, fam_hint, keep_curves):
                        geoms.append(placement.apply(g))
                records.append((geoms, dict(batch[0][1]["attrs"]), is_copy))
        # entities without XDATA on the CAD layer(s) of this source layer
        layer_set = cad_layers.get(lname, set())
        for ent, xd in scanned:
            if xd is None and ent.dxf.layer in layer_set and ent.dxftype() in _GEOM_TYPES:
                gl = _entity_geoms(ent, fam_hint, keep_curves)
                if gl:
                    records.append(([placement.apply(g) for g in gl], {}, True))
        wkb = _wkb_from_info(info)
        if wkb is None:
            all_geoms = [g for gl, _a, _c in records for g in gl]
            if not all_geoms:
                if fields is None:
                    continue
                wkb = _wkb("NoGeometry")
            else:
                wkb = _infer_wkb(all_geoms)
        if fields is None:
            fields = QgsFields()
            seen = {}
            for _g, attrs, _c in records:
                for k, v in attrs.items():
                    if k not in seen and not _is_null(v):
                        seen[k] = v
            for _g, attrs, _c in records:
                for k in attrs:
                    seen.setdefault(k, None)
            for k, v in seen.items():
                kind = "string"
                if isinstance(v, bool):
                    kind = "bool"
                elif isinstance(v, int):
                    kind = "int" if _INT32_MIN <= v <= _INT32_MAX else "int64"
                elif isinstance(v, float):
                    kind = "double"
                elif type(v).__name__ in ("QDate", "QDateTime", "QTime"):
                    kind = {"QDate": "date", "QDateTime": "datetime", "QTime": "time"}[type(v).__name__]
                fields.append(make_field_of_kind(k, kind))
        disp = QgsWkbTypes.displayString(wkb)
        display = str((info or {}).get("layer_name") or lname)
        vl = QgsVectorLayer(disp if disp and disp != "NoGeometry" else "None", display, "memory")
        if target_crs is not None and target_crs.isValid() and disp and disp != "NoGeometry":
            vl.setCrs(target_crs)
        pr = vl.dataProvider()
        pr.addAttributes([fields.at(i) for i in range(fields.count())])
        vl.updateFields()
        lf = vl.fields()
        kinds = [field_kind(lf.at(i)) for i in range(lf.count())]
        family = _geom_family(wkb)
        multi = QgsWkbTypes.isMultiType(wkb)
        feats = []
        for geoms, attrs, is_copy in records:
            parts = _assemble(geoms, family, tol) if family in ("point", "line", "polygon") else []
            if multi or not is_copy:
                geom_list = [_combine(parts, family)] if parts else [None]
            else:
                geom_list = parts or [None]
            for g in geom_list:
                feat = QgsFeature(lf)
                for i in range(lf.count()):
                    name = lf.at(i).name()
                    if name in attrs:
                        feat.setAttribute(i, coerce_to_kind(attrs[name], kinds[i]))
                if g is not None:
                    coerced = _coerce(g, wkb)
                    if coerced:
                        feat.setGeometry(coerced[0])
                feats.append(feat)
        for row in tables.get(lname, []):
            feat = QgsFeature(lf)
            for i in range(lf.count()):
                name = lf.at(i).name()
                if name in row:
                    feat.setAttribute(i, coerce_to_kind(row[name], kinds[i]))
            feats.append(feat)
        pr.addFeatures(feats)
        vl.updateExtents()
        layers.append(vl)
    return layers


# --------------------------------------------------------------------------
# Sync CAD edits back into the GIS layer
# --------------------------------------------------------------------------
def _layer_name_in_drawing(gis_layer: QgsVectorLayer, schemas: dict, scanned: list,
                           layer_name: Optional[str]) -> Optional[str]:
    if layer_name:
        return layer_name
    names = set(schemas) | {x["layer"] for _e, x in scanned if x and x.get("layer")}
    for n, (_f, info) in schemas.items():
        if info.get("layer_id") and info.get("layer_id") == gis_layer.id():
            return n
    if gis_layer.name() in names:
        return gis_layer.name()
    if len(names) == 1:
        return next(iter(names))
    return None


def sync_from_cad(gis_layer: QgsVectorLayer, dxf_path: str, apply: bool = True,
                  delete_missing: bool = False, tolerance: float = 1e-6,
                  layer_name: Optional[str] = None, keep_curves: bool = True):
    """
    Apply the edits made in CAD to ``gis_layer`` (matched by uid).

    * geometry moved/reshaped (beyond ``tolerance`` in layer units, after unit
      scale, local offset and CRS transform) -> geometry updated;
    * XDATA attribute values edited -> attributes updated;
    * entity without uid on the layer's CAD layer -> new feature (default/NULL
      attributes); an entity COPIED in CAD (XDATA with a foreign handle) ->
      new feature with the copied attributes and a fresh uid;
    * uid missing from the drawing -> conflict (deleted only if ``delete_missing``).

    ``apply=True``: everything happens inside ONE edit command (one undo
    reverts it all); editing is started if needed and left open, uncommitted.
    ``apply=False``: dry run, same summary, the layer is not touched.
    Returns a :class:`SyncSummary` (extra keys: geometry_updated,
    attributes_updated, deleted, dry_run).
    """
    from .cad_import_export import SyncSummary
    summary = SyncSummary()

    def finish(geo_n=0, att_n=0, deleted=0):
        for k, v in (("geometry_updated", geo_n), ("attributes_updated", att_n),
                     ("deleted", deleted), ("dry_run", not apply)):
            summary[k] = v
            setattr(summary, k, v)
        return summary

    if gis_layer is None or not gis_layer.isValid():
        summary.errors.append("Couche SIG invalide.")
        return finish()
    doc, src = _open_drawing(dxf_path)
    if doc is None:
        summary.errors.append(last_error or "Dessin illisible.")
        return finish()
    _BLOCK_CACHE.clear()
    georef = _read_georef(src, doc)
    placement = _Placement(georef, gis_layer.crs())
    schemas = read_layer_schemas(doc)
    scanned = _scan(doc)
    lname = _layer_name_in_drawing(gis_layer, schemas, scanned, layer_name)
    if lname is None:
        summary.errors.append("Aucune donnée du pont CAO-SIG ne correspond à cette couche dans le dessin.")
        return finish()
    info = schemas.get(lname, (None, {}))[1]
    cad_layer_names = {e.dxf.layer for e, x in scanned if x and x.get("layer") == lname}
    if _cad_layer_of(info):
        cad_layer_names.add(_cad_layer_of(info))

    fields = gis_layer.fields()
    kinds = [field_kind(fields.at(i)) for i in range(fields.count())]
    uid_idx = fields.indexFromName(UID_FIELD)
    pk = set(gis_layer.primaryKeyAttributes() or [])
    wkb = gis_layer.wkbType()
    family = _geom_family(wkb)
    multi = QgsWkbTypes.isMultiType(wkb)

    # GIS index: uid -> feature
    feats = {f.id(): f for f in gis_layer.getFeatures()}
    by_uid = {}
    if uid_idx >= 0:
        for f in feats.values():
            v = f.attribute(uid_idx)
            if not _is_null(v) and str(v):
                by_uid[str(v)] = f

    originals: Dict[str, list] = {}
    copies: Dict[str, list] = {}
    new_plain = []
    for ent, xd in scanned:
        if xd and xd.get("layer") == lname:
            (copies if xd["is_copy"] else originals).setdefault(str(xd.get("uid")), []).append((ent, xd))
        elif xd is None and ent.dxf.layer in cad_layer_names:
            new_plain.append(ent)

    def entity_geom(batch):
        geoms = []
        for e, _x in batch:
            if e.dxftype() == "HATCH" and any(o.dxftype() != "HATCH" for o, _ in batch):
                continue
            for g in _entity_geoms(e, family, keep_curves):
                geoms.append(placement.apply(g))
        return geoms

    geom_changes: Dict[int, QgsGeometry] = {}
    attr_changes: Dict[int, Dict[int, object]] = {}
    new_feats: List[QgsFeature] = []
    matched = set()

    for uid, batch in originals.items():
        feat = by_uid.get(uid)
        if feat is None:
            fid = batch[0][1].get("fid")
            cand = feats.get(fid) if isinstance(fid, int) else None
            if cand is not None and (uid_idx < 0 or _is_null(cand.attribute(uid_idx))):
                feat = cand
        if feat is None:
            summary.conflicts.append({"uid": uid, "fid": batch[0][1].get("fid"),
                                      "raison": "uid absent de la couche SIG"})
            continue
        matched.add(feat.id())
        parts = _assemble(entity_geom(batch), family, tolerance)
        new_geom = _combine(parts, family) if parts else None
        if new_geom is not None:
            coerced = _coerce(new_geom, wkb)
            if coerced:
                if len(coerced) > 1 and not multi:
                    summary.details.append({"action": "avertissement", "uid": uid, "fid": feat.id(),
                                            "message": "plusieurs parties en CAO pour une couche simple : 1re partie conservée"})
                if not _geoms_close(coerced[0], feat.geometry(), tolerance):
                    geom_changes[feat.id()] = coerced[0]
        changes = {}
        attrs = batch[0][1]["attrs"]
        for i in range(fields.count()):
            name = fields.at(i).name()
            if name not in attrs or i in pk or i == uid_idx or kinds[i] == "blob":
                continue
            new_v = coerce_to_kind(attrs[name], kinds[i])
            if not values_equal(new_v, feat.attribute(i)):
                changes[i] = new_v
        if changes:
            attr_changes[feat.id()] = changes

    def build_new(geom_parts, attrs):
        out = []
        geoms = [_combine(geom_parts, family)] if multi else geom_parts
        for g in geoms:
            for cg in _coerce(g, wkb)[:1]:
                vals = {}
                for i in range(fields.count()):
                    name = fields.at(i).name()
                    if name in attrs and i not in pk and i != uid_idx and kinds[i] != "blob":
                        vals[i] = coerce_to_kind(attrs[name], kinds[i])
                if uid_idx >= 0:
                    vals[uid_idx] = str(uuid.uuid4())
                try:
                    from qgis.core import QgsVectorLayerUtils
                    nf = QgsVectorLayerUtils.createFeature(gis_layer, cg, vals)
                except Exception:
                    nf = QgsFeature(fields)
                    nf.setGeometry(cg)
                    for i, v in vals.items():
                        nf.setAttribute(i, v)
                out.append(nf)
        return out

    for uid, copied in copies.items():
        for batch in _copy_batches(copied, originals.get(uid, [])):
            parts = _assemble(entity_geom(batch), family, tolerance)
            made = build_new(parts, batch[0][1]["attrs"])
            new_feats.extend(made)
            summary.details.append({"action": "copie", "uid_source": uid, "entites": len(batch),
                                    "nouvelles": len(made)})
    for ent in new_plain:
        if ent.dxftype() not in _GEOM_TYPES:
            summary.skipped += 1
            summary.details.append({"action": "ignoree", "handle": ent.dxf.handle, "type": ent.dxftype()})
            continue
        g = _dxf_to_qgs(ent, keep_curves)
        if g is None or g.isEmpty():
            summary.skipped += 1
            continue
        g = placement.apply(g)
        if not _feature_family_geom(g, family):
            summary.skipped += 1
            continue
        parts = _assemble([g], family, tolerance)
        if not parts:
            summary.skipped += 1
            continue
        made = build_new(parts, {})
        new_feats.extend(made)
        summary.details.append({"action": "nouvelle_entite", "handle": ent.dxf.handle, "nouvelles": len(made)})

    missing = []
    exported_uids = set(originals) | set(copies)
    for f in feats.values():
        if f.id() in matched:
            continue
        uid = str(f.attribute(uid_idx)) if uid_idx >= 0 and not _is_null(f.attribute(uid_idx)) else None
        if uid_idx >= 0 and uid is None:
            continue   # never exported (no uid): not a CAD deletion
        if uid is not None and uid in exported_uids:
            continue
        missing.append(f.id())
        summary.conflicts.append({"uid": uid, "fid": f.id(), "raison": "absente du dessin CAO"})

    for fid in sorted(set(geom_changes) | set(attr_changes)):
        summary.details.append({"action": "maj", "fid": fid, "geometrie": fid in geom_changes,
                                "attributs": sorted(fields.at(i).name() for i in attr_changes.get(fid, {}))})
    updated = len(set(geom_changes) | set(attr_changes))
    to_delete = missing if delete_missing else []
    summary.updated = summary["updated"] = updated
    summary.created = summary["created"] = len(new_feats)
    summary["skipped"] = summary.skipped
    if not apply:
        return finish(len(geom_changes), len(attr_changes), len(to_delete))
    if not (geom_changes or attr_changes or new_feats or to_delete):
        return finish()

    if not gis_layer.isEditable() and not gis_layer.startEditing():
        summary.errors.append("Impossible de passer la couche en édition.")
        return finish()
    gis_layer.beginEditCommand("Synchronisation depuis la CAO")
    try:
        for fid, g in geom_changes.items():
            if not gis_layer.changeGeometry(fid, g):
                summary.errors.append(f"Géométrie non modifiée (fid {fid}).")
        for fid, ch in attr_changes.items():
            for idx, val in ch.items():
                if not gis_layer.changeAttributeValue(fid, idx, val):
                    summary.errors.append(f"Attribut non modifié (fid {fid}, champ {fields.at(idx).name()}).")
        if new_feats and not gis_layer.addFeatures(new_feats):
            summary.errors.append("Ajout des nouvelles entités impossible.")
        if to_delete:
            gis_layer.deleteFeatures(to_delete)
        gis_layer.endEditCommand()
    except Exception as exc:
        gis_layer.destroyEditCommand()
        summary.errors.append(f"Synchronisation annulée : {exc}")
        return finish()
    gis_layer.triggerRepaint()
    return finish(len(geom_changes), len(attr_changes), len(to_delete))


# --------------------------------------------------------------------------
# Loose CAD texts -> attribute of the nearest / leader-linked object
# --------------------------------------------------------------------------
_TEXT_FIELD_CANDIDATES = ("Text", "text", "TEXT", "texte", "Texte", "contenu", "value", "label",
                          "etiquette", "Note", "note")


def _text_field(layer: QgsVectorLayer, wanted: Optional[str]) -> Optional[str]:
    names = [layer.fields().at(i).name() for i in range(layer.fields().count())]
    if wanted and wanted in names:
        return wanted
    for c in _TEXT_FIELD_CANDIDATES:
        if c in names:
            return c
    for n in names:
        if "text" in n.lower():
            return n
    return None


def associate_texts_to_features(geom_layer, text_layer, target_field: str = "etiquette",
                                max_distance: float = 2.0, use_leaders: bool = True,
                                leader_layer=None, text_field: Optional[str] = None) -> int:
    """
    Classic CAD case: a label TEXT/MTEXT/ATTRIB placed near an object (or
    linked to it by a leader) becomes the object's ``target_field`` value.

    * ``text_layer``: point layer of texts (insertion points) or line layer of
      leaders carrying their text; ``text_field`` defaults to Text/texte/...
    * ``leader_layer`` (optional line layer): a leader whose end lies within
      ``max_distance`` of a text redirects that text to the leader's other end.
    * Match = nearest geometry within ``max_distance`` (map units of
      ``geom_layer``); ties go to the geometry containing the text point (the
      smallest one), then to the lowest fid. Several texts on one object are
      joined with " ; ".
    The field is created if missing; changes form ONE edit command (layer left
    in edit mode, uncommitted). Returns the number of features updated;
    unmatched texts are listed in ``last_report['unmatched']``.
    """
    from qgis.core import QgsSpatialIndex, QgsPointXY
    global last_report
    last_report = {"matched": 0, "unmatched": [], "updated": 0}
    if geom_layer is None or text_layer is None:
        _set_error("Couches d'association texte invalides.")
        return 0
    tfield = _text_field(text_layer, text_field)
    if tfield is None:
        _set_error("Aucun champ de texte trouvé dans la couche des textes.")
        return 0
    ctx = QgsProject.instance().transformContext()
    to_geom = None
    if text_layer.crs().isValid() and geom_layer.crs().isValid() and text_layer.crs() != geom_layer.crs():
        to_geom = QgsCoordinateTransform(text_layer.crs(), geom_layer.crs(), ctx)
    leader_xf = None
    if leader_layer is not None and leader_layer.crs().isValid() and geom_layer.crs().isValid() \
            and leader_layer.crs() != geom_layer.crs():
        leader_xf = QgsCoordinateTransform(leader_layer.crs(), geom_layer.crs(), ctx)

    geoms = {f.id(): f.geometry() for f in geom_layer.getFeatures() if f.hasGeometry()}
    index = QgsSpatialIndex()
    for fid, g in geoms.items():
        tmp = QgsFeature(fid)
        tmp.setGeometry(g)
        index.addFeature(tmp)

    leaders = []
    if use_leaders and leader_layer is not None:
        for lf in leader_layer.getFeatures():
            g = QgsGeometry(lf.geometry())
            if g.isEmpty():
                continue
            if leader_xf is not None:
                g.transform(leader_xf)
            vs = list(g.vertices())
            if len(vs) >= 2:
                leaders.append((QgsPointXY(vs[0].x(), vs[0].y()), QgsPointXY(vs[-1].x(), vs[-1].y())))

    def best_match(pt: QgsPointXY):
        pg = QgsGeometry.fromPointXY(pt)
        rect = pg.boundingBox().buffered(max_distance)
        cands = []
        for fid in index.intersects(rect):
            g = geoms[fid]
            d = g.distance(pg)
            if d <= max_distance:
                inside = g.contains(pg) if _geom_family(g.wkbType()) == "polygon" else False
                cands.append((d, 0 if inside else 1, abs(g.area()) if inside else 0.0, fid))
        if not cands:
            return None, None
        cands.sort()
        return cands[0][3], cands[0][0]

    assigned: Dict[int, list] = {}
    for tf in text_layer.getFeatures():
        txt = tf.attribute(tfield)
        if _is_null(txt) or not str(txt).strip():
            continue
        g = QgsGeometry(tf.geometry())
        if g.isEmpty():
            continue
        if to_geom is not None:
            g.transform(to_geom)
        probes = []
        fam = _geom_family(g.wkbType())
        if fam == "line":
            vs = list(g.vertices())
            if use_leaders:
                probes.append(QgsPointXY(vs[0].x(), vs[0].y()))     # arrow tip first
                probes.append(QgsPointXY(vs[-1].x(), vs[-1].y()))
            else:
                c = g.centroid().asPoint()
                probes.append(QgsPointXY(c.x(), c.y()))
        else:
            c = g.asPoint() if fam == "point" and not g.isMultipart() else g.centroid().asPoint()
            pt = QgsPointXY(c.x(), c.y())
            for a, b in leaders:
                if pt.distance(a) <= max_distance:
                    probes.append(b)
                elif pt.distance(b) <= max_distance:
                    probes.append(a)
            probes.append(pt)
        hit = None
        for p in probes:
            fid, d = best_match(p)
            if fid is not None:
                hit = (fid, d)
                break
        if hit is None:
            last_report["unmatched"].append({"fid": tf.id(), "texte": str(txt)})
            continue
        assigned.setdefault(hit[0], []).append((hit[1], str(txt).strip()))
        last_report["matched"] += 1
    if not assigned:
        return 0

    if not geom_layer.isEditable() and not geom_layer.startEditing():
        _set_error("Impossible de passer la couche en édition.")
        return 0
    geom_layer.beginEditCommand("Association des textes CAO")
    try:
        idx = geom_layer.fields().indexFromName(target_field)
        if idx < 0:
            geom_layer.addAttribute(make_field_of_kind(target_field, "string"))
            idx = geom_layer.fields().indexFromName(target_field)
        count = 0
        for fid, items in assigned.items():
            items.sort()
            seen, texts = set(), []
            for _d, t in items:
                if t not in seen:
                    seen.add(t)
                    texts.append(t)
            if geom_layer.changeAttributeValue(fid, idx, " ; ".join(texts)):
                count += 1
        geom_layer.endEditCommand()
    except Exception as exc:
        geom_layer.destroyEditCommand()
        _set_error(f"Association des textes annulée : {exc}")
        return 0
    last_report["updated"] = count
    geom_layer.triggerRepaint()
    return count


__all__ = [
    "APPID", "ensure_appid", "write_layer_schema", "read_layer_schemas", "attach_feature_xdata",
    "read_feature_xdata", "restore_gis_layers", "sync_from_cad", "associate_texts_to_features",
    "ensure_feature_uids", "bridge_layer_key", "write_table_rows", "read_table_rows", "field_kind", "make_field_of_kind", "encode_value", "decode_value",
    "coerce_to_kind", "values_equal", "schema_key", "last_error", "last_report",
]
