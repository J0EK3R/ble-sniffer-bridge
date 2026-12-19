"""Tests of configuration validation, merging and the firmware command sequences."""

import pytest

from ble_sniffer_bridge import sniffer_config as sc


def test_ble_default_commands():
    assert sc.build_commands(sc.SnifferConfig()) == [
        "mode ble", "bch 37,38,39", "bdwell 300", "brssi -127", "badv off", "brsp on", "bfollow off"]


def test_ble_commands_after_merge():
    cfg = sc.merge(sc.SnifferConfig(), {"adv_channels": "39, 37", "dwell_ms": 50, "rssi_min": -80,
                                        "only_advertising": True, "follow_scan_rsp": False,
                                        "follow": "aa:bb:cc:dd:ee:ff,1"})
    assert sc.build_commands(cfg) == ["mode ble", "bch 39,37", "bdwell 50", "brssi -80", "badv on", "brsp off",
                                      "bfollow AABBCCDDEEFF,1"]


def test_xn_address_mode_commands():
    cfg = sc.merge(sc.SnifferConfig(), {"mode": "xn297l", "sync_mode": "address", "address": "c1c2c3c4c5",
                                        "payload_length": 8, "channels": "2, 26", "rate": "nrf2m"})
    assert sc.build_commands(cfg) == ["mode xn297l", "sync 2675882844", "len 10", "ch 2,26", "dwell 300",
                                      "rate nrf2m"]
    ctx = sc.decode_context(cfg, 4)
    assert (ctx.gen, ctx.mode, ctx.addr_len, ctx.payload_len, ctx.promiscuous, ctx.raw, ctx.rate) == \
        (4, "xn297l", 5, 8, False, False, 1)


def test_xn_promiscuous_and_raw_commands():
    cfg = sc.merge(sc.SnifferConfig(), {"mode": "xn297l", "extra_bytes": 4})
    assert sc.build_commands(cfg)[1:3] == ["sync 710F55", "len 43"]        # 5 + 32 + 2 + 4
    raw = sc.merge(cfg, {"sync_mode": "raw", "sync": "55 55 55", "raw_length": 100})
    assert sc.build_commands(raw)[1:3] == ["sync 555555", "len 100"]
    ctx = sc.decode_context(raw, 1)
    assert ctx.raw and ctx.addr_len == 3 and ctx.payload_len == 0


def test_capture_length_is_capped():
    cfg = sc.merge(sc.SnifferConfig(), {"mode": "xn297l", "payload_length": 64, "extra_bytes": 200})
    assert "len 250" in sc.build_commands(cfg)


def test_mode_switch_keeps_other_mode_values():
    cfg = sc.merge(sc.SnifferConfig(), {"dwell_ms": 77})
    cfg = sc.merge(cfg, {"mode": "xn297l"})
    cfg = sc.merge(cfg, {"mode": "ble"})
    assert cfg.dwell_ms == 77


def test_effective_shows_only_current_mode():
    assert "address" not in sc.effective(sc.SnifferConfig(mode="xn297l"))
    assert "dwell_ms" in sc.effective(sc.SnifferConfig()) and "sync_mode" not in sc.effective(sc.SnifferConfig())
    eff = sc.effective(sc.merge(sc.SnifferConfig(), {"mode": "xn297l", "sync_mode": "address", "address": "112233"}))
    assert eff["address"] == "112233" and "sync" not in eff


@pytest.mark.parametrize("updates, text", [
    ({"address": "C1C2C3"}, "not valid in mode ble"),
    ({"mode": "xn297l", "dwell_ms": 5}, "not valid in mode xn297l"),
    ({"bogus": 1}, "valid keys"),
    ({"mode": "wifi"}, "'mode'"),
    ({"adv_channels": "40"}, "advertising channel"),
    ({"dwell_ms": 70000}, "dwell_ms"),
    ({"dwell_ms": True}, "integer"),
    ({"rssi_min": 5}, "rssi_min"),
    ({"only_advertising": "yes"}, "true or false"),
    ({"follow": "nonsense"}, "device address"),
    ({"mode": "xn297l", "channels": "0-90"}, "channel"),
    ({"mode": "xn297l", "rate": "fast"}, "rate"),
    ({"mode": "xn297l", "sync_mode": "address"}, "needs an 'address'"),
    ({"mode": "xn297l", "sync_mode": "address", "address": "AABB"}, "3 to 5 bytes"),
    ({"mode": "xn297l", "address": "zz"}, "hex bytes"),
    ({"mode": "xn297l", "raw_length": 251}, "raw_length"),
    ({"mode": "xn297l", "address_length": 6}, "address_length"),
    ({"mode": "xn297l", "sync_mode": "weird"}, "sync_mode"),
])
def test_invalid_updates(updates, text):
    base = sc.SnifferConfig()
    with pytest.raises(sc.ConfigError, match=text):
        sc.merge(base, updates)
