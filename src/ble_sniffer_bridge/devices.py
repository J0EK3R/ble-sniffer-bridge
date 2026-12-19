"""
Registry of the devices seen on the air, with counters (for the ``list_devices`` tool).

BLE devices are keyed by ``(advertiser address, address type)`` and only updated by advertising
frames with a good CRC; XN297L devices by their TX address. The registry is a bounded LRU: when
more than ``limit`` devices exist the least recently seen one is dropped. Not thread safe on
its own (the engine guards it).
"""

from collections import OrderedDict
from dataclasses import dataclass, field

from .model import KIND_BLE, KIND_XN

LIMIT_DEFAULT = 500


@dataclass
class DeviceEntry:
    """Statistics of one device."""

    kind: str
    id: str
    name: str | None = None
    count: int = 0
    crc_bad: int = 0
    first_ms: int = 0
    last_ms: int = 0
    rssi_last: int = 0
    rssi_max: int = -128
    rssi_sum: int = 0
    pdus: set = field(default_factory=set)
    channels: set = field(default_factory=set)

    def to_json(self) -> dict:
        """JSON shape used by ``list_devices``."""
        out = {"kind": self.kind, "id": self.id, "count": self.count, "rssi_last": self.rssi_last,
               "rssi_max": self.rssi_max, "rssi_avg": round(self.rssi_sum / max(1, self.count - self.crc_bad), 1),
               "first_ms": self.first_ms, "last_ms": self.last_ms, "pdus": sorted(self.pdus),
               "channels": sorted(self.channels)}
        if self.name:
            out["name"] = self.name
        if self.crc_bad:
            out["crc_bad"] = self.crc_bad
        return out


class DeviceRegistry:
    """Bounded LRU table of devices."""

    def __init__(self, limit: int = LIMIT_DEFAULT):
        self.limit = limit
        self._devices = OrderedDict()   # key -> DeviceEntry, least recently seen first

    def clear(self) -> None:
        """Forget all devices."""
        self._devices.clear()

    @staticmethod
    def _key(frame):
        """``(kind, id)`` of the device a frame belongs to, or None if it has no device."""
        if frame.kind == KIND_BLE and frame.crc_ok and "adv" in frame.decoded:
            return KIND_BLE, f"{frame.decoded['adv']},{frame.decoded.get('tx', 0)}"
        if frame.kind == KIND_XN and "addr" in frame.decoded:
            return KIND_XN, frame.decoded["addr"]
        return None

    def update(self, frame) -> None:
        """Count ``frame`` for its device (frames without a device are ignored)."""
        key = self._key(frame)
        if key is None:
            return
        entry = self._devices.get(key)
        if entry is None:
            entry = self._devices[key] = DeviceEntry(kind=key[0], id=key[1], first_ms=frame.t_ms)
        self._devices.move_to_end(key)
        entry.count += 1
        entry.last_ms = frame.t_ms
        entry.channels.add(frame.channel)
        if frame.decoded.get("pdu"):
            entry.pdus.add(frame.decoded["pdu"])
        if frame.decoded.get("name"):
            entry.name = frame.decoded["name"]
        if frame.crc_ok:
            entry.rssi_last = frame.rssi
            entry.rssi_max = max(entry.rssi_max, frame.rssi)
            entry.rssi_sum += frame.rssi
        else:
            entry.crc_bad += 1
        while len(self._devices) > self.limit:
            self._devices.popitem(last=False)

    def query(self, kind: str = "all", min_rssi: int | None = None, seen_within_s: float | None = None,
              sort: str = "last_seen", limit: int = 30, now_ms: int = 0) -> tuple:
        """Return ``(entries as JSON dicts, total matching)`` for the ``list_devices`` tool."""
        entries = [e for e in self._devices.values() if kind in ("all", e.kind)]
        if min_rssi is not None:
            entries = [e for e in entries if e.rssi_max >= min_rssi]
        if seen_within_s is not None:
            entries = [e for e in entries if now_ms - e.last_ms <= seen_within_s * 1000]
        keys = {"last_seen": lambda e: -e.last_ms, "rssi": lambda e: -e.rssi_max, "count": lambda e: -e.count}
        entries.sort(key=keys[sort])
        return [e.to_json() for e in entries[:limit]], len(entries)
