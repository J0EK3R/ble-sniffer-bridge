"""
Independent reference encoder for XN297L frames, shared by the tests.

It follows the BLE-domain description (LSB-first bytes, whitening LFSR as in BLE), i.e. a different
formulation than the decoder under test. Adapted from the sniffer tools' test_decoder.py.
"""


def rev8(b):
    """Reverse the bit order of one byte."""
    return int(f"{b:08b}"[::-1], 2)


def rev16(v):
    return int(f"{v:016b}"[::-1], 2)


def crc16_ccitt(data, crc=0xFFFF):
    """Plain CRC-16/CCITT-FALSE (no final XOR)."""
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


class Whitening:
    """7-bit whitening LFSR in the BLE formulation, ctx = [1, v5..v0]."""

    def __init__(self, v):
        self.ctx = [1] + [(v >> (5 - i)) & 1 for i in range(6)]

    def next(self):
        c = self.ctx
        t3, t6 = c[3], c[6]
        c[3], c[2], c[1], c[0] = c[2], c[1], c[0], c[6]
        c[6], c[5] = c[5], c[4]
        c[4] = t3 ^ t6
        return c[0]

    def encode(self, data):
        out = []
        for b in data:
            for bit in range(8):          # bit 0 -> bit 7 (LSB first on air)
                b ^= self.next() << bit
            out.append(b)
        return out


def reference_frame(tx_addr, payload, scramble=True):
    """Build an XN297L frame and return it as on-air bytes (MSB-first notation).

    The buffer is assembled in the LSB-first domain (as a BLE transmitter
    would send it) and converted with rev8() at the end.
    """
    addr_on_air = list(reversed(tx_addr))
    buf = [rev8(b) for b in [0x71, 0x0F, 0x55] + addr_on_air]   # preamble + address
    buf += list(payload)                                           # payload unchanged
    crc = crc16_ccitt(addr_on_air + [rev8(b) for b in payload])
    crc = rev16(crc) ^ 0xFFFF
    buf += [crc & 0xFF, crc >> 8]                                  # little endian
    if scramble:
        buf = buf[:3] + Whitening(0x3F).encode(buf[3:])
    return bytes(rev8(b) for b in buf)


# Sample payloads (arbitrary bytes, only the encoding matters here)
SAMPLES = [
    (bytes([0xC1, 0xC2, 0xC3, 0xC4, 0xC5]), bytes([0xAD, 0x12, 0x34, 0x80, 0x80, 0x80, 0x4F, 0x52])),
    (bytes([0xC1, 0xC2, 0xC3, 0xC4, 0xC5]), bytes([0x7D, 0x12, 0x34, 0x88, 0x88, 0x88, 0x88, 0x88, 0x88, 0x82])),
    (bytes([0x11, 0x22, 0x33]), bytes([0x01])),
    (bytes([0xA0, 0xB1, 0xC2, 0xD3]), bytes(range(32))),
]


