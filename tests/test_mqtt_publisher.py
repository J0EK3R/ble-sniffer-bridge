"""Tests of the MQTT publisher with a fake paho client: LWT, retained status, limits, filter, overflow."""

import json
import threading
import time

import pytest
from conftest import wait_until
from fakes.fake_mqtt import FakeMqttClient
from helpers import ADV_IND_TEST, b_line, data_hex, decode_one

from ble_sniffer_bridge.config import MqttSettings
from ble_sniffer_bridge.decoder import Decoder
from ble_sniffer_bridge.mqtt_publisher import MqttPublisher

RX = 1_800_000_000_000_000
STATUS = {"fw": "2.1.0", "link": "connected", "mode": "ble", "running": True, "port": "COM7",
          "follow": {"addr": None, "connected": False}, "buffer": {"last_seq": 1}, "counters": {"frames": 1}}


def settings(**kw) -> MqttSettings:
    base = dict(enabled=True, host="broker", port=1883, id="pc1", prefix="ble-sniffer", client_id="c1",
                status_interval_s=30, max_per_topic_per_s=1000, max_total_per_s=1000, adv_dedupe_ms=0)
    base.update(kw)
    return MqttSettings(**base)


@pytest.fixture
def make_publisher():
    created = []

    def factory(**kw):
        client = FakeMqttClient()
        state = dict(STATUS)
        pub = MqttPublisher(settings(**kw), lambda: state, client)
        pub.state = state
        created.append(pub)
        pub.start()
        return pub, client

    yield factory
    for pub in created:
        pub.stop()


def adv(dec, i, ch=37, payload=ADV_IND_TEST):
    return decode_one(dec, b_line(i, ch, -50, 1, payload), RX + i)


def test_client_setup_lwt_credentials_and_tls(make_publisher):
    pub, client = make_publisher(username="u", password="p", tls=True, cafile="ca.pem", insecure=True, port=8883)
    assert client.will == ("ble-sniffer/pc1/availability", "offline", 1, True)
    assert client.credentials == ("u", "p") and client.tls == {"ca_certs": "ca.pem", "insecure": True}
    assert client.connect_args == ("broker", 8883, 30) and client.loop_started and client.delays == (1, 30)


def test_connect_publishes_availability_and_retained_status(make_publisher):
    pub, client = make_publisher()
    client.broker_connected()
    assert ("ble-sniffer/pc1/availability", "online", 1, True) in client.messages
    topic, payload, qos, retain = client.on("/status")[0]
    body = json.loads(payload)
    assert (qos, retain) == (1, True) and body["online"] is True and body["link"] == "connected" and body["ts"] > 0
    assert pub.status()["connected"] is True


def test_frames_are_published_per_address_and_limited_to_qos0(make_publisher):
    pub, client = make_publisher()
    client.broker_connected()
    dec = Decoder()
    pub.offer(adv(dec, 1))
    pub.offer(decode_one(dec, b_line(2, 12, -50, 0x05, data_hex("50655A21", 0x01, b"")), RX))
    assert wait_until(lambda: len(client.on("112233445566")) == 1 and len(client.on("50655a21")) == 1)
    _, payload, qos, retain = client.on("112233445566")[0]
    assert (qos, retain) == (0, False) and json.loads(payload)["adv"] == "11:22:33:44:55:66"


def test_markers_and_events_use_qos1(make_publisher):
    pub, client = make_publisher()
    client.broker_connected()
    dec = Decoder()
    mark = dec.host_frame("mark", RX)
    mark.label, mark.seq = "go", 5
    pub.offer(mark)
    pub.offer(decode_one(dec, "I conn lost reason=timeout evt=3 t=5", RX))
    assert wait_until(lambda: client.on("/marker") and client.on("/event"))
    assert client.on("/marker")[0][2] == 1 and json.loads(client.on("/marker")[0][1])["label"] == "go"
    assert json.loads(client.on("/event")[0][1])["ev"] == "lost"


def test_filter_and_suppressed_counter(make_publisher):
    pub, client = make_publisher(filter={"crc_ok": True})
    client.broker_connected()
    dec = Decoder()
    pub.offer(decode_one(dec, b_line(1, 37, -50, 0, ADV_IND_TEST), RX))          # bad CRC
    pub.offer(adv(dec, 2))
    assert wait_until(lambda: client.on("112233445566"))
    assert len(client.on("112233445566")) == 1 and pub.status()["suppressed"] == 1


