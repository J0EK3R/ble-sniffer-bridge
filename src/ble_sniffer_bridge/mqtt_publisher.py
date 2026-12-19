"""
MQTT publisher: frames per address, retained status with last-will, markers and events.

Topics (``base = <prefix>/<id>``, UTF-8 compact JSON)::

    <base>/availability                  online | offline (LWT)            QoS 1, retained
    <base>/status                        engine summary, on change + every N s   QoS 1, retained
    <base>/frames/ble/<mac>              advertising frames of one advertiser    QoS 0
    <base>/frames/ble/conn/<aa>          data channel frames of a followed connection
    <base>/frames/xn297l/<address>       XN297L frames (``_raw`` for raw / undecodable)
    <base>/marker                        {"seq","t","label"}                      QoS 1
    <base>/event                         connection events and dongle drops       QoS 1

Threading: the engine's reader thread only calls :meth:`MqttPublisher.offer`, which does a
non-blocking ``put_nowait`` into a bounded queue (overflow = counted drop). A publisher thread
drains it, applies the filter, per-topic / global token buckets and the advertising de-duplication,
and talks to paho. A dead broker therefore never slows the capture down; frames offered while the
broker is disconnected are dropped, not buffered. Markers, events and status are never rate limited.
"""

import json
import logging
import queue
import threading
import time
from collections import OrderedDict

from . import __version__
from .filters import compile_filter
from .model import KIND_BLE, KIND_CONN, KIND_MARK

log = logging.getLogger(__name__)

QOS_FRAMES, QOS_EVENTS = 0, 1
BUCKET_TABLE_MAX = 2000             # per-topic buckets / dedupe keys kept (LRU)
FRAME_HEX_BYTES = 64
FAIL_LOG_INTERVAL_S = 60.0          # a broker that stays unreachable is logged at most this often
STATUS_CHECK_S = 1.0                # how often the status is compared with the last published one


