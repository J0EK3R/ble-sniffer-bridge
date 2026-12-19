"""Tests of the engine with the fake dongle: configure/start/stop/follow, wait_for, counters, reconnect."""

import threading
import time

import pytest
from conftest import wait_until
from helpers import ADV_IND_NONAME, ADV_IND_TEST, data_hex

from ble_sniffer_bridge.sniffer_config import FIRMWARE_NO_FOLLOW, FIRMWARE_TOO_OLD, ConfigError


def sent_after(dongle, marker_index):
    return dongle.sent[marker_index:]


def test_configure_ble_sends_exact_sequence(engine, dongle):
    n = len(dongle.sent)
    result = engine.configure({"dwell_ms": 100, "adv_channels": "37,39"}, start=True)
    assert sent_after(dongle, n) == ["stop", "mode ble", "bch 37,39", "bdwell 100", "brssi -127", "badv off",
                                     "brsp on", "bfollow off", "start"]
    assert result["applied"] and result["running"] and result["config"]["dwell_ms"] == 100
    assert dongle.running and dongle.mode == "ble"


def test_configure_xn_sequence(engine, dongle):
    n = len(dongle.sent)
    engine.configure({"mode": "xn297l", "sync_mode": "address", "address": "C1C2C3C4C5", "channels": "2"}, start=True)
    assert sent_after(dongle, n) == ["stop", "mode xn297l", "sync 2675882844", "len 34", "ch 2", "dwell 300",
                                     "rate nrf1m", "start"]


def test_invalid_config_sends_nothing(engine, dongle):
    n = len(dongle.sent)
    with pytest.raises(ConfigError):
        engine.configure({"adv_channels": "40"})
    assert len(dongle.sent) == n and engine.config.adv_channels == "37,38,39"


def test_configure_keeps_running_state_by_default(engine, dongle):
    engine.start()
    assert dongle.running
    engine.configure({"dwell_ms": 10})
    assert dongle.running                      # still wanted
    engine.stop()
    engine.configure({"dwell_ms": 20})
    assert not dongle.running


def test_start_stop_without_reapplying(engine, dongle):
    engine.start()
    n = len(dongle.sent)
    engine.stop()
    engine.start()
    assert sent_after(dongle, n) == ["stop", "start"]


def test_old_firmware_gives_clear_errors(make_engine, dongle):
    dongle.version = "2.0.0"
    engine = make_engine()
    with pytest.raises(ConfigError, match="2.1.0") as info:
        engine.configure({}, start=True)
    assert str(info.value) == FIRMWARE_TOO_OLD
    assert not engine.status()["fw_ok"] and engine.status()["last_error"] == FIRMWARE_TOO_OLD


def test_follow_rejected_by_firmware(make_engine, dongle):
    engine = make_engine()
    engine.start()
    dongle.version = "2.0.0"                    # the dongle suddenly rejects bfollow
    with pytest.raises(ConfigError, match="bfollow"):
        engine.follow_device("AA:BB:CC:DD:EE:FF")
    assert FIRMWARE_NO_FOLLOW.startswith("The dongle firmware cannot follow")


def test_follow_sends_only_bfollow(engine, dongle):
    engine.start()
    n = len(dongle.sent)
    result = engine.follow_device("11:22:33:44:55:66", 1)
    assert sent_after(dongle, n) == ["bfollow 112233445566,1"] and result["follow"] == "112233445566,1"
    engine.follow_device("off")
    assert dongle.sent[-1] == "bfollow off"


def test_follow_in_xn_mode_is_an_error(engine):
    engine.configure({"mode": "xn297l"})
    with pytest.raises(ConfigError, match="only valid in mode ble"):
        engine.follow_device("AA:BB:CC:DD:EE:FF")


def test_pending_while_disconnected_and_applied_on_connect(make_engine, dongle):
    dongle.unplug()
    engine = make_engine(wait_connected=False)
    result = engine.configure({"dwell_ms": 55}, start=True)
    assert not result["applied"] and result["pending"] and engine.start()["pending"]
    dongle.replug()
    assert wait_until(lambda: engine.status()["running"])
    assert "bdwell 55" in dongle.sent and dongle.running


def test_frames_flow_into_buffer_devices_and_counters(engine, dongle):
    engine.start()
    dongle.emit_ble(1_000_000, 37, -58, 1, 0, ADV_IND_TEST)
    dongle.emit_ble(1_000_500, 38, -80, 0, 0, ADV_IND_NONAME)
    dongle.emit("I drop n=3")
    dongle.emit("garbage line")
    assert wait_until(lambda: engine.counters["unknown_lines"] == 1)
    status = engine.status()
    assert status["counters"]["frames"] == 2 and status["counters"]["crc_bad"] == 1
    assert status["counters"]["dongle_dropped"] == 3 and status["diag"] == ["garbage line"]
    assert status["buffer"]["last_seq"] == 3 and status["counters"]["rx_rate_per_s"] == 2
    devices = engine.list_devices()
    assert devices["total"] == 1 and devices["devices"][0]["name"] == "Test"


