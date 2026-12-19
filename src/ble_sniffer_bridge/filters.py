"""
Frame filters used by ``get_frames``, ``wait_for``, ``save_pcap`` and the MQTT publish filter.

A filter is a JSON object. All given keys are ANDed; a list value means OR over its entries.
An empty filter matches every frame. Unknown keys and malformed values raise
:class:`FilterError` (a ``ValueError``) naming the valid keys. Filters are compiled once
(``compile_filter``) and are pure: ``match(frame)`` has no side effects.

Valid keys: kind, mac, aa, address, name, channel, rssi_min, rssi_max, crc_ok, pdu, dir, hex,
offset, where, label.
"""

import re

from .model import KIND_BLE, KIND_CONN, KIND_MARK, KIND_XN

HEX_PATTERN_MAX_BYTES = 128
KINDS = (KIND_BLE, KIND_XN, KIND_MARK, KIND_CONN)
VALID_KEYS = ("kind", "mac", "aa", "address", "name", "channel", "rssi_min", "rssi_max", "crc_ok",
              "pdu", "dir", "hex", "offset", "where", "label")


def _fields(frame) -> dict:
    """The fields ``where`` can match: the event fields of a connection event, else the decoded fields.

    Connection events keep their data (``ev``, ``aa``, ``int_ms``, ...) in ``frame.info``,
    packets in ``frame.decoded``; both are exposed under the same names as in the JSON answers.
    """
    if frame.kind == KIND_CONN:
        return frame.info or {}
    return frame.decoded


class FilterError(ValueError):
    """The filter object is malformed."""


def _as_list(value) -> list:
    """A scalar or a list as list."""
    return list(value) if isinstance(value, list) else [value]


def _hex_digits(text, length: int, key: str) -> str:
    """Upper-case hex string with separators removed; must be exactly ``length`` digits."""
    digits = str(text).replace(":", "").replace(" ", "").upper()
    if len(digits) != length or any(c not in "0123456789ABCDEF" for c in digits):
        raise FilterError(f"filter '{key}': '{text}' is not {length // 2} hex bytes")
    return digits


