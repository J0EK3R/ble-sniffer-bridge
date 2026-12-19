"""Builders for firmware lines and frames shared by the tests."""

from xn_reference import reference_frame

from ble_sniffer_bridge.decoder import DecodeContext, Decoder

AA_ADV = "D6BE898E"


def adv_hex(header0: int, payload: bytes, crc: str = "ABCDEF") -> str:
    """Hex of an advertising LL packet as the firmware reports it."""
    return AA_ADV + bytes([header0, len(payload)]).hex().upper() + payload.hex().upper() + crc


# ADV_IND of 11:22:33:44:55:66 (random address) with the name "Test"
ADV_IND_TEST = adv_hex(0x40, bytes.fromhex("665544332211") + bytes([2, 1, 6, 5, 9]) + b"Test")
# ADV_IND of 66:77:88:99:AA:BB (public address) without a name
ADV_IND_NONAME = adv_hex(0x00, bytes.fromhex("BBAA99887766") + bytes([2, 1, 6]))


def b_line(t_us, ch, rssi, flags, hexdata, phy=1, evt=0) -> str:
    """A 'B' line."""
    return f"B {t_us} {ch} {rssi} {phy} {flags:02X} {evt} {hexdata}"


def data_hex(aa: str, header0: int, payload: bytes, crc: str = "010203") -> str:
    """Hex of a data channel packet (access address given in display order, e.g. 50655A21)."""
    aa_wire = bytes.fromhex(aa)[::-1].hex().upper()
    return aa_wire + bytes([header0, len(payload)]).hex().upper() + payload.hex().upper() + crc


def xn_line(t_us, ch, rssi, addr: bytes, payload: bytes, promiscuous=True) -> str:
    """A 'P' line for an XN297L frame (promiscuous: with preamble, else address first)."""
    frame = reference_frame(addr, payload)
    return f"P {t_us} {ch} {rssi} {(frame if promiscuous else frame[3:]).hex().upper()}"


def make_decoder(**ctx) -> Decoder:
    """Decoder with the given context fields."""
    decoder = Decoder()
    decoder.set_context(DecodeContext(**ctx))
    return decoder


def decode_one(decoder: Decoder, line: str, rx_us: int = 1_000_000_000):
    """Decode a line that must produce exactly one frame."""
    frames = decoder.decode_line(line, rx_us)
    assert frames is not None and len(frames) == 1, frames
    return frames[0]
