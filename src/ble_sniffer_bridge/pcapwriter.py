"""
Capture files for Wireshark: pcapng (default) and classic pcap writers, live recorder and ring-buffer export.

Link types (one per file, never mixed):

* BLE frames: ``LINKTYPE_BLUETOOTH_LE_LL_WITH_PHDR`` (256), record = 10 byte pseudo header + LL packet
  (see ``ble_phdr``), decoded by Wireshark's built-in BLE dissector.
* XN297L frames: ``DLT_USER0`` (147), record = 12 byte pseudo header + on-air bytes (see
  ``xn297l.pseudo_header``); open with ``Tools/xn297l-sniffer/wireshark/xn297l.lua``.

pcapng layout (little endian, every block is ``type, total length, body, total length``, 4 byte aligned):
Section Header Block, one Interface Description Block (with ``if_tsresol`` = 6, microseconds) and one
Enhanced Packet Block per frame. Markers become ``opt_comment`` of the next packet. Marker and
connection-event frames are not packets; classic pcap has no comments, so markers are only counted there.
"""

import os
import re
import struct
import threading
import time

from . import ble_phdr, xn297l
from .model import KIND_BLE, KIND_MARK, KIND_XN

FORMAT_PCAPNG = "pcapng"
FORMAT_PCAP = "pcap"
EXTENSIONS = {FORMAT_PCAPNG: ".pcapng", FORMAT_PCAP: ".pcap"}
NAME_PATTERN = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}")   # no path separators, no leading dot
LINKTYPES = {KIND_BLE: ble_phdr.LINKTYPE_BLUETOOTH_LE_LL_WITH_PHDR, KIND_XN: xn297l.LINKTYPE_USER0}
FLUSH_INTERVAL_S = 0.5
MARK_LIST_MAX = 100

_SHB, _IDB, _EPB = 0x0A0D0D0A, 0x00000001, 0x00000006
_OPT_END, _OPT_COMMENT, _SHB_USERAPPL, _IF_NAME, _IF_TSRESOL = 0, 1, 4, 2, 9


class RecordingError(ValueError):
    """Invalid recording request (bad name, nothing to save, mixed kinds, ...)."""


def check_name(name: str) -> str:
    """Return ``name`` if it is a safe file name stem, else raise :class:`RecordingError`."""
    if not isinstance(name, str) or not NAME_PATTERN.fullmatch(name):
        raise RecordingError("name must be 1-64 characters of A-Z a-z 0-9 . _ - (no path, no leading dot)")
    return name


def _pad4(data: bytes) -> bytes:
    """Pad with zero bytes to a multiple of four."""
    return data + b"\0" * (-len(data) % 4)


def _option(code: int, value: bytes) -> bytes:
    """One pcapng option (code, length, padded value)."""
    return struct.pack("<HH", code, len(value)) + _pad4(value)


def _block(block_type: int, body: bytes) -> bytes:
    """A pcapng block with its leading and trailing length field."""
    total = 12 + len(body)
    return struct.pack("<II", block_type, total) + body + struct.pack("<I", total)


def _join_comment(pending: str | None, label: str) -> str:
    """Several markers before one packet share its comment."""
    return label if pending is None else pending + " | " + label


def packet_payload(frame):
    """Link layer record body for ``frame`` (pseudo header + bytes) or ``None`` if it is not a packet."""
    if frame.kind == KIND_BLE:
        aa = int.from_bytes(frame.data[:4], "little")
        pdu_type = ble_phdr.PDU_ADV_OR_DATA
        if frame.decoded.get("dir") == "S->M":
            pdu_type = ble_phdr.PDU_DATA_S2M
        elif frame.decoded.get("dir") == "M->S":
            pdu_type = ble_phdr.PDU_DATA_M2S
        phy = {2: ble_phdr.PHY_2M, 3: ble_phdr.PHY_CODED, 4: ble_phdr.PHY_CODED}.get(frame.phy, ble_phdr.PHY_1M)
        return ble_phdr.build_phdr(frame.channel, frame.rssi, aa, bool(frame.crc_ok), phy, pdu_type) + frame.data
    if frame.kind == KIND_XN:
        ctx = frame.ctx
        params = {"scrambled": ctx.scrambled, "promiscuous": ctx.promiscuous, "raw": ctx.raw,
                  "addr_len": ctx.addr_len, "payload_len": ctx.payload_len, "rate": ctx.rate}
        return xn297l.pseudo_header(params, frame.channel, frame.rssi, frame.dev_us) + frame.data
    return None


