"""
Line protocol of the sniffer dongle firmware (host side, no I/O).

The firmware sends text lines (README section 2.4 of the sniffer tools):

    P <t_us> <ch> <rssi> <hex>                          one XN297L / raw capture
    B <t_us> <ch> <rssi> <phy> <flags> <evt> <hex>      one BLE packet
    I drop n=<count>                                    reports lost inside the dongle
    I conn new|upd|lost key=value ...                   state of the followed connection
    I version=... mode=... caps=... state=...           answer of the ``info`` command
    OK / E <text>                                       answers to commands (handled by the serial link)

Every parser returns ``None`` for a malformed line: the host must tolerate garbage and unknown
lines. Adapted from ``extcap/ble_session.py`` and ``extcap/xn297l_sniffer.py`` of the sniffer
tools (see docs/origin.md).
"""

from dataclasses import dataclass

from . import ble_pdu

# Report flag bits sent by the firmware (firmware/src/ble_radio.h)
FLAG_CRC_OK = 0x01
FLAG_DIR_S2M = 0x02             # slave -> master (otherwise master -> slave)
FLAG_DATA = 0x04                # data channel packet of a followed connection
FLAG_AUX = 0x08                 # reserved: auxiliary advertising
FLAG_TRUNC = 0x10               # reserved: truncated
FLAG_ANCHOR = 0x20              # first packet of a connection event
FLAG_GAP = 0x40                 # a packet of the event was probably missed


@dataclass(frozen=True)
class BlePacket:
    """One 'B' line of the firmware."""

    t_us: int       # device time of the packet start, u32, wraps after 2^32 us (about 71.6 minutes)
    channel: int    # BLE channel index 0..39
    rssi: int       # dBm
    phy: int        # 1 = 1M, 2 = 2M, 3/4 = coded
    flags: int
    evt: int        # connection event counter (0 for advertising)
    data: bytes     # access address + header + payload + CRC, de-whitened

    @property
    def crc_ok(self) -> bool:
        """True if the dongle's hardware CRC check passed."""
        return bool(self.flags & FLAG_CRC_OK)


@dataclass(frozen=True)
class XnPacket:
    """One 'P' line of the firmware (XN297L or raw capture)."""

    t_us: int       # device time, u32, wraps
    channel: int    # RF channel = MHz - 2400
    rssi: int       # dBm
    data: bytes     # sync word + captured bytes


def parse_ble_line(line: str):
    """Parse 'B <t_us> <ch> <rssi> <phy> <flags> <evt> <hex>' into a BlePacket, or None."""
    parts = line.split()
    if len(parts) != 8 or parts[0] != "B":
        return None
    try:
        t_us, channel, rssi, phy = int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])
        flags, evt, data = int(parts[5], 16), int(parts[6]), bytes.fromhex(parts[7])
    except ValueError:
        return None
    if not 0 <= channel <= 39 or len(data) < ble_pdu.AA_LEN + ble_pdu.HEADER_LEN + ble_pdu.CRC_LEN:
        return None
    return BlePacket(t_us, channel, rssi, phy, flags, evt, data)


def parse_packet_line(line: str):
    """Parse 'P <t_us> <ch> <rssi> <hex>' into an XnPacket, or None."""
    parts = line.split()
    if len(parts) != 5 or parts[0] != "P":
        return None
    try:
        return XnPacket(int(parts[1]), int(parts[2]), int(parts[3]), bytes.fromhex(parts[4]))
    except ValueError:
        return None


def parse_info_line(line: str):
    """Parse an 'I key=value ...' line into a dict (tokens without '=' are ignored), or None."""
    if not line.startswith("I "):
        return None
    info = {}
    for token in line[2:].split():
        key, sep, value = token.partition("=")
        if sep:
            info[key] = value
    return info


def parse_conn_line(line: str):
    """Parse an 'I conn new|upd|lost key=value ...' line into (kind, fields), or None.

    Numbers stay strings; use :func:`conn_int` for decimal fields.
    """
    tokens = line.split()
    if len(tokens) < 3 or tokens[0] != "I" or tokens[1] != "conn" or tokens[2] not in ("new", "upd", "lost"):
        return None
    fields = {}
    for token in tokens[3:]:
        key, sep, value = token.partition("=")
        if sep:
            fields[key] = value
    return tokens[2], fields


def parse_drop_line(line: str):
    """Parse 'I drop n=<count>' and return the count, or None if it is not such a line."""
    if not line.startswith("I drop"):
        return None
    try:
        return int((parse_info_line(line) or {}).get("n", ""))
    except ValueError:
        return None


def conn_int(fields: dict, key: str, default=0) -> int:
    """Decimal field of a connection line (default if missing or malformed)."""
    try:
        return int(fields.get(key, default))
    except ValueError:
        return default


class TimeUnwrapper:
    """Convert the wrapping 32 bit microsecond device time into a growing counter.

    The device clock wraps every 2^32 us (about 71.6 minutes). As long as consecutive timestamps
    are less than half a period apart the unwrapped value is monotonic; a small step backwards
    (packets are reported in capture order, but a retried packet may be older) is not a wrap.
    """

    def __init__(self):
        self.last = None            # last unwrapped value

    def unwrap(self, t_us: int) -> int:
        """Return the unwrapped value for the raw 32 bit device time ``t_us``."""
        if self.last is None:
            self.last = t_us
            return t_us
        raw_last = self.last & 0xFFFFFFFF
        # signed 32 bit difference to the previous raw value
        delta = ((t_us - raw_last + 0x80000000) & 0xFFFFFFFF) - 0x80000000
        self.last += delta
        return self.last
