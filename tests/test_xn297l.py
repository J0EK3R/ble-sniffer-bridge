"""
Tests of the XN297L helpers (scrambler, CRC, frame decoder, option parsers).

Reference frames are built with an INDEPENDENT encoder that follows the BLE-domain
description (LSB-first bytes, whitening LFSR as in BLE), i.e. a different
formulation than the decoder under test. Both must agree. Adapted from
bluetooth-protocols/Tools/xn297l-sniffer/tests/test_decoder.py.
"""

import random
import unittest

from ble_sniffer_bridge import xn297l as xn

# ---------------------------------------------------------------------------
# Independent reference encoder (LSB-first / BLE domain)
# ---------------------------------------------------------------------------

def rev8(b):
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


# ---------------------------------------------------------------------------
# Python decoder tests
# ---------------------------------------------------------------------------

class PythonDecoderTests(unittest.TestCase):

    def test_scramble_table_start(self):
        self.assertEqual(xn.SCRAMBLE[:8], [0xE3, 0xB1, 0x4B, 0xEA, 0x85, 0xBC, 0xE5, 0x66])

    def test_reference_frame_starts_with_preamble(self):
        for addr, pl in SAMPLES:
            self.assertEqual(reference_frame(addr, pl)[:3], bytes([0x71, 0x0F, 0x55]))

    def test_address_to_on_air(self):
        on_air = xn.address_to_on_air(bytes.fromhex("C1C2C3C4C5"))
        self.assertEqual(on_air, bytes.fromhex("2675882844"))
        # must match the address bytes of a reference frame
        self.assertEqual(reference_frame(*SAMPLES[0])[3:8], on_air)

    def test_decode_known_length(self):
        for addr, pl in SAMPLES:
            frame = reference_frame(addr, pl)[3:]            # strip preamble
            res = xn.decode_frame(frame, len(addr), len(pl))
            self.assertTrue(res["crc_ok"])
            self.assertEqual(res["address_tx"], addr)
            self.assertEqual(res["payload"], pl)

    def test_decode_length_search_with_trailing_garbage(self):
        rnd = random.Random(1)
        for addr, pl in SAMPLES:
            frame = reference_frame(addr, pl)[3:]
            # promiscuous capture: fixed length, followed by noise
            frame += bytes(rnd.randrange(256) for _ in range(len(addr) + 34 - len(frame)))
            res = xn.decode_frame(frame, len(addr), 0)
            self.assertIsNotNone(res)
            self.assertEqual(res["payload"], pl)
            self.assertEqual(res["payload_len"], len(pl))

    def test_decode_unscrambled(self):
        addr, pl = SAMPLES[1]
        frame = reference_frame(addr, pl, scramble=False)[3:]
        res = xn.decode_frame(frame, len(addr), 0, scrambled=False)
        self.assertEqual(res["payload"], pl)

    def test_bad_crc_detected(self):
        addr, pl = SAMPLES[1]
        frame = bytearray(reference_frame(addr, pl)[3:])
        frame[7] ^= 0x01                                    # flip one payload bit
        res = xn.decode_frame(bytes(frame), len(addr), len(pl))
        self.assertFalse(res["crc_ok"])

    def test_pseudo_header(self):
        params = {"scrambled": True, "promiscuous": False, "addr_len": 5,
                  "payload_len": 10, "rate": 0}
        hdr = xn.pseudo_header(params, 2, -60, 0x12345678)
        self.assertEqual(len(hdr), xn.PSEUDO_HEADER_LEN)
        self.assertEqual(hdr.hex(), "010102c4050a000078563412")


# ---------------------------------------------------------------------------
# Channel list parsing / extcap option description
# ---------------------------------------------------------------------------

# (text, expected expanded channel list) - accepted by parser AND validation regex
VALID_CHANNELS = [
    ("2", [2]),
    ("0", [0]),
    ("100", [100]),
    ("2,26,80", [2, 26, 80]),
    (" 2 , 26 ,80 ", [2, 26, 80]),
    ("0-3", [0, 1, 2, 3]),
    ("5-5", [5]),
    ("1,20,30,40-42", [1, 20, 30, 40, 41, 42]),
    ("02,007", [2, 7]),
    ("0-83", list(range(84))),
    ("17-100", list(range(17, 101))),
]

# Rejected by the parser; INVALID_SYNTAX ones are also rejected by the regex
INVALID_SYNTAX = ["", ",", "2,", ",2", "a", "2;3", "-5", "5-", "1--3", "1-2-3", "2 3", "1.5"]
# Syntactically fine for the regex, but rejected by the parser (range order, count, 0..100)
INVALID_SEMANTICS = ["101", "5-101", "10-5", "0-100", "0-83,90", "0-41,0-42"]


class ChannelListTests(unittest.TestCase):
    def test_parse_valid(self):
        for text, expected in VALID_CHANNELS:
            with self.subTest(text=text):
                self.assertEqual(xn.parse_channels(text), expected)

    def test_parse_invalid(self):
        for text in INVALID_SYNTAX + INVALID_SEMANTICS:
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    xn.parse_channels(text)

    def test_limit_is_84_entries(self):
        self.assertEqual(len(xn.parse_channels("0-83")), 84)
        with self.assertRaises(ValueError) as ctx:
            xn.parse_channels("0-84")
        self.assertIn("84", str(ctx.exception))

    def test_error_message_is_clear(self):
        with self.assertRaises(ValueError) as ctx:
            xn.parse_channels("10-5")
        self.assertIn("n <= m", str(ctx.exception))



class OptionParserTests(unittest.TestCase):
    """parse_adv_hop / parse_rssi / parse_follow of the BLE sniffer options."""

    def test_adv_hop_valid(self):
        self.assertEqual(xn.parse_adv_hop("39, 37"), [39, 37])
        self.assertEqual(xn.parse_adv_hop("37,38,39"), [37, 38, 39])

    def test_adv_hop_invalid(self):
        for bad in ("37,37", "40", "", "36", "37,", "\u0663\u0667", "\u0663\u0667,38"):
            with self.assertRaises(ValueError, msg=bad):
                xn.parse_adv_hop(bad)

    def test_rssi_boundaries(self):
        self.assertEqual(xn.parse_rssi("-127"), -127)
        self.assertEqual(xn.parse_rssi("0"), 0)
        for bad in ("-128", "1", "abc", ""):
            with self.assertRaises(ValueError, msg=bad):
                xn.parse_rssi(bad)

    def test_follow(self):
        self.assertEqual(xn.parse_follow("aa:bb:cc:dd:ee:ff"), "AABBCCDDEEFF")
        self.assertEqual(xn.parse_follow("AABBCCDDEEFF,1"), "AABBCCDDEEFF,1")
        for off in ("off", "", "all"):
            self.assertEqual(xn.parse_follow(off), "off")
        for bad in ("AABB", "AABBCCDDEEFF,2", "GGBBCCDDEEFF"):
            with self.assertRaises(ValueError, msg=bad):
                xn.parse_follow(bad)
