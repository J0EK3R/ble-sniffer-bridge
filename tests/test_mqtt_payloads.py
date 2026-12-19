"""Tests of the pure MQTT helpers: topics, payloads, token bucket, de-duplication."""

import json

from helpers import ADV_IND_TEST, b_line, data_hex, decode_one, make_decoder, xn_line
from xn_reference import SAMPLES

from ble_sniffer_bridge.decoder import Decoder
from ble_sniffer_bridge.mqtt_publisher import Dedupe, TokenBucket, build_frame_topic, build_payload, build_status

RX = 1_800_000_000_000_000
BASE = "ble-sniffer/pc1"


class Clock:
    """Manual clock."""

    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def test_topics():
    dec = Decoder()
    adv = decode_one(dec, b_line(1, 37, -50, 1, ADV_IND_TEST), RX)
    assert build_frame_topic(BASE, adv) == f"{BASE}/frames/ble/112233445566"
    data = decode_one(dec, b_line(2, 12, -50, 0x05, data_hex("50655A21", 0x01, b"")), RX)
    assert build_frame_topic(BASE, data) == f"{BASE}/frames/ble/conn/50655a21"
    other = decode_one(dec, b_line(3, 37, -50, 1, "D6BE898E" + "4005" + "00" * 3 + "ABCDEF"), RX)
    assert build_frame_topic(BASE, other) == f"{BASE}/frames/ble/_other"
    xn = decode_one(make_decoder(mode="xn297l", promiscuous=True, addr_len=5), xn_line(4, 2, -55, *SAMPLES[0]), RX)
    assert build_frame_topic(BASE, xn) == f"{BASE}/frames/xn297l/c1c2c3c4c5"
    raw = decode_one(make_decoder(mode="xn297l", raw=True, addr_len=3), "P 1 40 -55 AAAAAA0380", RX)
    assert build_frame_topic(BASE, raw) == f"{BASE}/frames/xn297l/_raw"
    mark = dec.host_frame("mark", RX)
    mark.label = "m"
    assert build_frame_topic(BASE, mark) == f"{BASE}/marker"
    conn = decode_one(dec, "I drop n=1", RX)
    assert build_frame_topic(BASE, conn) == f"{BASE}/event"


def test_payload_is_the_full_shape_with_limited_hex():
    frame = decode_one(Decoder(), b_line(1, 12, -50, 0x05, data_hex("50655A21", 0x02, bytes(range(100)))), RX)
    payload = json.loads(build_payload(frame))
    assert payload["hex"] == frame.data[:64].hex().upper() and payload["n"] == len(frame.data) == 109
    assert payload["ts_us"] == RX and payload["epoch"] == 0 and payload["aa"] == "50655A21"
    assert ", " not in build_payload(frame) and ": " not in build_payload(frame)     # compact JSON


def test_status_payload():
    status = {"fw": "2.1.0", "link": "connected", "mode": "ble", "running": True, "port": "COM7",
              "follow": {"addr": None, "connected": False}, "buffer": {"last_seq": 9, "count": 9},
              "counters": {"frames": 3}}
    built = build_status(status)
    assert built["online"] is True and built["buffer"] == {"last_seq": 9} and built["counters"] == {"frames": 3}


def test_token_bucket():
    clock = Clock()
    bucket = TokenBucket(2, clock=clock)
    assert [bucket.allow() for _ in range(3)] == [True, True, False]
    clock.now += 0.5
    assert bucket.allow() and not bucket.allow()
    clock.now += 100
    assert [bucket.allow() for _ in range(3)] == [True, True, False]        # burst capped at the rate


def test_dedupe_window_and_scope():
    clock = Clock()
    dedupe = Dedupe(1000, clock)
    dec = Decoder()
    adv = decode_one(dec, b_line(1, 37, -50, 1, ADV_IND_TEST), RX)
    changed = decode_one(dec, b_line(2, 37, -50, 1, ADV_IND_TEST.replace("54657374", "54657375")), RX)
    assert not dedupe.is_duplicate(adv)
    assert dedupe.is_duplicate(adv) and not dedupe.is_duplicate(changed)
    clock.now += 1.5
    assert not dedupe.is_duplicate(adv)
    data = decode_one(dec, b_line(3, 12, -50, 0x05, data_hex("50655A21", 0x01, b"")), RX)
    assert not dedupe.is_duplicate(data) and not dedupe.is_duplicate(data)
    xn = decode_one(make_decoder(mode="xn297l", promiscuous=True, addr_len=5), xn_line(4, 2, -55, *SAMPLES[0]), RX)
    assert not dedupe.is_duplicate(xn) and not dedupe.is_duplicate(xn)