def _int_value(value, key: str) -> int:
    """An int (bool is rejected: it is almost certainly a mistake)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise FilterError(f"filter '{key}' must be an integer")
    return value


def _compile_pattern(text) -> "re.Pattern":
    """Compile a byte pattern with ``??`` wildcard bytes, e.g. ``7DB7A7??80``."""
    clean = str(text).replace(" ", "").upper()
    if not clean or len(clean) % 2:
        raise FilterError("filter 'hex' needs an even number of hex digits (use ?? for any byte)")
    if len(clean) // 2 > HEX_PATTERN_MAX_BYTES:
        raise FilterError(f"filter 'hex' is longer than {HEX_PATTERN_MAX_BYTES} bytes")
    parts = []
    for i in range(0, len(clean), 2):
        byte = clean[i:i + 2]
        if byte == "??":
            parts.append(b".")
        elif all(c in "0123456789ABCDEF" for c in byte):
            parts.append(re.escape(bytes.fromhex(byte)))
        else:
            raise FilterError(f"filter 'hex': '{byte}' is not a hex byte or ??")
    return re.compile(b"".join(parts), re.DOTALL)


class Filter:
    """A compiled filter; use :func:`compile_filter` to create one."""

    def __init__(self, spec: dict):
        unknown = sorted(set(spec) - set(VALID_KEYS))
        if unknown:
            raise FilterError(f"unknown filter key(s) {unknown}; valid keys: {', '.join(VALID_KEYS)}")
        self._checks = []               # list of callables frame -> bool
        self._compile(spec)

    def match(self, frame) -> bool:
        """True if ``frame`` satisfies every key of the filter."""
        return all(check(frame) for check in self._checks)

    # --------------------------------------------------------------- compile

    def _compile(self, spec: dict) -> None:
        """Translate every key into a predicate."""
        if "kind" in spec:
            kinds = [str(k).lower() for k in _as_list(spec["kind"])]
            if any(k not in KINDS for k in kinds):
                raise FilterError(f"filter 'kind' must be one of {', '.join(KINDS)}")
            self._checks.append(lambda f: f.kind in kinds)
        if "mac" in spec:
            macs = {_hex_digits(m, 12, "mac") for m in _as_list(spec["mac"])}
            self._checks.append(lambda f: any(
                f.decoded.get(k, "").replace(":", "") in macs for k in ("adv", "target")))
        if "aa" in spec:
            aas = {_hex_digits(a, 8, "aa") for a in _as_list(spec["aa"])}
            self._checks.append(lambda f: f.decoded.get("aa") in aas)
        if "address" in spec:
            addrs = {_hex_digits(a, len(str(a).replace(":", "").replace(" ", "")), "address")
                     for a in _as_list(spec["address"])}
            if any(len(a) not in (6, 8, 10) for a in addrs):
                raise FilterError("filter 'address' must be 3 to 5 hex bytes")
            self._checks.append(lambda f: f.decoded.get("addr") in addrs)
        if "name" in spec:
            needle = str(spec["name"]).lower()
            self._checks.append(lambda f: needle in f.decoded.get("name", "").lower())
        if "channel" in spec:
            channels = [_int_value(c, "channel") for c in _as_list(spec["channel"])]
            self._checks.append(lambda f: f.channel in channels)
        if "rssi_min" in spec:
            low = _int_value(spec["rssi_min"], "rssi_min")
            self._checks.append(lambda f: f.rssi is not None and f.rssi >= low)
        if "rssi_max" in spec:
            high = _int_value(spec["rssi_max"], "rssi_max")
            self._checks.append(lambda f: f.rssi is not None and f.rssi <= high)
        if "crc_ok" in spec:
            if not isinstance(spec["crc_ok"], bool):
                raise FilterError("filter 'crc_ok' must be true or false")
            want = spec["crc_ok"]
            self._checks.append(lambda f: f.crc_ok is not None and f.crc_ok == want)
        if "pdu" in spec:
            names = {str(p).upper() for p in _as_list(spec["pdu"])}
            self._checks.append(lambda f: f.decoded.get("pdu", "").upper() in names)
        if "dir" in spec:
            if spec["dir"] not in ("M->S", "S->M"):
                raise FilterError("filter 'dir' must be 'M->S' or 'S->M'")
            self._checks.append(lambda f: f.decoded.get("dir") == spec["dir"])
        self._compile_hex(spec)
        if "where" in spec:
            if not isinstance(spec["where"], dict):
                raise FilterError("filter 'where' must be an object of field values")
            wanted = dict(spec["where"])
            self._checks.append(lambda f: all(_fields(f).get(k) == v for k, v in wanted.items()))
        if "label" in spec:
            needle = str(spec["label"])
            self._checks.append(lambda f: f.label is not None and needle in f.label)

    def _compile_hex(self, spec: dict) -> None:
        """The ``hex`` / ``offset`` pair: byte pattern searched (or anchored) in ``frame.pdu``."""
        if "offset" in spec and "hex" not in spec:
            raise FilterError("filter 'offset' needs 'hex'")
        if "hex" not in spec:
            return
        pattern = _compile_pattern(spec["hex"])
        if "offset" in spec:
            offset = _int_value(spec["offset"], "offset")
            if offset < 0:
                raise FilterError("filter 'offset' must be >= 0")
            self._checks.append(lambda f: pattern.match(f.pdu, offset) is not None)
        else:
            self._checks.append(lambda f: pattern.search(f.pdu) is not None)


def compile_filter(spec) -> Filter:
    """Compile ``spec`` (a dict, or ``None`` for "match everything") into a :class:`Filter`."""
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        raise FilterError("filter must be a JSON object")
    return Filter(spec)