class PcapngWriter:
    """Writes a pcapng stream to a binary file object."""

    def __init__(self, fileobj, linktype: int, app: str = "ble-sniffer-bridge"):
        self._file = fileobj
        shb_opts = _option(_SHB_USERAPPL, app.encode()) + _option(_OPT_END, b"")
        self._file.write(_block(_SHB, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1) + shb_opts))
        idb_opts = _option(_IF_NAME, b"ble-sniffer-bridge") + _option(_IF_TSRESOL, bytes([6])) + _option(_OPT_END, b"")
        self._file.write(_block(_IDB, struct.pack("<HHI", linktype, 0, 65535) + idb_opts))

    def write_packet(self, ts_us: int, payload: bytes, comment: str | None = None) -> None:
        """Append one Enhanced Packet Block (``ts_us`` = UTC epoch microseconds)."""
        body = struct.pack("<IIIII", 0, ts_us >> 32, ts_us & 0xFFFFFFFF, len(payload), len(payload)) + _pad4(payload)
        if comment:
            body += _option(_OPT_COMMENT, comment.encode("utf-8")) + _option(_OPT_END, b"")
        self._file.write(_block(_EPB, body))


class PcapWriter:
    """Writes a classic pcap stream (microsecond timestamps, no comments)."""

    def __init__(self, fileobj, linktype: int):
        self._file = fileobj
        self._file.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, linktype))

    def write_packet(self, ts_us: int, payload: bytes, comment: str | None = None) -> None:
        """Append one record; ``comment`` is ignored (classic pcap cannot carry it)."""
        self._file.write(struct.pack("<IIII", ts_us // 1_000_000, ts_us % 1_000_000, len(payload), len(payload))
                         + payload)


def _open_writer(directory: str, name: str, fmt: str, linktype: int):
    """Create a new, uniquely named file and the writer for ``fmt``; returns ``(path, fileobj, writer)``."""
    path, fileobj = _create_file(directory, name, fmt)
    writer = (PcapngWriter if fmt == FORMAT_PCAPNG else PcapWriter)(fileobj, linktype)
    return path, fileobj, writer


def _check_format(fmt: str) -> str:
    """Return the format or raise :class:`RecordingError`."""
    if fmt not in EXTENSIONS:
        raise RecordingError("format must be 'pcapng' or 'pcap'")
    return fmt


def _file_name(name: str, fmt: str, now: float, suffix: int = 0) -> str:
    """``<name>-<UTC yyyymmddThhmmssmmm>[-<n>].<ext>`` (milliseconds; ``-<n>`` only for repeated names)."""
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now)) + f"{int(now * 1000) % 1000:03d}"
    extra = f"-{suffix}" if suffix else ""
    return f"{check_name(name)}-{stamp}{extra}{EXTENSIONS[fmt]}"


def _create_file(directory: str, name: str, fmt: str):
    """Exclusively create ``<directory>/<file name>``; an existing file is never overwritten.

    The name carries a millisecond time stamp; if that file exists anyway (two calls within the
    same millisecond) a ``-1``, ``-2``, ... suffix is tried. Returns ``(path, binary file object)``.
    """
    now = time.time()
    for suffix in range(1000):
        path = os.path.join(directory, _file_name(name, fmt, now, suffix))
        try:
            return path, open(path, "xb")           # "x": fail instead of truncating an existing file
        except FileExistsError:
            continue
    raise RecordingError("cannot find a free file name; try again")


def _result(path: str, frames: int, started: float, marks: list) -> dict:
    """Common answer of ``record_stop`` and ``save_pcap``."""
    return {"path": os.path.abspath(path), "file": os.path.basename(path), "frames": frames,
            "bytes": os.path.getsize(path), "duration_s": round(time.time() - started, 1),
            "marks": marks[:MARK_LIST_MAX]}


