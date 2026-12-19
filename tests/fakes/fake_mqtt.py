"""Fake paho client: records what the publisher does and lets tests simulate broker events."""


class _Info:
    """What ``publish`` returns."""

    def wait_for_publish(self, timeout=None):
        return True


class FakeMqttClient:
    """Implements the subset of the paho client API used by ``MqttPublisher``."""

    def __init__(self):
        self.messages = []              # (topic, payload, qos, retain)
        self.will = None
        self.credentials = None
        self.tls = None
        self.connect_args = None
        self.loop_started = False
        self.disconnected = False
        self.on_connect = None
        self.on_disconnect = None
        self.on_connect_fail = None

    def will_set(self, topic, payload=None, qos=0, retain=False):
        self.will = (topic, payload, qos, retain)

    def username_pw_set(self, username, password=None):
        self.credentials = (username, password)

    def tls_set(self, ca_certs=None, **kwargs):
        self.tls = {"ca_certs": ca_certs}

    def tls_insecure_set(self, value):
        self.tls["insecure"] = value

    def reconnect_delay_set(self, min_delay, max_delay):
        self.delays = (min_delay, max_delay)

    def connect_async(self, host, port, keepalive):
        self.connect_args = (host, port, keepalive)

    def loop_start(self):
        self.loop_started = True

    def loop_stop(self):
        self.loop_started = False

    def disconnect(self):
        self.disconnected = True

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.messages.append((topic, payload, qos, retain))
        return _Info()

    # --- test helpers
    def broker_connected(self):
        """Simulate the CONNACK."""
        self.on_connect(self, None, {}, _Ok(), None)

    def connect_failed(self):
        """Simulate a connection attempt that never reached the broker."""
        self.on_connect_fail(self, None)

    def broker_lost(self):
        """Simulate a lost connection."""
        self.on_disconnect(self, None, {}, "lost", None)

    def topics(self):
        return [m[0] for m in self.messages]

    def on(self, suffix):
        """All messages of topics ending with ``suffix``."""
        return [m for m in self.messages if m[0].endswith(suffix)]


class _Ok:
    is_failure = False
