"""
MCP tool registry: JSON schemas, argument validation and handlers (pure functions of the engine).

Each tool is a :class:`Tool` with a JSON-Schema subset (``type``, ``enum``, ``minimum``, ``maximum``,
``minLength``, ``maxLength``, ``required``, ``additionalProperties``) that :func:`validate` enforces
before the handler runs - clients get a precise error text they can correct. Handlers return plain
dicts; domain failures raise :class:`ToolError`, which the MCP layer turns into an ``isError`` result.

Answers are compact JSON and never exceed ``Limits.max_response_chars``: frame lists are shortened
from the end and flagged with ``truncated`` / ``next_seq``.
"""

import json
import time
from dataclasses import dataclass, field

from . import __version__
from . import sniffer_config as sc
from .filters import FilterError
from .model import DETAIL_COMPACT, DETAILS, HEX_BYTES_DEFAULT, HEX_BYTES_MAX
from .pcapwriter import FORMAT_PCAPNG, RecordingError
from .serial_link import DongleError

LIMIT_GET_FRAMES = 500
LIMIT_WAIT_COUNT = 20
LIMIT_DEVICES = 200
LABEL_MAX = 120


class ToolError(Exception):
    """A tool failed for a reason the caller can act on."""

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


@dataclass
class Limits:
    """Server side limits (configurable)."""

    max_response_chars: int = 30000
    max_wait_s: float = 120.0


@dataclass
class ToolContext:
    """What handlers need: the engine, limits and an optional callable describing the MQTT state."""

    engine: object
    limits: Limits = field(default_factory=Limits)
    mqtt_status: object = field(default=None)



@dataclass
class Tool:
    """One MCP tool."""

    name: str
    description: str
    schema: dict
    handler: object

    def to_json(self) -> dict:
        """Entry of ``tools/list``."""
        return {"name": self.name, "description": self.description, "inputSchema": self.schema}


