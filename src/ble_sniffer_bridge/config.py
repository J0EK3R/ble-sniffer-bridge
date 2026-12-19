"""
Configuration: TOML file + environment + command line, validated before anything starts.

Precedence (highest first): command line, environment, TOML file, defaults. Unknown keys are an
error (typo guard). Secrets never live in the file: the MCP token comes from the environment
(``BLE_SNIFFER_MCP_TOKEN``) or a ``token_file``, the MQTT password only from
``BLE_SNIFFER_MQTT_PASSWORD``; a ``token`` / ``password`` key in the TOML is rejected.

File lookup when ``--config`` is not given: ``$BLE_SNIFFER_CONFIG``, ``./ble-sniffer-bridge.toml``,
``%APPDATA%\\ble-sniffer-bridge\\config.toml`` (Linux/macOS: ``~/.config/ble-sniffer-bridge/config.toml``).
"""

import os
import re
import socket
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from . import sniffer_config
from .filters import FilterError, compile_filter
from .ports import DEFAULT_USB_IDS

ENV_CONFIG = "BLE_SNIFFER_CONFIG"
ENV_MCP_TOKEN = "BLE_SNIFFER_MCP_TOKEN"
ENV_MQTT_USER = "BLE_SNIFFER_MQTT_USER"
ENV_MQTT_PASSWORD = "BLE_SNIFFER_MQTT_PASSWORD"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class ConfigFileError(ValueError):
    """The configuration is invalid (exit code 2)."""


@dataclass
class SnifferSettings:
    """``[sniffer]``"""

    port: str | None = None             # omit = auto-detect
    usb_ids: list = field(default_factory=lambda: list(DEFAULT_USB_IDS))
    autostart: bool = True              # start capturing as soon as the dongle is connected
    buffer_frames: int = 20000
    record_dir: str = "recordings"
    initial: dict = field(default_factory=dict)    # ``[sniffer.initial]``: keys of the configure tool


@dataclass
class McpSettings:
    """``[mcp]``"""

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8765
    token_file: str | None = None
    max_wait_s: float = 120.0
    max_response_chars: int = 30000


@dataclass
class MqttSettings:
    """``[mqtt]`` (limits are flattened: ``[mqtt.limits]`` keys have no prefix here)."""

    enabled: bool = False
    host: str = "localhost"
    port: int = 0                       # 0 = 1883, or 8883 with tls
    username: str | None = None
    password: str | None = None         # environment only
    tls: bool = False
    cafile: str = ""
    insecure: bool = False
    client_id: str = ""
    id: str = ""                        # topic id, default: host name
    prefix: str = "ble-sniffer"
    keepalive: int = 30
    status_interval_s: int = 30
    filter: dict = field(default_factory=dict)
    max_per_topic_per_s: int = 10
    max_total_per_s: int = 100
    adv_dedupe_ms: int = 1000
    queue_size: int = 2000


@dataclass
class LogSettings:
    """``[log]``"""

    level: str = "INFO"
    file: str = ""


@dataclass
class Settings:
    """Everything the application needs."""

    sniffer: SnifferSettings = field(default_factory=SnifferSettings)
    mcp: McpSettings = field(default_factory=McpSettings)
    mqtt: MqttSettings = field(default_factory=MqttSettings)
    log: LogSettings = field(default_factory=LogSettings)
    mcp_token: str | None = None
    no_auth: bool = False
    config_dir: str = "."               # directory of the config file (base of relative paths)


_SECTIONS = {"sniffer": SnifferSettings, "mcp": McpSettings, "mqtt": MqttSettings, "log": LogSettings}
_SECRET_KEYS = {("mcp", "token"): ENV_MCP_TOKEN, ("mqtt", "password"): ENV_MQTT_PASSWORD}


def default_config_path(env) -> str | None:
    """First existing config file of the lookup chain, or ``None``."""
    candidates = [env.get(ENV_CONFIG), "ble-sniffer-bridge.toml"]
    appdata = env.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / ".config"
    candidates.append(str(base / "ble-sniffer-bridge" / "config.toml"))
    return next((c for c in candidates if c and os.path.isfile(c)), None)


def _check_type(section: str, key: str, value, default) -> None:
    """Reject values of the wrong TOML type (bool is not an int)."""
    expected = str if default is None else type(default)
    ok = isinstance(value, expected) and not (expected is int and isinstance(value, bool))
    if expected is float and isinstance(value, int) and not isinstance(value, bool):
        ok = True
    if not ok:
        raise ConfigFileError(f"[{section}] {key}: expected {expected.__name__}")


def _apply_section(name: str, cls, table: dict):
    """Build a section dataclass from a TOML table (unknown / secret keys are errors)."""
    obj = cls()
    known = {f.name for f in fields(cls)}
    for key, value in table.items():
        if (name, key) in _SECRET_KEYS:
            raise ConfigFileError(f"[{name}] {key}: secrets must not be stored in the config file; "
                                  f"use the environment variable {_SECRET_KEYS[(name, key)]}"
                                  + (" or token_file" if name == "mcp" else ""))
        if key not in known:
            raise ConfigFileError(f"[{name}] unknown key '{key}'; valid keys: {', '.join(sorted(known))}")
        _check_type(name, key, value, getattr(obj, key))
        setattr(obj, key, value)
    return obj


