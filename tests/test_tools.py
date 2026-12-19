"""Tests of every MCP tool (happy path + error path), schema validation, limits and answer truncation."""

import json

import pytest
from conftest import wait_until
from helpers import ADV_IND_NONAME, ADV_IND_TEST, adv_hex

from ble_sniffer_bridge import __version__
from ble_sniffer_bridge.mcp_server import McpServer
from ble_sniffer_bridge.tools import Limits, ToolContext


@pytest.fixture
def server(engine):
    """An MCP server object (not listening) for in-process calls."""
    srv = McpServer(ToolContext(engine), port=0)
    yield srv
    srv.httpd.server_close()


@pytest.fixture
def call(server):
    """``call(name, **args) -> (payload, is_error)``"""
    def invoke(tool, **args):
        reply = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": tool, "arguments": args}})
        result = reply["result"]
        return json.loads(result["content"][0]["text"]), result["isError"]
    return invoke


def emit_adv(dongle, n, start=0):
    for i in range(start, start + n):
        dongle.emit_ble(1000 + i, 37 + i % 3, -50, 1, 0, ADV_IND_TEST)


def test_every_tool_is_listed_with_a_schema(server):
    names = {t.name for t in server.tools.values()}
    assert names == {"status", "configure", "start", "stop", "follow_device", "get_frames", "wait_for", "mark",
                     "record_start", "record_stop", "save_pcap", "list_recordings", "list_devices", "clear_buffer",
                     "disconnect", "connect"}
    for tool in server.tools.values():
        assert tool.schema["additionalProperties"] is False and tool.description


def test_status(call):
    payload, err = call("status")
    assert not err and payload["version"] == __version__ and payload["link"] == "connected" and payload["fw_ok"]
    assert payload["buffer"]["last_seq"] == 0 and payload["mqtt"] == {"enabled": False}
    assert payload["config"]["mode"] == "ble" and payload["recording"] is None


def test_configure_start_stop(call, dongle):
    payload, err = call("configure", dwell_ms=100, start=True)
    assert not err and payload["applied"] and payload["running"] and "bdwell 100" in dongle.sent
    assert call("stop")[0]["running"] is False
    assert call("start")[0]["running"] is True


def test_configure_errors(call):
    payload, err = call("configure", address="C1C2C3")
    assert err and "not valid in mode ble" in payload["error"]
    payload, err = call("configure", dwell_ms=99999)
    assert err and "dwell_ms" in payload["error"]
    payload, err = call("configure", bogus=1)
    assert err and "unknown argument" in payload["error"] and "hint" in payload


def test_follow_device(call, dongle):
    call("start")
    payload, err = call("follow_device", address="AA:BB:CC:DD:EE:FF", type=1)
    assert not err and payload["follow"] == "AABBCCDDEEFF,1" and dongle.sent[-1] == "bfollow AABBCCDDEEFF,1"
    payload, err = call("follow_device", address="nonsense")
    assert err and "device address" in payload["error"]
    assert call("follow_device")[1]                      # missing required argument


def test_get_frames_shapes(call, dongle, engine):
    call("start")
    dongle.emit_ble(1000, 37, -58, 1, 0, ADV_IND_TEST)
    assert wait_until(lambda: engine.last_seq() == 1)
    payload, err = call("get_frames")
    frame = payload["frames"][0]
    assert not err and payload["count"] == 1 and payload["next_seq"] == 1 and not payload["gap"]
    assert frame["k"] == "ble" and frame["pdu"] == "ADV_IND" and frame["adv"] == "11:22:33:44:55:66"
    assert frame["name"] == "Test" and frame["n"] == len(bytes.fromhex(ADV_IND_TEST)) and frame["crc"] == 1
    assert "ts_us" not in frame and "epoch" not in frame
    full = call("get_frames", detail="full", hex_bytes=4)[0]["frames"][0]
    assert full["ts_us"] and full["flags"] == 1 and full["tx"] == 1 and full["hex"] == "D6BE898E"
    hexonly = call("get_frames", detail="hex")[0]["frames"][0]
    assert set(hexonly) == {"seq", "t", "d", "hex"}


def test_get_frames_filter_paging_and_errors(call, dongle, engine):
    call("start")
    emit_adv(dongle, 6)
    assert wait_until(lambda: engine.last_seq() == 6)
    page = call("get_frames", limit=4, filter={"channel": 37})[0]
    assert [f["seq"] for f in page["frames"]] == [1, 4] and page["next_seq"] == 6
    page = call("get_frames", limit=2)[0]
    assert page["next_seq"] == 2
    assert call("get_frames", since=2, limit=2)[0]["frames"][0]["seq"] == 3
    assert [f["seq"] for f in call("get_frames", limit=2, order="desc")[0]["frames"]] == [6, 5]
    assert call("get_frames", filter={"bogus": 1})[1]
    assert call("get_frames", limit=501)[1] and call("get_frames", detail="x")[1]


