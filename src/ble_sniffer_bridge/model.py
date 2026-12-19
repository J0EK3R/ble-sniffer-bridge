"""
Frame model: one decoded record of the capture stream (packet, marker or connection event).

A :class:`Frame` is created by the decoder (reader thread), stored in the ring buffer and then
only read (by MCP tools, MQTT, the recorder), so it is treated as immutable after ``seq`` was
assigned by the buffer.

JSON shape (``to_json``), omitted keys are absent. ``t`` is UTC epoch milliseconds, ``d`` the
unwrapped device time in microseconds (exact spacing between frames of one epoch)::

    compact BLE adv   {"seq":12,"t":..,"d":..,"k":"ble","ch":37,"rssi":-58,"crc":1,"pdu":"ADV_IND",
                       "adv":"11:22:33:44:55:66","name":"Test","hex":"..","n":29}
    compact BLE data  {"seq":..,"k":"ble","ch":12,"dir":"M->S","evt":5,"ll":"LL control ..",
                       "aa":"50655A21","hex":"..","n":..}
    compact XN297L    {"seq":..,"k":"xn","ch":2,"rssi":-55,"crc":1,"addr":"C1C2C3C4C5","payload":"..","n":8}
    mark              {"seq":..,"k":"mark","t":..,"label":".."}
    conn              {"seq":..,"k":"conn","t":..,"ev":"new","aa":"..","int_ms":30,..}
"""

from dataclasses import dataclass, field

KIND_BLE = "ble"
KIND_XN = "xn"
KIND_MARK = "mark"
KIND_CONN = "conn"

DETAIL_COMPACT = "compact"
DETAIL_FULL = "full"
DETAIL_HEX = "hex"
DETAILS = (DETAIL_COMPACT, DETAIL_FULL, DETAIL_HEX)

HEX_BYTES_DEFAULT = 48
HEX_BYTES_MAX = 300

# decoded fields that appear in the compact shape (full adds all others)
_COMPACT_FIELDS = ("pdu", "adv", "name", "dir", "evt", "ll", "aa", "anchor", "gap", "addr", "payload", "sync", "raw")


@dataclass
class Frame:
    """One record of the capture stream."""

    kind: str                       # "ble", "xn", "mark" or "conn"
    ts_us: int                      # UTC epoch microseconds (host clock mapped via the device clock)
    dev_us: int = 0                 # unwrapped device time in microseconds
    epoch: int = 0                  # timebase epoch (increments when the device clock is re-anchored)
    gen: int = 0                    # configuration generation the frame was received under
    channel: int | None = None      # BLE channel index 0..39 or XN297L RF channel (MHz - 2400)
    rssi: int | None = None         # dBm
    crc_ok: bool | None = None      # None for marks and connection events
    flags: int = 0                  # firmware flag bits (BLE)
    phy: int = 1                    # BLE PHY as reported by the firmware
    data: bytes = b""               # BLE: AA + PDU + CRC; XN: on-air bytes starting at the address
    pdu: bytes = b""                # searchable body: BLE header+payload, XN payload, raw capture
    decoded: dict = field(default_factory=dict)
    label: str | None = None        # marks
    info: dict | None = None        # connection events
    ctx: object = None              # DecodeContext the frame was decoded with (XN pseudo header)
    seq: int = 0                    # assigned by the ring buffer

    @property
    def t_ms(self) -> int:
        """UTC epoch milliseconds."""
        return self.ts_us // 1000

    def to_json(self, detail: str = DETAIL_COMPACT, hex_bytes: int = HEX_BYTES_DEFAULT) -> dict:
        """Return the JSON-serialisable dict of this frame for the given ``detail`` level."""
        if self.kind == KIND_MARK:
            return {"seq": self.seq, "k": KIND_MARK, "t": self.t_ms, "label": self.label}
        if self.kind == KIND_CONN:
            return {"seq": self.seq, "k": KIND_CONN, "t": self.t_ms, **(self.info or {})}
        hex_bytes = max(0, min(hex_bytes, HEX_BYTES_MAX))
        out = {"seq": self.seq, "t": self.t_ms, "d": self.dev_us}
        hex_text = self.data[:hex_bytes].hex().upper()
        if detail == DETAIL_HEX:
            out["hex"] = hex_text
            return out
        out["k"] = self.kind
        out["ch"] = self.channel
        out["rssi"] = self.rssi
        out["crc"] = 1 if self.crc_ok else 0
        for key, value in self.decoded.items():
            if detail == DETAIL_FULL or key in _COMPACT_FIELDS:
                out[key] = value
        if detail == DETAIL_FULL:
            out["ts_us"] = self.ts_us
            out["epoch"] = self.epoch
            out["flags"] = self.flags
        out["hex"] = hex_text
        out["n"] = len(self.data)
        return out