def test_get_frames_since_limit_and_filter(engine, dongle):
    engine.start()
    for i in range(5):
        dongle.emit_ble(1000 + i, 37, -50 - i, 1, 0, ADV_IND_TEST)
    assert wait_until(lambda: engine.last_seq() == 5)
    first = engine.get_frames(0, limit=2)
    assert [f.seq for f in first["frames"]] == [1, 2] and first["next_seq"] == 2 and not first["gap"]
    rest = engine.get_frames(first["next_seq"], limit=10)
    assert [f.seq for f in rest["frames"]] == [3, 4, 5] and rest["next_seq"] == 5
    assert [f.seq for f in engine.get_frames(0, spec={"rssi_min": -52})["frames"]] == [1, 2, 3]
    desc = engine.get_frames(0, limit=2, order="desc")
    assert [f.seq for f in desc["frames"]] == [5, 4]


def test_wait_for_already_present_and_later_and_timeout(engine, dongle):
    engine.start()
    dongle.emit_ble(1000, 37, -50, 1, 0, ADV_IND_TEST)
    assert wait_until(lambda: engine.last_seq() == 1)
    present = engine.wait_for({"name": "Test"}, since=0, timeout_s=1)
    assert present["matched"] and present["waited_ms"] < 500 and present["next_seq"] == 1
    seq = engine.last_seq()
    threading.Timer(0.2, lambda: dongle.emit_ble(2000, 38, -50, 1, 0, ADV_IND_TEST)).start()
    later = engine.wait_for({"channel": 38}, since=seq, timeout_s=3)
    assert later["matched"] and later["frames"][0].channel == 38
    started = time.monotonic()
    missed = engine.wait_for({"channel": 39}, since=seq, timeout_s=0.3)
    assert not missed["matched"] and missed["timed_out"] and time.monotonic() - started >= 0.3


def test_wait_for_count_and_default_since(engine, dongle):
    engine.start()
    dongle.emit_ble(1, 37, -50, 1, 0, ADV_IND_TEST)
    assert wait_until(lambda: engine.last_seq() == 1)
    # default since = now: the old frame does not count
    assert not engine.wait_for({}, timeout_s=0.2)["matched"]
    for i in range(3):
        threading.Timer(0.05 * (i + 1), lambda i=i: dongle.emit_ble(10 + i, 37, -50, 1, 0, ADV_IND_TEST)).start()
    result = engine.wait_for({"name": "Test"}, timeout_s=3, count=3)
    assert result["matched"] and len(result["frames"]) == 3


def test_wait_for_matches_marks_and_conn_events(engine, dongle):
    engine.start()
    engine.follow_device("11:22:33:44:55:66", 1)
    seq = engine.last_seq()
    mark = engine.mark("before-cmd")
    dongle.emit("I conn new aa=50655A21 int=24 t=5")
    dongle.emit_ble(7, 12, -60, 0x05, 3, data_hex("50655A21", 0x03, bytes([0x02, 0x13])))
    assert engine.wait_for({"label": "before"}, since=seq - 1, timeout_s=1)["frames"][0].seq == mark.seq
    assert engine.wait_for({"kind": "conn"}, since=seq, timeout_s=2)["matched"]
    assert engine.wait_for({"kind": "conn", "where": {"ev": "new", "aa": "50655A21"}}, since=seq,
                           timeout_s=2)["matched"]
    llt = engine.wait_for({"where": {"ll": "LL control LL_TERMINATE_IND"}}, since=seq, timeout_s=2)
    assert llt["matched"]
    follow = engine.status()["follow"]
    assert follow["connected"] and follow["aa"] == "50655A21"


def test_wait_for_returns_when_link_is_down(engine, dongle):
    engine.start()
    dongle.unplug()
    result = engine.wait_for({"name": "x"}, timeout_s=5)
    assert not result["matched"] and not result["timed_out"] and result["link"] == "disconnected"


def test_clear_buffer_keeps_numbering(engine, dongle):
    engine.start()
    dongle.emit_ble(1, 37, -50, 1, 0, ADV_IND_TEST)
    assert wait_until(lambda: engine.last_seq() == 1)
    assert engine.clear_buffer() == {"cleared": 1, "last_seq": 1}
    assert engine.list_devices()["total"] == 0 and engine.mark("x").seq == 2