def _split_tables(data: dict) -> dict:
    """Move ``[sniffer.initial]`` and ``[mqtt.limits]`` into the flat section tables."""
    unknown = set(data) - set(_SECTIONS)
    if unknown:
        raise ConfigFileError(f"unknown section(s) {sorted(unknown)}; valid: {', '.join(_SECTIONS)}")
    tables = {name: dict(data.get(name, {})) for name in _SECTIONS}
    for section, sub in (("mqtt", "limits"),):
        nested = tables[section].pop(sub, {})
        if not isinstance(nested, dict):
            raise ConfigFileError(f"[{section}.{sub}] must be a table")
        tables[section].update(nested)
    return tables


def _apply_overrides(settings: Settings, overrides: dict) -> None:
    """Apply command line overrides given as ``{"mcp.port": 9000, ...}`` (``None`` values are skipped)."""
    for dotted, value in overrides.items():
        if value is None:
            continue
        section, key = dotted.split(".")
        setattr(getattr(settings, section), key, value)


def _sanitize_id(text: str) -> str:
    """Lower-case, only ``[a-z0-9_-]`` (valid inside MQTT topics and client ids)."""
    return re.sub(r"[^a-z0-9_-]", "-", text.lower()) or "sniffer"


def _validate(settings: Settings) -> None:
    """Range and consistency checks; raises :class:`ConfigFileError`."""
    sniffer, mcp, mqtt, log = settings.sniffer, settings.mcp, settings.mqtt, settings.log
    if not 100 <= sniffer.buffer_frames <= 1_000_000:
        raise ConfigFileError("[sniffer] buffer_frames must be 100..1000000")
    if not 1 <= mcp.port <= 65535 and mcp.port != 0:
        raise ConfigFileError("[mcp] port must be 1..65535")
    if not 0 <= mqtt.port <= 65535:
        raise ConfigFileError("[mqtt] port must be 0..65535")
    if log.level.upper() not in LOG_LEVELS:
        raise ConfigFileError(f"[log] level must be one of {', '.join(LOG_LEVELS)}")
    for key in ("max_per_topic_per_s", "max_total_per_s", "queue_size", "keepalive"):
        if getattr(mqtt, key) < 1:
            raise ConfigFileError(f"[mqtt] {key} must be >= 1")
    try:
        sniffer_config.merge(sniffer_config.SnifferConfig(), sniffer.initial)
        compile_filter(mqtt.filter)
    except (sniffer_config.ConfigError, FilterError) as exc:
        raise ConfigFileError(str(exc)) from exc
    mqtt.port = mqtt.port or (8883 if mqtt.tls else 1883)
    mqtt.id = _sanitize_id(mqtt.id or socket.gethostname())
    mqtt.client_id = mqtt.client_id or f"ble-sniffer-{mqtt.id}"
    mqtt.prefix = mqtt.prefix.strip("/")


def _resolve_token(settings: Settings, env) -> None:
    """Token from the environment, else from ``token_file``; enforce the "no token" rule."""
    token = env.get(ENV_MCP_TOKEN)
    if not token and settings.mcp.token_file:
        path = Path(settings.mcp.token_file)
        if not path.is_absolute():
            path = Path(settings.config_dir) / path
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ConfigFileError(f"[mcp] token_file {path}: {exc.strerror}") from exc
    settings.mcp_token = token or None
    if settings.mcp.enabled and not settings.mcp_token:
        if not (settings.no_auth and settings.mcp.host in LOOPBACK_HOSTS):
            raise ConfigFileError(
                "no MCP token: set the environment variable " + ENV_MCP_TOKEN + " or [mcp] token_file "
                "(--no-auth is only allowed together with a loopback host)")
    if settings.no_auth and settings.mcp.host not in LOOPBACK_HOSTS:
        raise ConfigFileError("--no-auth is only allowed with a loopback MCP host")


def load_settings(config_path: str | None, env, overrides: dict | None = None, no_auth: bool = False) -> Settings:
    """Load, merge and validate the configuration. ``config_path`` ``None`` = look it up (may find none)."""
    path = config_path or default_config_path(env)
    data = {}
    if path:
        try:
            with open(path, "rb") as handle:
                data = tomllib.load(handle)
        except OSError as exc:
            raise ConfigFileError(f"cannot read {path}: {exc.strerror}") from exc
        except tomllib.TOMLDecodeError as exc:
            raise ConfigFileError(f"{path}: {exc}") from exc
    tables = _split_tables(data)
    settings = Settings(**{name: _apply_section(name, cls, tables[name]) for name, cls in _SECTIONS.items()})
    settings.no_auth = no_auth
    settings.config_dir = str(Path(path).resolve().parent) if path else "."
    for owner, key in ((settings.sniffer, "record_dir"), (settings.log, "file")):
        value = getattr(owner, key)
        if path and value and not os.path.isabs(value):         # paths in the file are relative to the file
            setattr(owner, key, os.path.join(settings.config_dir, value))
    if env.get(ENV_MQTT_USER):
        settings.mqtt.username = env[ENV_MQTT_USER]
    settings.mqtt.password = env.get(ENV_MQTT_PASSWORD) or None
    _apply_overrides(settings, overrides or {})
    _validate(settings)
    _resolve_token(settings, env)
    return settings
