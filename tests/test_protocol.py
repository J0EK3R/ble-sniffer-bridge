"""Tests of the firmware line parsers and the device time unwrapper (incl. garbage input)."""

import pytest
from helpers import ADV_IND_TEST, b_line
from xn_reference import SAMPLES, reference_frame

from ble_sniffer_bridge import protocol, xn297l


def test_b_line():
    pkt = protocol.parse_ble_line(b_line(1234, 38, -62, 1, ADV_IND_TEST))
    assert (pkt.t_us, pkt.channel, pkt.rssi, pkt.phy) == (1234, 38, -62, 1)
    assert pkt.crc_ok
    assert pkt.data.hex().upper() == ADV_IND_TEST


def test_flags_are_hex():
    pkt = protocol.parse_ble_line(f"B 1 37 -50 1 1A 0 {ADV_IND_TEST}")
    assert pkt.flags == 0x1A
    assert not pkt.crc_ok


@pytest.mark.parametrize("line", [
    "", "B", "B 1 2 3", "P 1 2 -50 AABB", f"B x 38 -62 1 1 0 {ADV_IND_TEST}", "B 1 38 -62 1 1 0 ZZ",
    "B 1 38 -62 1 1 0 AABB", f"B 1 99 -62 1 1 0 {ADV_IND_TEST}", "B 1 38 -62 1 1 0 ABC",
    f"B 1 38 -62 1 1 0 {ADV_IND_TEST} extra",
])
def test_garbage_b_lines_are_rejected(line):
    assert protocol.parse_ble_line(line) is None


def test_info_and_conn_lines():
    info = protocol.parse_info_line("I version=2.1.0 mode=ble caps=ble state=running")
    assert info == {"version": "2.1.0", "mode": "ble", "caps": "ble", "state": "running"}
    assert protocol.parse_info_line("OK") is None
    kind, fields = protocol.parse_conn_line("I conn new aa=50655A21 int=24 lat=0 to=200 map=FFFFFFFF1F t=99")
    assert kind == "new" and fields["aa"] == "50655A21"
    assert protocol.conn_int(fields, "int") == 24
    assert protocol.conn_int(fields, "missing", 7) == 7
    assert protocol.parse_conn_line("I conn weird") is None
    assert protocol.parse_conn_line("I conn") is None


def test_drop_line():
    assert protocol.parse_drop_line("I drop n=17") == 17
    assert protocol.parse_drop_line("I drop n=x") is None
    assert protocol.parse_drop_line("I conn new") is None


def test_packet_line_and_xn_roundtrip():
    addr, payload = SAMPLES[1]
    full = reference_frame(addr, payload)
    pkt = protocol.parse_packet_line(f"P 123456 2 -60 {full.hex().upper()}")
    assert (pkt.t_us, pkt.channel, pkt.rssi) == (123456, 2, -60)
    frame = xn297l.frame_bytes(pkt.data, {"promiscuous": True})
    assert xn297l.decode_frame(frame, 5, 0)["payload"] == payload
    # address mode: the firmware reports sync (= scrambled address) + bytes, no preamble
    frame = xn297l.frame_bytes(full[3:], {"promiscuous": False})
    assert xn297l.decode_frame(frame, 5, len(payload))["payload"] == payload


@pytest.mark.parametrize("line", ["", "P", "P 1 2 3", "P 1 2 -3 ZZ", "P a 2 -3 AABB", "B 1 2 3 4 5 6 AA"])
def test_garbage_p_lines_are_rejected(line):
    assert protocol.parse_packet_line(line) is None


def test_unwrap_monotonic_and_wrap():
    u = protocol.TimeUnwrapper()
    assert [u.unwrap(t) for t in (10, 20, 1000)] == [10, 20, 1000]
    u = protocol.TimeUnwrapper()
    u.unwrap(0xFFFFFF00)
    assert u.unwrap(0x00000100) == 0x100000100           # wrapped once
    assert u.unwrap(0x00000200) == 0x100000200


def test_small_step_backwards_is_not_a_wrap():
    u = protocol.TimeUnwrapper()
    u.unwrap(5000)
    assert u.unwrap(4000) == 4000


def test_two_wraps():
    u = protocol.TimeUnwrapper()
    values = [u.unwrap(t) for t in (0xF0000000, 0x30000000, 0x70000000, 0xB0000000, 0xF0000000, 0x30000000)]
    assert values[1] == 0x130000000
    assert values[-1] == 0x230000000
