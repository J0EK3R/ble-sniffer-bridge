"""
Decoder: firmware text line -> :class:`~ble_sniffer_bridge.model.Frame` objects.

Runs in the serial reader thread (one line at a time, in stream order), so it needs no locking
of its own. Two pieces of state matter:

* the **decode context** (:class:`DecodeContext`): how XN297L captures must be interpreted
  (address length, payload length, scrambler, ...). The engine swaps it right after the dongle
  acknowledged ``stop`` - at that point every older frame has already been decoded under the old
  context and no new frame can arrive before ``start`` - and each frame remembers the generation
  (``gen``) it was decoded with.
* the **timebase**: the device clock is a wrapping 32 bit microsecond counter. Each frame gets
  ``ts_us = anchor_host + (dev_us - anchor_dev)`` (UTC epoch microseconds), where the anchor is
  the host arrival time of the first packet. Absolute accuracy is a few ms (USB latency and PC
  clock); the spacing between frames is exact to microseconds. The anchor is renewed when the
  result drifts more than ``DRIFT_LIMIT_US`` from the arrival time (guards against a missed
  wrap or a restarted device); every renewal increments ``epoch``.
"""

from dataclasses import dataclass

from . import ble_pdu, ble_phdr, protocol, xn297l
from .model import KIND_BLE, KIND_CONN, KIND_XN, Frame

DRIFT_LIMIT_US = 2_000_000

# Names of the PDU categories that are not advertising PDUs
PDU_DATA = "DATA"


@dataclass(frozen=True)
class DecodeContext:
    """How captured frames are interpreted; one instance per configuration generation."""

    gen: int = 0
    mode: str = "ble"               # "ble" or "xn297l"
    addr_len: int = 5               # XN297L address length (raw capture: sync word length)
    payload_len: int = 0            # 0 = search the length via CRC
    scrambled: bool = True
    promiscuous: bool = False
    raw: bool = False
    rate: int = 0                   # index into xn297l.RATES