def test_reconnect_reapplies_configuration_and_restarts(engine, dongle):
    engine.configure({"dwell_ms": 123}, start=True)
    dongle.unplug()
    assert wait_until(lambda: engine.link.state == "disconnected")
    assert not engine.status()["running"]
    dongle.replug()
    assert wait_until(lambda: engine.status()["running"])
    assert dongle.mode == "ble" and dongle.running and "bdwell 123" in dongle.sent[-8:]
    assert engine.status()["counters"]["reconnects"] == 1
    dongle.emit_ble(5, 37, -50, 1, 0, ADV_IND_TEST)
    assert wait_until(lambda: engine.last_seq() >= 1)


def test_decoder_context_follows_configuration(engine, dongle):
    engine.configure({"mode": "xn297l", "sync_mode": "promiscuous", "address_length": 5}, start=True)
    dongle.emit_xn(100, 2, -50, bytes.fromhex("C1C2C3C4C5"), bytes([0xAD, 1, 2]))
    assert wait_until(lambda: engine.last_seq() == 1)
    frame = engine.get_frames(0)["frames"][0]
    assert frame.kind == "xn" and frame.decoded["addr"] == "C1C2C3C4C5" and frame.gen >= 1


def test_subscribers_and_sinks_get_frames(engine, dongle):
    got = []

    class Sub:
        def offer(self, frame):
            got.append(frame.seq)

    engine.subscribers.append(Sub())
    engine.start()
    engine.mark("m")
    assert got == [1]


def test_disconnect_and_connect(engine, dongle):
    engine.disconnect()
    assert engine.status()["link"] == "released"
    assert not engine.configure({"dwell_ms": 9})["applied"]
    engine.connect()
    assert wait_until(lambda: engine.status()["link"] == "connected")
    assert wait_until(lambda: "bdwell 9" in dongle.sent)


def test_recording_through_the_engine_and_auto_stop_on_mode_change(engine, dongle):
    engine.start()
    engine.record_start("bench")
    dongle.emit_ble(1000, 37, -50, 1, 0, ADV_IND_TEST)
    assert wait_until(lambda: engine.last_seq() == 1)
    assert engine.status()["recording"]["frames"] == 1
    result = engine.configure({"mode": "xn297l"})
    assert result["recording_stopped"]["frames"] == 1 and engine.status()["recording"] is None
    assert engine.recorder.list()[0]["file"] == result["recording_stopped"]["file"]


def test_save_pcap_exports_ring_buffer(engine, dongle):
    engine.start()
    dongle.emit_ble(1000, 37, -50, 1, 0, ADV_IND_TEST)
    assert wait_until(lambda: engine.last_seq() == 1)
    engine.mark("hello")
    dongle.emit_ble(2000, 38, -50, 1, 0, ADV_IND_TEST)
    assert wait_until(lambda: engine.last_seq() == 3)
    result = engine.save_pcap("back", spec={"channel": 38})
    assert result["frames"] == 1 and result["marks"][0]["label"] == "hello"
    assert engine.save_pcap("upto", until=1)["frames"] == 1


# ------------------------------------------------------------------ fixes (0.1.1)

def test_get_frames_since_zero_after_clear_is_no_gap(engine, dongle):
    engine.start()
    for i in range(3):
        engine.mark(f"m{i}")
    engine.clear_buffer()
    assert engine.get_frames(since=0)["gap"] is False
    engine.mark("after")
    answer = engine.get_frames(since=0)
    assert answer["gap"] is False and [f.label for f in answer["frames"]] == ["after"]


def test_follow_connected_resets_when_follow_is_switched_off(engine, dongle):
    engine.start()
    engine.follow_device("11:22:33:44:55:66", 1)
    dongle.emit("I conn new aa=50655A21 int=24 t=5")
    assert wait_until(lambda: engine.status()["follow"]["connected"])
    engine.follow_device("off")
    assert engine.status()["follow"] == {"addr": None, "connected": False}
    engine.follow_device("11:22:33:44:55:66", 1)        # the old event must not revive the state
    assert engine.status()["follow"]["connected"] is False


def test_follow_connected_resets_when_mode_changes(engine, dongle):
    engine.start()
    engine.follow_device("11:22:33:44:55:66", 1)
    dongle.emit("I conn new aa=50655A21 int=24 t=5")
    assert wait_until(lambda: engine.status()["follow"]["connected"])
    engine.configure({"mode": "xn297l"})
    assert engine.status()["follow"]["connected"] is False
    engine.configure({"mode": "ble"})
    assert engine.status()["follow"]["connected"] is False
