"""
Command line entry point: ``ble-sniffer-bridge`` / ``python -m ble_sniffer_bridge``.

Exit codes: 0 normal end, 2 configuration error, 3 the MCP port cannot be bound.
The process runs until Ctrl+C, SIGTERM or (Windows) Ctrl+Break.
"""

import argparse
import logging
import logging.handlers
import os
import signal
import sys
import threading

from . import __version__
from .app import App
from .config import ConfigFileError, load_settings
from .ports import describe, list_ports

EXIT_CONFIG, EXIT_BIND = 2, 3


def build_parser() -> argparse.ArgumentParser:
    """Command line options (they override environment and config file)."""
    p = argparse.ArgumentParser(prog="ble-sniffer-bridge",
                                description="Bridge between a BLE / XN297L sniffer dongle, Claude (MCP) and MQTT.")
    p.add_argument("--config", help="path of the TOML config file")
    p.add_argument("--port", help="serial port of the dongle (default: auto-detect)")
    p.add_argument("--list-ports", action="store_true", help="list serial ports (device, VID:PID, product) and exit")
    p.add_argument("--record-dir", help="directory for recordings")
    p.add_argument("--mcp-host", help="MCP bind address (default 127.0.0.1)")
    p.add_argument("--mcp-port", type=int, help="MCP port (default 8765)")
    p.add_argument("--no-mcp", action="store_true", help="do not start the MCP server")
    p.add_argument("--no-auth", action="store_true", help="MCP without token (loopback only)")
    p.add_argument("--mqtt-host", help="MQTT broker host (enables MQTT)")
    p.add_argument("--mqtt-port", type=int, help="MQTT broker port")
    p.add_argument("--no-mqtt", action="store_true", help="disable MQTT")
    p.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), help="log level")
    p.add_argument("--version", action="version", version=f"ble-sniffer-bridge {__version__}")
    return p


def overrides_from(args) -> dict:
    """Map parsed command line options to ``{"section.key": value}`` overrides."""
    out = {"sniffer.port": args.port, "sniffer.record_dir": args.record_dir, "mcp.host": args.mcp_host,
           "mcp.port": args.mcp_port, "mqtt.host": args.mqtt_host, "mqtt.port": args.mqtt_port,
           "log.level": args.log_level}
    if args.no_mcp:
        out["mcp.enabled"] = False
    if args.mqtt_host:
        out["mqtt.enabled"] = True
    if args.no_mqtt:
        out["mqtt.enabled"] = False
    return out


def setup_logging(level: str, log_file: str) -> None:
    """Log to stderr and optionally to a rotating file (5 x 1 MB)."""
    handlers = [logging.StreamHandler(sys.stderr)]
    if log_file:
        handlers.append(logging.handlers.RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=5,
                                                             encoding="utf-8"))
    logging.basicConfig(level=level.upper(), handlers=handlers, force=True,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def install_signal_handlers(stop: threading.Event) -> None:
    """Ctrl+C, SIGTERM and Windows Ctrl+Break set ``stop``."""
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            signal.signal(sig, lambda *_: stop.set())


def main(argv=None, env=None, stop: threading.Event | None = None) -> int:
    """Run the bridge; returns the process exit code."""
    args = build_parser().parse_args(argv)
    env = os.environ if env is None else env
    if args.list_ports:
        print(describe(list_ports()))
        return 0
    try:
        settings = load_settings(args.config, env, overrides_from(args), args.no_auth)
    except ConfigFileError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    setup_logging(settings.log.level, settings.log.file)
    try:
        app = App(settings)
    except OSError as exc:
        logging.getLogger(__name__).error("cannot bind MCP port %s:%s: %s", settings.mcp.host, settings.mcp.port, exc)
        return EXIT_BIND
    stop = stop or threading.Event()
    if threading.current_thread() is threading.main_thread():
        install_signal_handlers(stop)
    app.start()
    try:
        while not stop.wait(0.5):
            pass
    finally:
        app.stop()
    return 0
