"""
Tests of the XN297L helpers (scrambler, CRC, frame decoder, option parsers).

Reference frames are built with an INDEPENDENT encoder that follows the BLE-domain
description (LSB-first bytes, whitening LFSR as in BLE), i.e. a different
formulation than the decoder under test. Both must agree. Adapted from
bluetooth-protocols/Tools/xn297l-sniffer/tests/test_decoder.py.
"""

import random
import unittest

from xn_reference import SAMPLES, reference_frame

from ble_sniffer_bridge import xn297l as xn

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