def dumps(obj) -> str:
    """Compact JSON (no spaces, UTF-8 characters kept)."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


# --------------------------------------------------------------------- validation

_TYPES = {"string": str, "boolean": bool, "object": dict, "array": list}


def _type_ok(value, expected: str) -> bool:
    """JSON type check (``bool`` is not an integer, an integer is a number)."""
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[expected])


def validate(schema: dict, args) -> None:
    """Check ``args`` against ``schema``; raise :class:`ToolError` naming the first problem."""
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object")
    props = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in args:
            raise ToolError(f"missing argument '{key}'")
    for key, value in args.items():
        if key not in props:
            raise ToolError(f"unknown argument '{key}'", "valid arguments: " + ", ".join(props))
        spec = props[key]
        if not _type_ok(value, spec["type"]):
            raise ToolError(f"argument '{key}' must be of type {spec['type']}")
        if "enum" in spec and value not in spec["enum"]:
            raise ToolError(f"argument '{key}' must be one of {spec['enum']}")
        if spec["type"] in ("integer", "number"):
            low, high = spec.get("minimum", float("-inf")), spec.get("maximum", float("inf"))
            if not low <= value <= high:
                raise ToolError(f"argument '{key}' must be {low}..{high}")
        if spec["type"] == "string":
            low, high = spec.get("minLength", 0), spec.get("maxLength", 10**9)
            if not low <= len(value) <= high:
                raise ToolError(f"argument '{key}' must be {low}..{high} characters long")


def _p(type_: str, description: str, **extra) -> dict:
    """Property schema helper."""
    return {"type": type_, "description": description, **extra}


_FILTER = _p("object", "Frame filter, all keys ANDed (lists = OR): kind, mac, aa, address, name, channel, "
                       "rssi_min, rssi_max, crc_ok, pdu, dir, hex (bytes with ?? wildcards), offset, "
                       "where {decoded field: value}, label")
_DETAIL = _p("string", "compact (default), full or hex (only seq,t,d,hex)", enum=list(DETAILS))
_HEX_BYTES = _p("integer", "Bytes of hex per frame (default 48)", minimum=0, maximum=HEX_BYTES_MAX)


# --------------------------------------------------------------------- helpers

def _guard(call):
    """Run an engine call and translate domain exceptions into :class:`ToolError`."""
    try:
        return call()
    except (sc.ConfigError, FilterError, RecordingError) as exc:
        raise ToolError(str(exc)) from exc
    except (DongleError, TimeoutError) as exc:
        raise ToolError(str(exc), "check status.link; the dongle may be unplugged or released") from exc


def _fit_frames(ctx: ToolContext, frames: list, detail: str, hex_bytes: int, base: dict) -> tuple:
    """Render ``frames`` and drop trailing ones until the whole answer fits the size cap.

    Returns ``(json_frames, truncated)``; ``base`` is the answer without the frame list.
    """
    rendered = [f.to_json(detail, hex_bytes) for f in frames]
    budget = ctx.limits.max_response_chars - len(dumps(base)) - 64
    used, keep = 0, 0
    for item in rendered:
        used += len(dumps(item)) + 1
        if used > budget:
            break
        keep += 1
    return rendered[:keep], keep < len(rendered)


def _frames_answer(ctx: ToolContext, result: dict, args: dict, extra_keys: tuple) -> dict:
    """Common tail of ``get_frames`` and ``wait_for``: render frames with the size cap."""
    detail = args.get("detail", DETAIL_COMPACT)
    hex_bytes = args.get("hex_bytes", HEX_BYTES_DEFAULT)
    base = {k: result[k] for k in extra_keys if k in result}
    frames, truncated = _fit_frames(ctx, result["frames"], detail, hex_bytes, base)
    answer = dict(base, frames=frames, count=len(frames), truncated=truncated)
    if truncated and args.get("order", "asc") == "asc" and frames:
        answer["next_seq"] = frames[-1]["seq"]            # continue after the last frame that was delivered
    return answer


# --------------------------------------------------------------------- handlers

def _status(ctx: ToolContext, args: dict) -> dict:
    status = ctx.engine.status()
    status["version"] = __version__
    status["mqtt"] = ctx.mqtt_status() if ctx.mqtt_status else {"enabled": False}
    return status


def _configure(ctx: ToolContext, args: dict) -> dict:
    updates = {k: v for k, v in args.items() if k != "start"}
    return _guard(lambda: ctx.engine.configure(updates, args.get("start")))


def _start(ctx: ToolContext, args: dict) -> dict:
    return _guard(ctx.engine.start)


def _stop(ctx: ToolContext, args: dict) -> dict:
    return _guard(ctx.engine.stop)


def _follow_device(ctx: ToolContext, args: dict) -> dict:
    return _guard(lambda: ctx.engine.follow_device(args["address"], args.get("type")))


def _get_frames(ctx: ToolContext, args: dict) -> dict:
    result = _guard(lambda: ctx.engine.get_frames(args.get("since", 0), args.get("limit", 50), args.get("filter"),
                                                  args.get("order", "asc")))
    return _frames_answer(ctx, result, args, ("next_seq", "last_seq", "oldest_seq", "gap"))


def _wait_for(ctx: ToolContext, args: dict) -> dict:
    timeout = min(args.get("timeout_s", 10), ctx.limits.max_wait_s)
    result = _guard(lambda: ctx.engine.wait_for(args["filter"], args.get("since"), timeout, args.get("count", 1)))
    return _frames_answer(ctx, result, args, ("matched", "timed_out", "waited_ms", "next_seq", "last_seq", "link"))


def _mark(ctx: ToolContext, args: dict) -> dict:
    frame = ctx.engine.mark(args["label"])
    return {"seq": frame.seq, "t_ms": frame.t_ms}


def _record_start(ctx: ToolContext, args: dict) -> dict:
    return _guard(lambda: ctx.engine.record_start(args["name"], args.get("format", FORMAT_PCAPNG)))


def _record_stop(ctx: ToolContext, args: dict) -> dict:
    return _guard(ctx.engine.record_stop)


def _save_pcap(ctx: ToolContext, args: dict) -> dict:
    return _guard(lambda: ctx.engine.save_pcap(args["name"], args.get("since", 0), args.get("until"),
                                               args.get("filter"), args.get("limit", 20000),
                                               args.get("format", FORMAT_PCAPNG)))


def _list_recordings(ctx: ToolContext, args: dict) -> dict:
    return {"recordings": ctx.engine.recorder.list(args.get("limit", 20))}


def _list_devices(ctx: ToolContext, args: dict) -> dict:
    result = ctx.engine.list_devices(kind=args.get("kind", "all"), min_rssi=args.get("min_rssi"),
                                     seen_within_s=args.get("seen_within_s"), sort=args.get("sort", "last_seen"),
                                     limit=args.get("limit", 30))
    devices = result["devices"]
    while devices and len(dumps(result)) > ctx.limits.max_response_chars:
        devices.pop()                                   # keep the head of the sort order
        result["truncated"] = True
    return result


def _clear_buffer(ctx: ToolContext, args: dict) -> dict:
    return ctx.engine.clear_buffer(args.get("devices", True))


def _disconnect(ctx: ToolContext, args: dict) -> dict:
    ctx.engine.disconnect()
    return {"link": ctx.engine.link.state}


def _connect(ctx: ToolContext, args: dict) -> dict:
    ctx.engine.connect()
    deadline = time.monotonic() + 3.0                   # a short wait makes the answer meaningful
    while ctx.engine.link.state != "connected" and time.monotonic() < deadline:
        time.sleep(0.05)
    return {"link": ctx.engine.link.state}


# --------------------------------------------------------------------- registry

_CONFIG_PROPS = {
    "mode": _p("string", "ble or xn297l", enum=list(sc.MODES)),
    "start": _p("boolean", "Start (true) or stop (false) capturing after configuring; default: keep current state"),
    "adv_channels": _p("string", "BLE advertising channels in hop order, e.g. 37,38,39"),
    "dwell_ms": _p("integer", "BLE: ms per advertising channel, 0 = stay on the first", minimum=0, maximum=60000),
    "rssi_min": _p("integer", "BLE: hide advertising packets weaker than this dBm (-127 = off)", minimum=-127,
                   maximum=0),
    "only_advertising": _p("boolean", "BLE: never follow connections"),
    "follow_scan_rsp": _p("boolean", "BLE: report SCAN_REQ/SCAN_RSP of the followed device"),
    "follow": _p("string", "BLE: AA:BB:CC:DD:EE:FF[,0|1] or off"),
    "sync_mode": _p("string", "XN297L: address, promiscuous or raw", enum=list(sc.SYNC_MODES)),
    "address": _p("string", "XN297L address mode: 3-5 hex bytes in TX_ADDR order, e.g. C1C2C3C4C5"),
    "address_length": _p("integer", "XN297L promiscuous: address length", minimum=3, maximum=5),
    "payload_length": _p("integer", "XN297L: payload length, 0 = find via CRC", minimum=0, maximum=64),
    "channels": _p("string", "XN297L: RF channels (MHz-2400), e.g. 2,26,80 or 0-83 (max 84 entries)"),
    "xn_dwell_ms": _p("integer", "XN297L: ms per channel, 0 = stay on the first", minimum=0, maximum=60000),
    "rate": _p("string", "XN297L data rate", enum=["nrf1m", "nrf2m", "ble1m"]),
    "scrambled": _p("boolean", "XN297L: scrambler on (default true)"),
    "extra_bytes": _p("integer", "XN297L: extra bytes captured after the frame", minimum=0, maximum=200),
    "sync": _p("string", "XN297L raw mode: sync word, 3-5 hex bytes"),
    "raw_length": _p("integer", "XN297L raw mode: bytes captured after the sync word", minimum=1, maximum=250),
}


def _schema(properties: dict, required: tuple = ()) -> dict:
    """Object schema with ``additionalProperties: false``."""
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def build_tools() -> list:
    """All tools in the order they are listed."""
    since = _p("integer", "Only frames with seq greater than this", minimum=0)
    return [
        Tool("status", "Dongle link, firmware, mode, running state, effective config, buffer seq range (use last_seq "
                       "as `since`), counters, recording, MQTT state.", _schema({}), _status),
        Tool("configure", "Partially update the dongle configuration (BLE or XN297L keys, see properties) and apply "
                          "it. Keys of the other mode are rejected. Applied again after every reconnect.",
             _schema(_CONFIG_PROPS), _configure),
        Tool("start", "Start capturing with the current configuration (BLE advertising scan by default).",
             _schema({}), _start),
        Tool("stop", "Stop capturing; the ring buffer keeps its frames.", _schema({}), _stop),
        Tool("follow_device", "BLE: follow a device's connection (catches its CONNECT_IND). address AA:BB:CC:DD:EE:FF "
                              "or 'off'; type 0 public / 1 random (default either).",
             _schema({"address": _p("string", "AA:BB:CC:DD:EE:FF or off"),
                      "type": _p("integer", "0 public, 1 random", enum=[0, 1])}, ("address",)), _follow_device),
        Tool("get_frames", "Read frames after `since` (default 0) that match `filter`. Answer has next_seq to "
                           "continue, gap=true if older frames were overwritten. t = UTC epoch ms, d = device "
                           "microseconds.",
             _schema({"since": since, "limit": _p("integer", "Max frames (default 50)", minimum=1,
                                                  maximum=LIMIT_GET_FRAMES),
                      "filter": _FILTER, "detail": _DETAIL, "hex_bytes": _HEX_BYTES,
                      "order": _p("string", "asc (default) or desc (newest first)", enum=["asc", "desc"])}),
             _get_frames),
        Tool("wait_for", "Block until `count` frames matching `filter` exist after `since`. Race-free recipe: take "
                         "status.buffer.last_seq (or mark.seq) BEFORE the stimulus, pass it as `since`. A timeout "
                         "returns matched=false, not an error.",
             _schema({"filter": _FILTER, "since": since,
                      "timeout_s": _p("number", "Max wait, default 10", minimum=0, maximum=120),
                      "count": _p("integer", "Matches needed, default 1", minimum=1, maximum=LIMIT_WAIT_COUNT),
                      "detail": _DETAIL, "hex_bytes": _HEX_BYTES}, ("filter",)), _wait_for),
        Tool("mark", "Insert a labelled marker (host clock) into the stream, recordings (pcapng comment) and MQTT. "
                     "Returns its seq for use as `since`.",
             _schema({"label": _p("string", "Label", minLength=1, maxLength=LABEL_MAX)}, ("label",)), _mark),
        Tool("record_start", "Start recording packets of the current mode to a pcapng/pcap file in the record "
                             "directory. One recording at a time; a mode change stops it.",
             _schema({"name": _p("string", "File name stem [A-Za-z0-9._-]{1,64}"),
                      "format": _p("string", "pcapng (default) or pcap", enum=["pcapng", "pcap"])}, ("name",)),
             _record_start),
        Tool("record_stop", "Finish the recording and return file path, frame count, size, markers.",
             _schema({}), _record_stop),
        Tool("save_pcap", "Export frames still in the ring buffer (retroactive recording) to a file. One link type "
                          "per file: add filter kind when both BLE and XN297L frames are buffered.",
             _schema({"name": _p("string", "File name stem"), "since": since,
                      "until": _p("integer", "Only frames up to this seq", minimum=0), "filter": _FILTER,
                      "limit": _p("integer", "Max frames (default 20000)", minimum=1, maximum=1_000_000),
                      "format": _p("string", "pcapng (default) or pcap", enum=["pcapng", "pcap"])}, ("name",)),
             _save_pcap),
        Tool("list_recordings", "Newest capture files in the record directory.",
             _schema({"limit": _p("integer", "Default 20", minimum=1, maximum=200)}), _list_recordings),
        Tool("list_devices", "Devices seen on the air with counters and RSSI statistics.",
             _schema({"kind": _p("string", "ble, xn or all", enum=["ble", "xn", "all"]),
                      "min_rssi": _p("integer", "Best RSSI at least this dBm"),
                      "seen_within_s": _p("number", "Seen within the last N seconds", minimum=0),
                      "sort": _p("string", "last_seen (default), rssi or count", enum=["last_seen", "rssi", "count"]),
                      "limit": _p("integer", "Default 30", minimum=1, maximum=LIMIT_DEVICES)}), _list_devices),
        Tool("clear_buffer", "Empty the ring buffer (sequence numbers continue) and, by default, the device table.",
             _schema({"devices": _p("boolean", "Also clear the device table (default true)")}), _clear_buffer),
        Tool("disconnect", "Release the serial port (e.g. for Wireshark live capture); no auto-reconnect.",
             _schema({}), _disconnect),
        Tool("connect", "Take the serial port again after disconnect.", _schema({}), _connect),
    ]
