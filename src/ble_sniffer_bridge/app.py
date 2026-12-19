"""
Application object: wires engine, MCP server and MQTT publisher together and owns their lifecycle.

Kept separate from the command line (``cli.py``) so tests can build the whole application with a
fake dongle (``opener``) and a fake MQTT client.
"""

import logging

from . import __version__
from .config import Settings
from .engine import Engine
from .mcp_server import McpServer
from .mqtt_publisher import MqttPublisher
from .ports import list_ports, select_port
from .serial_link import open_serial
from .tools import Limits, ToolContext

log = logging.getLogger(__name__)


class App:
    """The running bridge."""

    def __init__(self, settings: Settings, opener=None, port_selector=None, mqtt_client=None):
        s = settings
        self.settings = settings
        self.engine = Engine(
            opener or open_serial,
            port_selector or (lambda: select_port(list_ports(), s.sniffer.port, s.sniffer.usb_ids)),
            buffer_frames=s.sniffer.buffer_frames, record_dir=s.sniffer.record_dir)
        self.mqtt = None
        if s.mqtt.enabled:
            self.mqtt = MqttPublisher(s.mqtt, self.engine.status, mqtt_client)
            self.engine.subscribers.append(self.mqtt)
        self.mcp = None
        if s.mcp.enabled:
            ctx = ToolContext(self.engine, Limits(s.mcp.max_response_chars, s.mcp.max_wait_s),
                              self.mqtt.status if self.mqtt else None)
            self.mcp = McpServer(ctx, s.mcp.host, s.mcp.port, None if s.no_auth else s.mcp_token)   # binds the port

    def start(self) -> None:
        """Start all components; the dongle may be absent (it is connected as soon as it shows up)."""
        log.info("ble-sniffer-bridge %s starting", __version__)
        self.engine.open()
        # desired state: applied when the dongle is (or becomes) available
        self.engine.configure(self.settings.sniffer.initial, start=self.settings.sniffer.autostart)
        if self.mqtt:
            self.mqtt.start()
        if self.mcp:
            self.mcp.start()
            log.info("MCP endpoint: http://%s:%d/mcp", self.settings.mcp.host, self.mcp.port)

    def stop(self) -> None:
        """Orderly shutdown: MCP, MQTT (publishes offline), then the dongle (stops capture)."""
        if self.mcp:
            self.mcp.stop()
        if self.mqtt:
            self.mqtt.stop()
        self.engine.close()
        log.info("stopped")