class Recorder:
    """Live recording sink: the engine calls :meth:`write` for every frame while a recording is active."""

    def __init__(self, directory: str):
        self.directory = directory
        self._lock = threading.Lock()
        self._active = None             # dict with file, writer, counters or None

    @property
    def active(self) -> bool:
        """True while a recording is running."""
        return self._active is not None

    def start(self, name: str, kind: str, fmt: str = FORMAT_PCAPNG) -> dict:
        """Start recording frames of ``kind`` ('ble' or 'xn'); one recording at a time."""
        _check_format(fmt)
        with self._lock:
            if self._active is not None:
                raise RecordingError(f"already recording to {self._active['file_name']}; stop it first")
            os.makedirs(self.directory, exist_ok=True)
            path, fileobj, writer = _open_writer(self.directory, name, fmt, LINKTYPES[kind])
            file_name = os.path.basename(path)
            self._active = {"file": fileobj, "writer": writer, "path": path, "file_name": file_name, "kind": kind,
                            "frames": 0, "marks": [], "comment": None, "started": time.time(), "flushed": time.time()}
            return {"recording": True, "file": file_name, "path": os.path.abspath(path)}

    def write(self, frame) -> None:
        """Feed one frame (called under the engine lock from the reader thread)."""
        active = self._active
        if active is None:
            return
        with self._lock:
            if self._active is None:
                return
            if frame.kind == KIND_MARK:
                active["marks"].append({"t": frame.t_ms, "label": frame.label})
                active["comment"] = _join_comment(active["comment"], frame.label)
                return
            if frame.kind != active["kind"]:
                return
            payload = packet_payload(frame)
            active["writer"].write_packet(frame.ts_us, payload, active["comment"])
            active["comment"] = None
            active["frames"] += 1
            if time.time() - active["flushed"] > FLUSH_INTERVAL_S:
                active["file"].flush()
                active["flushed"] = time.time()

    def stop(self) -> dict:
        """Finish the recording and return its summary (error if none is active)."""
        with self._lock:
            active, self._active = self._active, None
            if active is None:
                raise RecordingError("no recording is active")
            active["file"].close()
            return _result(active["path"], active["frames"], active["started"], active["marks"])

    def status(self) -> dict | None:
        """Summary of the running recording for ``status`` (``None`` if idle)."""
        with self._lock:
            active = self._active
            if active is None:
                return None
            return {"active": True, "name": active["file_name"], "frames": active["frames"],
                    "bytes": active["file"].tell()}

    def list(self, limit: int = 20) -> list:
        """Newest recordings in the recording directory."""
        if not os.path.isdir(self.directory):
            return []
        entries = []
        for entry in os.scandir(self.directory):
            if entry.is_file() and entry.name.endswith(tuple(EXTENSIONS.values())):
                stat = entry.stat()
                entries.append({"file": entry.name, "bytes": stat.st_size, "mtime_ms": int(stat.st_mtime * 1000)})
        return sorted(entries, key=lambda e: -e["mtime_ms"])[:limit]


def export_frames(directory: str, name: str, frames: list, fmt: str = FORMAT_PCAPNG) -> dict:
    """Write already captured ``frames`` (from the ring buffer) to a new file.

    All packet frames must be of the same kind (BLE or XN297L); otherwise a
    :class:`RecordingError` asks for a ``kind`` filter. Markers become packet comments.
    """
    _check_format(fmt)
    kinds = {f.kind for f in frames if f.kind in (KIND_BLE, KIND_XN)}
    if not kinds:
        raise RecordingError("no packets to save (empty buffer or filter matches nothing)")
    if len(kinds) > 1:
        raise RecordingError("buffer holds both BLE and XN297L frames; add a 'kind' to the filter")
    kind = kinds.pop()
    os.makedirs(directory, exist_ok=True)
    path, fileobj, writer = _open_writer(directory, name, fmt, LINKTYPES[kind])
    started, count, marks, comment = time.time(), 0, [], None
    with fileobj:
        for frame in frames:
            if frame.kind == KIND_MARK:
                marks.append({"t": frame.t_ms, "label": frame.label})
                comment = _join_comment(comment, frame.label)
            elif frame.kind == kind:
                writer.write_packet(frame.ts_us, packet_payload(frame), comment)
                comment, count = None, count + 1
    return _result(path, count, started, marks)