def test_get_frames_gap(make_engine, dongle):
    engine = make_engine(buffer_frames=100)
    srv = McpServer(ToolContext(engine), port=0)
    engine.start()
    for i in range(130):
        engine.mark(f"m{i}")
    reply = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "get_frames", "arguments": {"limit": 1}}})
    srv.httpd.server_close()
    payload = json.loads(reply["result"]["content"][0]["text"])
    assert payload["gap"] and payload["oldest_seq"] == 31 and payload["frames"][0]["seq"] == 31


def test_answer_is_truncated_to_the_size_cap(make_engine, dongle):
    engine = make_engine()
    srv = McpServer(ToolContext(engine, Limits(max_response_chars=3000)), port=0)
    engine.start()
    for i in range(60):
        engine.mark("x" * 100 + str(i))
    reply = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "get_frames", "arguments": {"limit": 100}}})
    srv.httpd.server_close()
    text = reply["result"]["content"][0]["text"]
    payload = json.loads(text)
    assert len(text) <= 3000 and payload["truncated"] and 0 < payload["count"] < 60
    assert payload["next_seq"] == payload["frames"][-1]["seq"]


def test_wait_for_tool(call, dongle, engine):
    call("start")
    since = call("status")[0]["buffer"]["last_seq"]
    dongle.emit_ble(5, 38, -50, 1, 0, ADV_IND_TEST)
    payload, err = call("wait_for", filter={"name": "Test"}, since=since, timeout_s=3)
    assert not err and payload["matched"] and payload["frames"][0]["name"] == "Test" and not payload["timed_out"]
    payload, err = call("wait_for", filter={"name": "never"}, since=0, timeout_s=0.2)
    assert not err and payload["matched"] is False and payload["timed_out"] and payload["frames"] == []
    assert call("wait_for")[1] and call("wait_for", filter={"hex": "ZZ"})[1]
    assert call("wait_for", filter={}, timeout_s=121)[1] and call("wait_for", filter={}, count=21)[1]


def test_mark_and_validation(call, engine):
    payload, err = call("mark", label="before-cmd")
    assert not err and payload["seq"] == 1 and payload["t_ms"] > 1_700_000_000_000
    assert call("mark", label="")[1] and call("mark", label="x" * 121)[1]
    frame = call("get_frames", filter={"kind": "mark"})[0]["frames"][0]
    assert frame == {"seq": 1, "k": "mark", "t": payload["t_ms"], "label": "before-cmd"}


def test_recording_tools(call, dongle, engine, tmp_path):
    call("start")
    payload, err = call("record_start", name="bench")
    assert not err and payload["recording"] and payload["file"].startswith("bench-")
    assert call("record_start", name="again")[1]
    dongle.emit_ble(1, 37, -50, 1, 0, ADV_IND_TEST)
    assert wait_until(lambda: engine.last_seq() == 1)
    stopped, err = call("record_stop")
    assert not err and stopped["frames"] == 1 and stopped["file"] in [r["file"] for r in
                                                                       call("list_recordings")[0]["recordings"]]
    assert call("record_stop")[1]
    assert call("record_start", name="../evil")[1]
    saved, err = call("save_pcap", name="retro", format="pcap")
    assert not err and saved["frames"] == 1 and saved["file"].endswith(".pcap")
    assert call("save_pcap", name="retro2", filter={"kind": "xn"})[1]


def test_list_devices_and_clear_buffer(call, dongle, engine):
    call("start")
    dongle.emit_ble(1, 37, -40, 1, 0, ADV_IND_TEST)
    dongle.emit_ble(2, 38, -70, 1, 0, adv_hex(0x00, bytes.fromhex("BBAA99887766") + bytes([2, 1, 6])))
    assert wait_until(lambda: engine.last_seq() == 2)
    payload = call("list_devices", sort="rssi")[0]
    assert payload["total"] == 2 and payload["devices"][0]["name"] == "Test"
    assert call("list_devices", kind="xn")[0]["total"] == 0 and call("list_devices", kind="gsm")[1]
    assert call("clear_buffer")[0] == {"cleared": 2, "last_seq": 2}
    assert call("list_devices")[0]["total"] == 0 and call("get_frames")[0]["frames"] == []
    assert ADV_IND_NONAME


def test_disconnect_connect(call):
    assert call("disconnect")[0] == {"link": "released"}
    assert call("connect")[0] == {"link": "connected"}


def test_dongle_errors_become_tool_errors(call, dongle):
    dongle.version = "2.0.0"
    payload, err = call("configure", start=True)
    assert err and "2.1.0" in payload["error"]


def test_list_devices_truncation(make_engine):
    engine = make_engine()
    srv = McpServer(ToolContext(engine, Limits(max_response_chars=1500)), port=0)
    for i in range(40):
        engine.decoder.set_context(engine.decoder.ctx)
        engine._on_line(f"B {i} 37 -50 1 01 0 " + adv_hex(0x40, bytes([i, 1, 2, 3, 4, 5]) + bytes([2, 1, 6])), 10**15)
    reply = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "list_devices", "arguments": {"limit": 200}}})
    srv.httpd.server_close()
    text = reply["result"]["content"][0]["text"]
    assert len(text) <= 1500 and json.loads(text)["truncated"]