class Decoder:
    """Turns firmware lines into frames and keeps the timebase."""

    def __init__(self):
        self.ctx = DecodeContext()
        self._unwrapper = protocol.TimeUnwrapper()
        self._anchor = None         # (host_us, dev_us) or None
        self.epoch = 0

    def set_context(self, ctx: DecodeContext) -> None:
        """Use ``ctx`` for all following lines."""
        self.ctx = ctx

    def reset_timebase(self) -> None:
        """Forget the device clock (dongle restart, ``start``): the next packet re-anchors."""
        self._unwrapper = protocol.TimeUnwrapper()
        self._anchor = None
        self.epoch += 1

    def device_time(self, rx_us: int) -> int:
        """Device time that corresponds to the host time ``rx_us`` (0 before the first packet)."""
        if self._anchor is None:
            return 0
        return self._anchor[1] + (rx_us - self._anchor[0])

    def host_frame(self, kind: str, rx_us: int) -> Frame:
        """Frame for something that has no device time (marks, drops): stamped with the host clock."""
        return Frame(kind=kind, ts_us=rx_us, dev_us=self.device_time(rx_us), epoch=self.epoch,
                     gen=self.ctx.gen, ctx=self.ctx)

    def _timestamp(self, t_us: int, rx_us: int):
        """Return ``(ts_us, dev_us)`` for the raw device time ``t_us`` of a line received at ``rx_us``."""
        dev_us = self._unwrapper.unwrap(t_us)
        if self._anchor is not None and abs(self._anchor[0] + dev_us - self._anchor[1] - rx_us) > DRIFT_LIMIT_US:
            self._anchor = None
            self.epoch += 1
        if self._anchor is None:
            self._anchor = (rx_us, dev_us)
        return self._anchor[0] + dev_us - self._anchor[1], dev_us

    def decode_line(self, line: str, rx_us: int):
        """Decode one firmware line received at host time ``rx_us`` (UTC epoch microseconds).

        Returns a list of frames (possibly empty), or ``None`` if the line is not recognised.
        """
        if line.startswith("B "):
            packet = protocol.parse_ble_line(line)
            return None if packet is None else [self._ble_frame(packet, rx_us)]
        if line.startswith("P "):
            packet = protocol.parse_packet_line(line)
            return None if packet is None else [self._xn_frame(packet, rx_us)]
        if line.startswith("I "):
            return self._info_frames(line, rx_us)
        return None

    # ------------------------------------------------------------------ BLE

    def _base(self, kind: str, t_us: int, rx_us: int) -> Frame:
        """Frame with the timestamps and generation filled in."""
        ts_us, dev_us = self._timestamp(t_us, rx_us)
        return Frame(kind=kind, ts_us=ts_us, dev_us=dev_us, epoch=self.epoch, gen=self.ctx.gen, ctx=self.ctx)

    def _ble_frame(self, packet: protocol.BlePacket, rx_us: int) -> Frame:
        """Build the frame of one BLE packet (advertising or data channel)."""
        frame = self._base(KIND_BLE, packet.t_us, rx_us)
        frame.channel, frame.rssi, frame.crc_ok = packet.channel, packet.rssi, packet.crc_ok
        frame.flags, frame.phy, frame.data = packet.flags, packet.phy, packet.data
        frame.pdu = packet.data[ble_pdu.AA_LEN:-ble_pdu.CRC_LEN]
        aa = int.from_bytes(packet.data[:4], "little")
        frame.decoded["aa"] = f"{aa:08X}"
        if packet.flags & protocol.FLAG_DATA:
            frame.decoded.update(self._data_fields(packet))
        elif aa == ble_phdr.ADV_ACCESS_ADDRESS:
            frame.decoded.update(self._adv_fields(packet.data))
        return frame

    @staticmethod
    def _data_fields(packet: protocol.BlePacket) -> dict:
        """Decoded fields of a data channel packet of a followed connection."""
        fields = {
            "pdu": PDU_DATA,
            "dir": "S->M" if packet.flags & protocol.FLAG_DIR_S2M else "M->S",
            "evt": packet.evt,
            "llid": packet.data[ble_pdu.AA_LEN] & 0x03,
            "ll": ble_pdu.describe_data_pdu(packet.data),
        }
        if packet.flags & protocol.FLAG_ANCHOR:
            fields["anchor"] = True
        if packet.flags & protocol.FLAG_GAP:
            fields["gap"] = True
        return fields

    @staticmethod
    def _adv_fields(data: bytes) -> dict:
        """Decoded fields of an advertising channel packet (empty if it cannot be parsed)."""
        pdu = ble_pdu.parse_adv_packet(data)
        if pdu is None:
            return {}
        fields = {"pdu": pdu.type_name, "tx": pdu.tx_add}
        if pdu.adv_addr:
            fields["adv"] = pdu.adv_addr
        if pdu.target_addr:
            fields["target"] = pdu.target_addr
        if pdu.name:
            fields["name"] = pdu.name
        fields["conn"] = pdu.connectable
        return fields

    # --------------------------------------------------------------- XN297L

    def _xn_frame(self, packet: protocol.XnPacket, rx_us: int) -> Frame:
        """Build the frame of one XN297L / raw capture, decoded with the current context."""
        ctx = self.ctx
        frame = self._base(KIND_XN, packet.t_us, rx_us)
        frame.channel, frame.rssi = packet.channel, packet.rssi
        frame.data = xn297l.frame_bytes(
            packet.data, {"promiscuous": ctx.promiscuous, "raw": ctx.raw})
        if ctx.raw:
            # raw capture: sync word followed by the undecoded bytes, no CRC to check
            frame.crc_ok = True
            frame.pdu = frame.data
            frame.decoded = {"sync": frame.data[:ctx.addr_len].hex().upper(),
                             "raw": frame.data[ctx.addr_len:].hex().upper()}
            return frame
        result = xn297l.decode_frame(frame.data, ctx.addr_len, ctx.payload_len, ctx.scrambled)
        if result is None:
            frame.crc_ok = False            # no length with a valid CRC: keep the bytes only
            return frame
        frame.crc_ok = result["crc_ok"]
        frame.pdu = result["payload"]
        frame.decoded = {"addr": result["address_tx"].hex().upper(),
                         "plen": result["payload_len"],
                         "payload": result["payload"].hex().upper()}
        return frame

    # ------------------------------------------------------- I lines (events)

    def _info_frames(self, line: str, rx_us: int) -> list | None:
        """Frames for 'I conn ...' and 'I drop ...' lines; other I lines give ``[]``."""
        conn = protocol.parse_conn_line(line)
        if conn is not None:
            return [self._conn_frame(*conn, rx_us)]
        count = protocol.parse_drop_line(line)
        if count is not None:
            frame = self.host_frame(KIND_CONN, rx_us)
            frame.info = {"ev": "drop", "n": count}
            return [frame]
        return [] if protocol.parse_info_line(line) is not None else None

    def _conn_frame(self, kind: str, fields: dict, rx_us: int) -> Frame:
        """Frame for 'I conn new|upd|lost'; times come from the line's ``t=`` field when present."""
        t_us = protocol.conn_int(fields, "t", -1)
        frame = self._base(KIND_CONN, t_us, rx_us) if t_us >= 0 else self.host_frame(KIND_CONN, rx_us)
        info = {"ev": kind}
        if "aa" in fields:
            info["aa"] = fields["aa"].upper()
        for src, dst, factor in (("int", "int_ms", 1.25), ("to", "to_ms", 10)):
            if src in fields:
                value = protocol.conn_int(fields, src) * factor
                info[dst] = int(value) if value == int(value) else value
        for key in ("lat", "evt", "hop", "chsel", "sca"):
            if key in fields:
                info[key] = protocol.conn_int(fields, key)
        for key in ("map", "reason"):
            if key in fields:
                info[key] = fields[key]
        frame.info = info
        return frame
