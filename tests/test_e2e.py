"""
End-to-end test: the whole application with a fake dongle, a fake MQTT client and MCP over HTTP.

configure -> frames -> MCP tools -> MQTT -> pcapng -> unplug / replug (configuration re-applied).
"""

import http.client
import json
import struct
import threading

import pytest
from conftest import wait_until
from fakes.fake_dongle import FakeDongle
from fakes.fake_mqtt import FakeMqttClient
from helpers import ADV_IND_TEST, data_hex

from ble_sniffer_bridge.app import App
from ble_sniffer_bridge.config import load_settings

TOKEN = "e2e-token"


class McpClient:
    """Tiny MCP HTTP client for the tests."""

    def __init__(self, port):
        self.port, self.next_id = port, 0

    def rpc(self, method, params=None):
        self.next_id += 1
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.request("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": self.next_id, "method": method,
                                                 "params": params or {}}),
                     {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
        body = json.loads(conn.getresponse().read())
        conn.close()
        return body

    def tool(self, tool_name, **args):
        result = self.rpc("tools/call", {"name": tool_name, "arguments": args})["result"]
        payload = json.loads(result["content"][0]["text"])
        assert not result["isError"], payload
        return payload


@pytest.fixture
def stack(tmp_path):
    cfg = tmp_path / "cfg.toml"
    cfg.write_text("""
[sniffer]
autostart = false
record_dir = "rec"
[mcp]
port = 0
[mqtt]
enabled = true
id = "bench"
[mqtt.limits]
adv_dedupe_ms = 0
""", encoding="utf-8")
    settings = load_settings(str(cfg), {"BLE_SNIFFER_MCP_TOKEN": TOKEN})
    dongle, client = FakeDongle(), FakeMqttClient()
    app = App(settings, opener=dongle.open, port_selector=lambda: "FAKE0", mqtt_client=client)
    app.engine.link._retry_initial_s, app.engine.link._retry_max_s = 0.05, 0.1
    app.start()
    assert wait_until(lambda: app.engine.link.state == "connected")
    client.broker_connected()
    yield app, dongle, client, McpClient(app.mcp.port), tmp_path
    app.stop()


def test_end_to_end(stack):
    app, dongle, mqtt, mcp, tmp_path = stack
    # --- handshake and discovery
    init = mcp.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})["result"]
    assert init["serverInfo"]["name"] == "ble-sniffer-bridge"
    assert {t["name"] for t in mcp.rpc("tools/list")["result"]["tools"]} >= {"wait_for", "configure", "mark"}

    # --- configure and start
    result = mcp.tool("configure", mode="ble", dwell_ms=120, start=True)
    assert result["applied"] and result["running"] and dongle.running and "bdwell 120" in dongle.sent
    mcp.tool("record_start", name="e2e")
    seq0 = mcp.tool("status")["buffer"]["last_seq"]
    mark = mcp.tool("mark", label="before-cmd")
    assert mark["seq"] == seq0 + 1

    # --- traffic: advertising, a connection with data frames, a delayed frame from another thread
    dongle.emit_ble(1_000_000, 37, -58, 1, 0, ADV_IND_TEST)
    dongle.emit("I conn new aa=50655A21 int=24 lat=0 to=200 map=FFFFFFFF1F hop=7 chsel=2 sca=5 t=1000100")
    dongle.emit_ble(1_000_200, 12, -61, 0x05 | 0x20, 1, data_hex("50655A21", 0x03, bytes([0x0C, 9, 1, 2, 3, 4])))
    threading.Timer(0.3, lambda: dongle.emit_ble(1_500_000, 38, -50, 1, 0, ADV_IND_TEST)).start()
    waited = mcp.tool("wait_for", filter={"name": "Test", "channel": 38}, since=mark["seq"], timeout_s=5)
    assert waited["matched"] and waited["frames"][0]["adv"] == "11:22:33:44:55:66"

    frames = mcp.tool("get_frames", since=seq0)["frames"]
    assert [f["k"] for f in frames] == ["mark", "ble", "conn", "ble", "ble"]
    assert frames[3]["ll"] == "LL control LL_VERSION_IND" and frames[3]["dir"] == "M->S"
    devices = mcp.tool("list_devices")
    assert devices["total"] == 1 and devices["devices"][0]["count"] == 2
    assert mcp.tool("follow_device", address="11:22:33:44:55:66")["follow"] == "112233445566"
    assert mcp.tool("status")["follow"]["connected"] is True

    # --- recording: pcapng with the marker as comment
    stopped = mcp.tool("record_stop")
    assert stopped["frames"] == 3 and stopped["marks"][0]["label"] == "before-cmd"
    data = open(stopped["path"], "rb").read()
    assert struct.unpack_from("<I", data)[0] == 0x0A0D0D0A and b"before-cmd" in data
    assert (tmp_path / "rec" / stopped["file"]).exists()
    assert mcp.tool("save_pcap", name="retro", filter={"kind": "ble"})["frames"] == 3

    # --- MQTT side
    assert wait_until(lambda: mqtt.on("/frames/ble/112233445566") and mqtt.on("/frames/ble/conn/50655a21"))
    assert wait_until(lambda: mqtt.on("/marker") and mqtt.on("/event"))
    assert mqtt.will[:1] == ("ble-sniffer/bench/availability",) and mqtt.on("/status")[0][3] is True
    assert json.loads(mqtt.on("/marker")[0][1])["label"] == "before-cmd"
    assert mcp.tool("status")["mqtt"]["published"] >= 4

    # --- unplug / replug: reconnect, configuration re-applied, frames flow again
    last = mcp.tool("status")["buffer"]["last_seq"]
    dongle.unplug()
    assert wait_until(lambda: mcp.tool("status")["link"] == "disconnected")
    dongle.replug()
    assert wait_until(lambda: mcp.tool("status")["running"])
    status = mcp.tool("status")
    assert status["counters"]["reconnects"] == 1 and "bdwell 120" in dongle.sent[-9:]
    dongle.emit_ble(9_000_000, 39, -40, 1, 0, ADV_IND_TEST)
    again = mcp.tool("wait_for", filter={"channel": 39}, since=last, timeout_s=5)
    assert again["matched"]
