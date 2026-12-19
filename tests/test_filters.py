"""Tests of the frame filters: every key, wildcards, combinations and invalid input."""

import pytest
from helpers import ADV_IND_NONAME, ADV_IND_TEST, b_line, data_hex, decode_one, make_decoder, xn_line
from xn_reference import SAMPLES

from ble_sniffer_bridge.decoder import Decoder
from ble_sniffer_bridge.filters import FilterError, compile_filter

RX = 1_800_000_000_000_000


@pytest.fixture
def frames():
    """A small zoo of frames: two advertisers, a data packet, an XN297L frame, a mark, a conn event."""
    dec = Decoder()
    adv = decode_one(dec, b_line(1, 37, -58, 1, ADV_IND_TEST), RX)
    noname = decode_one(dec, b_line(2, 38, -80, 0, ADV_IND_NONAME), RX)
    data = decode_one(dec, b_line(3, 12, -61, 0x05 | 0x20, data_hex("50655A21", 0x03, bytes([0x02, 0x13]))), RX)
    xn_dec = make_decoder(mode="xn297l", promiscuous=True, addr_len=5)
    xn = decode_one(xn_dec, xn_line(4, 2, -55, *SAMPLES[0]), RX)
    mark = dec.host_frame("mark", RX)
    mark.label = "before-cmd 1"
    conn = decode_one(dec, "I conn new aa=50655A21 int=24 t=5", RX)
    return {"adv": adv, "noname": noname, "data": data, "xn": xn, "mark": mark, "conn": conn}


def matches(spec, frames):
    flt = compile_filter(spec)
    return sorted(name for name, f in frames.items() if flt.match(f))


def test_empty_filter_matches_everything(frames):
    assert len(matches({}, frames)) == 6 and len(matches(None, frames)) == 6


def test_kind(frames):
    assert matches({"kind": "ble"}, frames) == ["adv", "data", "noname"]
    assert matches({"kind": ["mark", "conn"]}, frames) == ["conn", "mark"]


def test_mac_and_address(frames):
    assert matches({"mac": "11:22:33:44:55:66"}, frames) == ["adv"]
    assert matches({"mac": "aabbccddeeff"}, frames) == []
    assert matches({"mac": ["112233445566", "66:77:88:99:aa:bb"]}, frames) == ["adv", "noname"]
    assert matches({"address": "c1c2c3c4c5"}, frames) == ["xn"]
    assert matches({"address": "C1C2C3C4C6"}, frames) == []


def test_aa_name_channel(frames):
    assert matches({"aa": "50655a21"}, frames) == ["data"]
    assert matches({"aa": "8E89BED6"}, frames) == ["adv", "noname"]
    assert matches({"name": "tes"}, frames) == ["adv"]
    assert matches({"channel": 37}, frames) == ["adv"]
    assert matches({"channel": [37, 2]}, frames) == ["adv", "xn"]


def test_rssi_and_crc(frames):
    assert matches({"rssi_min": -60}, frames) == ["adv", "xn"]
    assert matches({"rssi_max": -60}, frames) == ["data", "noname"]
    assert matches({"crc_ok": True, "kind": "ble"}, frames) == ["adv", "data"]
    assert matches({"crc_ok": False}, frames) == ["noname"]


def test_pdu_dir_where(frames):
    assert matches({"pdu": "adv_ind"}, frames) == ["adv", "noname"]
    assert matches({"pdu": "data"}, frames) == ["data"]
    assert matches({"dir": "M->S"}, frames) == ["data"]
    assert matches({"dir": "S->M"}, frames) == []
    assert matches({"where": {"evt": 0, "ll": "LL control LL_TERMINATE_IND"}}, frames) == ["data"]
    assert matches({"where": {"tx": 1}}, frames) == ["adv"]


def test_hex_pattern_wildcard_and_offset(frames):
    assert matches({"hex": "7D??A7"}, {"x": make_xn(bytes.fromhex("007D12A7FF"))}) == ["x"]
    assert matches({"hex": "AD1234"}, frames) == ["xn"]
    assert matches({"hex": "AD??34", "offset": 0}, frames) == ["xn"]
    assert matches({"hex": "AD??34", "offset": 1}, frames) == []
    assert matches({"hex": "12 34"}, frames) == ["xn"]
    assert matches({"hex": "0209"}, frames) == []


def make_xn(pdu: bytes):
    """An XN frame whose searchable payload is ``pdu``."""
    dec = make_decoder(mode="xn297l", promiscuous=True, addr_len=5)
    frame = decode_one(dec, xn_line(1, 2, -50, bytes.fromhex("C1C2C3C4C5"), pdu), RX)
    return frame


def test_label_and_combination(frames):
    assert matches({"label": "before"}, frames) == ["mark"]
    assert matches({"kind": "ble", "rssi_min": -70, "crc_ok": True}, frames) == ["adv", "data"]


@pytest.mark.parametrize("spec", [
    {"bogus": 1}, "text", {"kind": "radio"}, {"mac": "12"}, {"aa": "xyz"}, {"address": "AA"}, {"channel": "x"},
    {"rssi_min": True}, {"crc_ok": "yes"}, {"dir": "up"}, {"hex": "ABC"}, {"hex": "ZZ"}, {"hex": "AA" * 129},
    {"offset": 1}, {"hex": "AA", "offset": -1}, {"where": "x"}, {"hex": ""},
])
def test_invalid_filters_raise(spec):
    with pytest.raises(FilterError):
        compile_filter(spec)


def test_unknown_key_error_lists_valid_keys():
    with pytest.raises(FilterError, match="valid keys"):
        compile_filter({"colour": "red"})


def test_where_matches_connection_event_fields(frames):
    assert matches({"kind": "conn", "where": {"ev": "new"}}, frames) == ["conn"]
    assert matches({"where": {"ev": "new", "aa": "50655A21"}}, frames) == ["conn"]
    assert matches({"kind": "conn", "where": {"ev": "lost"}}, frames) == []
    assert matches({"where": {"tx": 1}}, frames) == ["adv"]    # packets still use the decoded fields