def _dumps(obj) -> str:
    """Compact JSON."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def build_frame_topic(base: str, frame) -> str:
    """Topic a frame is published under (see the module docstring)."""
    if frame.kind == KIND_MARK:
        return f"{base}/marker"
    if frame.kind == KIND_CONN:
        return f"{base}/event"
    decoded = frame.decoded
    if frame.kind == KIND_BLE:
        if decoded.get("pdu") == "DATA":
            return f"{base}/frames/ble/conn/{decoded['aa'].lower()}"
        if "adv" in decoded:
            return f"{base}/frames/ble/{decoded['adv'].replace(':', '').lower()}"
        return f"{base}/frames/ble/_other"
    return f"{base}/frames/xn297l/{decoded['addr'].lower() if 'addr' in decoded else '_raw'}"


def build_payload(frame) -> str:
    """JSON payload of a frame: the ``get_frames`` ``full`` shape (hex limited to 64 bytes)."""
    return _dumps(frame.to_json("full", FRAME_HEX_BYTES))


def build_status(status: dict) -> dict:
    """Retained status payload (a subset of the ``status`` tool answer)."""
    return {"online": True, "version": __version__, "fw": status["fw"], "link": status["link"],
            "mode": status["mode"], "running": status["running"], "port": status["port"],
            "follow": status["follow"], "buffer": {"last_seq": status["buffer"]["last_seq"]},
            "counters": status["counters"]}


class TokenBucket:
    """Classic token bucket: ``rate`` tokens per second, at most ``burst`` stored."""

    def __init__(self, rate: float, burst: float | None = None, clock=time.monotonic):
        self.rate, self.burst, self._clock = rate, burst if burst is not None else rate, clock
        self._tokens, self._last = self.burst, clock()

    def allow(self) -> bool:
        """Take one token if available."""
        now = self._clock()
        self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate)
        self._last = now
        if self._tokens >= 1:
            self._tokens -= 1
            return True
        return False


class Dedupe:
    """Suppress repeated identical advertising frames of one advertiser within a time window."""

    def __init__(self, window_ms: int, clock=time.monotonic):
        self.window_s, self._clock = window_ms / 1000, clock
        self._seen = OrderedDict()      # (adv, tx, pdu bytes) -> last time published

    def is_duplicate(self, frame) -> bool:
        """True if the same advertiser sent identical bytes less than the window ago (records this frame)."""
        if frame.kind != KIND_BLE or "adv" not in frame.decoded or frame.decoded.get("pdu") == "DATA":
            return False                # data channel and XN297L frames are never de-duplicated
        key = (frame.decoded["adv"], frame.decoded.get("tx"), frame.pdu)
        now = self._clock()
        last = self._seen.get(key)
        duplicate = last is not None and now - last < self.window_s
        if not duplicate:
            self._seen[key] = now
        self._seen.move_to_end(key)
        while len(self._seen) > BUCKET_TABLE_MAX:
            self._seen.popitem(last=False)
        return duplicate


class MqttPublisher:
    """Publishes engine frames to an MQTT broker; ``client`` is a paho client (or a test fake)."""

    def __init__(self, settings, status_provider, client=None, clock=time.monotonic):
        self.settings = settings
        self._status_provider = status_provider
        self._clock = clock
        self.base = f"{settings.prefix}/{settings.id}"
        self.client = client if client is not None else self._create_client()
        self._queue = queue.Queue(maxsize=settings.queue_size)
        self._filter = compile_filter(settings.filter)
        self._global = TokenBucket(settings.max_total_per_s, clock=clock)
        self._buckets = OrderedDict()
        self._dedupe = Dedupe(settings.adv_dedupe_ms, clock)
        self._connected = False
        self.connect_failures = 0               # failed connection attempts since the last success
        self.last_error = None                  # last connection problem, cleared on connect
        self._last_fail_log = None              # clock time of the last logged failure
        self._stop = threading.Event()
        self._thread = None
        self._last_status = None
        self._last_status_time = 0.0
        self._last_check = 0.0
        self.published = self.suppressed = self.dropped = 0

    # ----------------------------------------------------------------- setup

    def _create_client(self):
        """Real paho client (callback API version 2)."""
        import paho.mqtt.client as mqtt
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.settings.client_id)

    def start(self) -> None:
        """Configure the client, connect asynchronously and start the publisher thread."""
        s, client = self.settings, self.client
        client.will_set(f"{self.base}/availability", "offline", qos=1, retain=True)
        if s.username:
            client.username_pw_set(s.username, s.password)
        if s.tls:
            client.tls_set(ca_certs=s.cafile or None)
            client.tls_insecure_set(s.insecure)
        client.reconnect_delay_set(1, 30)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_connect_fail = self._on_connect_fail
        client.connect_async(s.host, s.port, s.keepalive)
        client.loop_start()
        self._thread = threading.Thread(target=self._run, name="mqtt-publisher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Publish ``offline`` explicitly, then disconnect and join the threads."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._connected:
            info = self.client.publish(f"{self.base}/availability", "offline", qos=1, retain=True)
            try:
                info.wait_for_publish(2)
            except (AttributeError, RuntimeError, ValueError):
                pass
        self.client.disconnect()
        self.client.loop_stop()

    # ------------------------------------------------------------- callbacks

    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        """Broker connected: announce availability and (re-)publish the retained status."""
        if getattr(reason_code, "is_failure", False):
            log.warning("MQTT connect refused: %s", reason_code)
            self.last_error = f"connection refused: {reason_code}"
            return
        if self.connect_failures:
            log.info("MQTT broker reachable again after %d failed attempt(s)", self.connect_failures)
        self.connect_failures, self.last_error, self._last_fail_log = 0, None, None
        self._connected = True
        log.info("MQTT connected to %s:%s", self.settings.host, self.settings.port)
        client.publish(f"{self.base}/availability", "online", qos=1, retain=True)
        self._last_status = None                        # force a status publish
        self._publish_status()

    def _on_connect_fail(self, client, userdata) -> None:
        """A connection attempt did not even reach the broker (paho retries by itself).

        paho does not say why (unreachable host, wrong port, DNS, TLS), so the message names the
        target. The first failure is logged at once, further ones at most every
        ``FAIL_LOG_INTERVAL_S`` seconds so that a long outage does not flood the log.
        """
        self.connect_failures += 1
        s = self.settings
        self.last_error = f"cannot connect to {s.host}:{s.port}"
        now = self._clock()
        if self._last_fail_log is None or now - self._last_fail_log >= FAIL_LOG_INTERVAL_S:
            self._last_fail_log = now
            log.warning("MQTT cannot connect to %s:%s (broker down, wrong host/port or TLS problem?); "
                        "retrying, %d failed attempt(s) so far", s.host, s.port, self.connect_failures)

    def _on_disconnect(self, client, userdata, flags=None, reason_code=None, properties=None) -> None:
        """Broker connection lost (paho reconnects by itself)."""
        self._connected = False
        self.last_error = f"connection lost: {reason_code}"
        log.warning("MQTT disconnected: %s", reason_code)

    # ----------------------------------------------------------------- input

    def offer(self, frame) -> None:
        """Called by the engine for every frame; never blocks."""
        if not self._connected:
            self.dropped += 1
            return
        try:
            self._queue.put_nowait(frame)
        except queue.Full:
            self.dropped += 1

    def status(self) -> dict:
        """State for the MCP ``status`` tool."""
        return {"enabled": True, "connected": self._connected, "published": self.published,
                "suppressed": self.suppressed, "dropped": self.dropped,
                "connect_failures": self.connect_failures, "last_error": self.last_error}

    # ---------------------------------------------------------------- output

    def _run(self) -> None:
        """Publisher thread: drain the queue, publish the status periodically."""
        while not self._stop.is_set():
            try:
                frame = self._queue.get(timeout=0.2)
            except queue.Empty:
                frame = None
            if frame is not None:
                self._handle(frame)
            now = self._clock()
            if self._connected and now - self._last_check >= STATUS_CHECK_S:
                self._last_check = now
                self._publish_status(only_if_changed=now - self._last_status_time < self.settings.status_interval_s)

    def _allowed(self, topic: str) -> bool:
        """Per-topic and global rate limit."""
        bucket = self._buckets.get(topic)
        if bucket is None:
            bucket = self._buckets[topic] = TokenBucket(self.settings.max_per_topic_per_s, clock=self._clock)
            while len(self._buckets) > BUCKET_TABLE_MAX:
                self._buckets.popitem(last=False)
        self._buckets.move_to_end(topic)
        return bucket.allow() and self._global.allow()

    def _handle(self, frame) -> None:
        """Filter, limit and publish one frame."""
        topic = build_frame_topic(self.base, frame)
        if frame.kind in (KIND_MARK, KIND_CONN):
            payload = _dumps(frame.to_json())
            self._publish(topic, payload, QOS_EVENTS, False)
            return
        if not self._filter.match(frame):
            self.suppressed += 1
            return
        if self._dedupe.is_duplicate(frame) or not self._allowed(topic):
            self.suppressed += 1
            return
        self._publish(topic, build_payload(frame), QOS_FRAMES, False)

    def _publish(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        """Hand one message to paho and count it."""
        self.client.publish(topic, payload, qos=qos, retain=retain)
        self.published += 1

    def _publish_status(self, only_if_changed: bool = False) -> None:
        """Retained status; with ``only_if_changed`` only when the interesting fields differ."""
        status = build_status(self._status_provider())
        comparable = {k: v for k, v in status.items() if k not in ("counters", "buffer")}
        if only_if_changed and comparable == self._last_status:
            return
        self._last_status = comparable
        self._last_status_time = self._clock()
        payload = dict(status, ts=int(time.time() * 1000))
        self.client.publish(f"{self.base}/status", _dumps(payload), qos=1, retain=True)
