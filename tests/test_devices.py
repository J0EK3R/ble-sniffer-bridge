"""Tests of the device registry: counters, RSSI statistics, filtering, sorting and the LRU limit."""

from helpers import ADV_IND_NONAME, ADV_IND_TEST, b_line, decode_one, make_decoder, xn_line
from xn_reference import SAMPLES

from ble_sniffer_bridge.decoder import Decoder
from ble_sniffer_bridge.devices import DeviceRegistry

RX = 1_800_000_000_000_000


def test_ble_device_counters():
    dec, reg = Decoder(), DeviceRegistry()
    for i, rssi in enumerate((-60, -50, -70)):
        reg.update(decode_one(dec, b_line(i, 37 + i % 2, rssi, 1, ADV_IND_TEST), RX + i * 1000))
    devices, total = reg.query(now_ms=(RX + 5000) // 1000)
    assert total == 1
    dev = devices[0]
    assert dev["id"] == "11:22:33:44:55:66,1" and dev["name"] == "Test" and dev["count"] == 3
    assert (dev["rssi_last"], dev["rssi_max"], dev["rssi_avg"]) == (-70, -50, -60.0)
    assert dev["pdus"] == ["ADV_IND"] and dev["channels"] == [37, 38]


def test_bad_crc_ble_frames_do_not_create_devices():
    dec, reg = Decoder(), DeviceRegistry()
    reg.update(decode_one(dec, b_line(1, 37, -60, 0, ADV_IND_NONAME), RX))
    assert reg.query()[1] == 0


def test_xn_device_and_filters():
    reg = DeviceRegistry()
    dec = make_decoder(mode="xn297l", promiscuous=True, addr_len=5)
    reg.update(decode_one(dec, xn_line(1, 2, -55, *SAMPLES[0]), RX))
    ble = Decoder()
    reg.update(decode_one(ble, b_line(1, 37, -40, 1, ADV_IND_TEST), RX))
    assert [d["kind"] for d in reg.query(kind="xn")[0]] == ["xn"]
    assert reg.query(kind="ble")[0][0]["rssi_max"] == -40
    assert reg.query(min_rssi=-45)[1] == 1
    assert reg.query(seen_within_s=1, now_ms=RX // 1000 + 5000)[1] == 0
    assert reg.query(sort="rssi")[0][0]["kind"] == "ble"
    assert reg.query(limit=1)[1] == 2 and len(reg.query(limit=1)[0]) == 1


def test_lru_limit_and_clear():
    reg = DeviceRegistry(limit=2)
    dec = make_decoder(mode="xn297l", promiscuous=True, addr_len=3)
    for i in range(3):
        reg.update(decode_one(dec, xn_line(i, 2, -55, bytes([0x11, 0x22, 0x30 + i]), b"\x01"), RX))
    ids = [d["id"] for d in reg.query()[0]]
    assert len(ids) == 2 and "112230" not in ids
    reg.clear()
    assert reg.query()[1] == 0