def test_rate_limit_per_topic_and_dedupe(make_publisher):
    pub, client = make_publisher(max_per_topic_per_s=2, max_total_per_s=1000)
    client.broker_connected()
    dec = Decoder()
    for i in range(10):
        pub.offer(adv(dec, i))
    assert wait_until(lambda: pub.published + pub.suppressed >= 10)
    assert len(client.on("112233445566")) <= 3 and pub.status()["suppressed"] >= 7
    pub2, client2 = make_publisher(adv_dedupe_ms=10000)
    client2.broker_connected()
    for i in range(5):
        pub2.offer(adv(dec, i))
    assert wait_until(lambda: pub2.suppressed == 4)
    assert len(client2.on("112233445566")) == 1


def test_global_rate_limit(make_publisher):
    pub, client = make_publisher(max_total_per_s=3)
    client.broker_connected()
    dec = Decoder()
    for i in range(6):
        pub.offer(decode_one(dec, b_line(i, 37, -50, 1, ADV_IND_TEST.replace("665544332211", f"66554433221{i}")), RX))
    assert wait_until(lambda: pub.suppressed >= 3)
    assert len([t for t in client.topics() if "/frames/" in t]) == 3


def test_frames_dropped_while_broker_is_down(make_publisher):
    pub, client = make_publisher()
    pub.offer(adv(Decoder(), 1))                       # never connected
    client.broker_connected()
    client.broker_lost()
    pub.offer(adv(Decoder(), 2))
    assert pub.status() == {"enabled": True, "connected": False, "published": 0, "suppressed": 0, "dropped": 2,
                            "connect_failures": 0, "last_error": "connection lost: lost"}


def test_queue_overflow_never_blocks_the_caller():
    client = FakeMqttClient()
    block = threading.Event()
    original = client.publish
    client.publish = lambda *a, **k: (block.wait(5), original(*a, **k))[1]        # a stuck broker
    pub = MqttPublisher(settings(queue_size=5), lambda: dict(STATUS), client)
    pub.start()
    pub._connected = True
    dec = Decoder()
    started = time.monotonic()
    for i in range(200):
        pub.offer(adv(dec, i))
    assert time.monotonic() - started < 1.0 and pub.dropped >= 190
    block.set()
    pub.stop()


def test_status_republished_on_change_and_reconnect(make_publisher):
    pub, client = make_publisher()
    client.broker_connected()
    assert len(client.on("/status")) == 1
    pub.state["running"] = False
    assert wait_until(lambda: len(client.on("/status")) == 2, timeout=4)
    assert json.loads(client.on("/status")[-1][1])["running"] is False
    client.broker_connected()                                       # reconnect: retained status again
    assert len(client.on("/status")) == 3


def test_stop_publishes_offline(make_publisher):
    pub, client = make_publisher()
    client.broker_connected()
    pub.stop()
    assert client.messages[-1] == ("ble-sniffer/pc1/availability", "offline", 1, True) and client.disconnected


# ------------------------------------------------- unreachable broker (0.1.1)

def test_unreachable_broker_is_logged_rate_limited_and_in_status(make_publisher, caplog):
    now = [1000.0]
    client = FakeMqttClient()
    pub = MqttPublisher(settings(), lambda: dict(STATUS), client, clock=lambda: now[0])
    pub.start()
    caplog.set_level("INFO", logger="ble_sniffer_bridge.mqtt_publisher")
    try:
        client.connect_failed()
        client.connect_failed()                         # retry 1 s later: must not log again
        now[0] += 5
        client.connect_failed()
        warnings = [r for r in caplog.records if "cannot connect" in r.getMessage()]
        assert len(warnings) == 1 and "broker:1883" in warnings[0].getMessage()
        status = pub.status()
        assert status["connected"] is False and status["connect_failures"] == 3
        assert status["last_error"] == "cannot connect to broker:1883"
        now[0] += 61                                    # outage continues: one more line after the interval
        client.connect_failed()
        assert len([r for r in caplog.records if "cannot connect" in r.getMessage()]) == 2
        client.broker_connected()                       # recovery is logged and the error cleared
        assert any("reachable again" in r.getMessage() for r in caplog.records)
        assert pub.status()["connect_failures"] == 0 and pub.status()["last_error"] is None
    finally:
        pub.stop()


def test_real_paho_reports_a_closed_port(caplog):
    """The real paho client really calls ``on_connect_fail`` (nothing listens on the port)."""
    import socket
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]                   # free port, closed again when ``probe`` goes away
    caplog.set_level("WARNING", logger="ble_sniffer_bridge.mqtt_publisher")
    pub = MqttPublisher(settings(host="127.0.0.1", port=port, client_id="closed"), lambda: dict(STATUS))
    pub.start()
    try:
        assert wait_until(lambda: pub.status()["connect_failures"] >= 1, timeout=5)
        assert pub.status()["connected"] is False
        assert any("cannot connect to 127.0.0.1" in r.getMessage() for r in caplog.records)
    finally:
        pub.stop()
