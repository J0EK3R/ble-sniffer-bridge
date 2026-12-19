"""
Dongle configuration: validation, partial updates and the firmware command sequences.

:class:`SnifferConfig` holds the settings of BOTH modes (switching the mode keeps the other
mode's values). :func:`merge` applies a partial update (the keys of the ``configure`` tool) and
validates it with the same parsers the Wireshark extcap uses, *before* anything is sent to the
dongle. :func:`build_commands` mirrors ``configure()`` / ``configure_ble()`` of the extcap and
:func:`decode_context` tells the decoder how to interpret the frames of that configuration.
"""

from dataclasses import asdict, dataclass, replace

from . import xn297l
from .decoder import DecodeContext

MODE_BLE = "ble"
MODE_XN = "xn297l"
MODES = (MODE_BLE, MODE_XN)

FIRMWARE_TOO_OLD = ("The dongle firmware does not support the BLE sniffer (command 'mode ble' "
                    "rejected). Flash firmware 2.1.0 or newer (firmware/prebuilt/).")
FIRMWARE_NO_FOLLOW = ("The dongle firmware cannot follow a device (command 'bfollow' rejected). "
                      "Flash firmware 2.1.0 or newer (firmware/prebuilt/).")

BLE_KEYS = ("adv_channels", "dwell_ms", "rssi_min", "only_advertising", "follow_scan_rsp", "follow")
XN_KEYS = ("sync_mode", "address", "address_length", "payload_length", "channels", "xn_dwell_ms", "rate",
           "scrambled", "extra_bytes", "sync", "raw_length")
SYNC_MODES = ("address", "promiscuous", "raw")


class ConfigError(ValueError):
    """An invalid configuration value or key."""


@dataclass(frozen=True)
class SnifferConfig:
    """All settings of the dongle (both modes)."""

    mode: str = MODE_BLE
    # --- BLE
    adv_channels: str = "37,38,39"      # hop order of the advertising channels
    dwell_ms: int = 300                 # per advertising channel, 0 = stay on the first
    rssi_min: int = xn297l.RSSI_OFF     # hide weaker advertising packets
    only_advertising: bool = False      # never follow connections
    follow_scan_rsp: bool = True        # report SCAN_REQ / SCAN_RSP of the followed device
    follow: str = "off"                 # 'off' or 'AABBCCDDEEFF[,type]'
    # --- XN297L
    sync_mode: str = "promiscuous"
    address: str | None = None          # TX_ADDR order hex (address mode)
    address_length: int = 5             # promiscuous mode
    payload_length: int = 0             # 0 = find the length via CRC
    channels: str = "2,26,80"           # RF channels = MHz - 2400
    xn_dwell_ms: int = 300
    rate: str = "nrf1m"
    scrambled: bool = True
    extra_bytes: int = 0
    sync: str = "AAAAAA"                # raw mode sync word
    raw_length: int = 64                # raw mode capture length


def _int(value, key: str, low: int, high: int) -> int:
    """Integer within [low, high] (bool and float are rejected)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"'{key}' must be an integer")
    if not low <= value <= high:
        raise ConfigError(f"'{key}' must be {low}..{high}")
    return value


def _bool(value, key: str) -> bool:
    """Strict boolean."""
    if not isinstance(value, bool):
        raise ConfigError(f"'{key}' must be true or false")
    return value


def _hex_bytes(value, key: str, allowed: tuple) -> str:
    """Upper-case hex string of 3..5 bytes."""
    try:
        data = bytes.fromhex(str(value).replace(":", "").replace(" ", ""))
    except ValueError:
        raise ConfigError(f"'{key}' must be hex bytes, e.g. C1C2C3C4C5") from None
    if len(data) not in allowed:
        raise ConfigError(f"'{key}' must be {allowed[0]} to {allowed[-1]} bytes")
    return data.hex().upper()


def _normalise(key: str, value):
    """Validate one value and return it in canonical form (``ConfigError`` otherwise)."""
    try:
        return _normalise_checked(key, value)
    except ValueError as exc:
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError(str(exc)) from None


def _normalise_checked(key: str, value):
    """The per-key validation behind :func:`_normalise` (may raise plain ValueError)."""
    if key == "mode":
        if value not in MODES:
            raise ConfigError("'mode' must be 'ble' or 'xn297l'")
        return value
    if key == "adv_channels":
        return ",".join(str(c) for c in xn297l.parse_adv_hop(str(value)))
    if key == "dwell_ms" or key == "xn_dwell_ms":
        return _int(value, key, 0, 60000)
    if key == "rssi_min":
        return _int(value, key, xn297l.RSSI_OFF, 0)
    if key in ("only_advertising", "follow_scan_rsp", "scrambled"):
        return _bool(value, key)
    if key == "follow":
        return xn297l.parse_follow(value)
    if key == "sync_mode":
        if value not in SYNC_MODES:
            raise ConfigError("'sync_mode' must be 'address', 'promiscuous' or 'raw'")
        return value
    if key == "address":
        return _hex_bytes(value, key, (3, 4, 5))
    if key == "sync":
        return _hex_bytes(value, key, (3, 4, 5))
    if key == "address_length":
        return _int(value, key, 3, 5)
    if key == "payload_length":
        return _int(value, key, 0, 64)
    if key == "channels":
        xn297l.parse_channels(str(value))
        return str(value).replace(" ", "")
    if key == "rate":
        if value not in xn297l.RATES:
            raise ConfigError("'rate' must be one of " + ", ".join(xn297l.RATES))
        return value
    if key == "extra_bytes":
        return _int(value, key, 0, 200)
    if key == "raw_length":
        return _int(value, key, 1, xn297l.RAW_LEN_MAX)
    raise ConfigError(f"unknown key '{key}'")


def merge(config: SnifferConfig, updates: dict) -> SnifferConfig:
    """Apply a partial update; raises :class:`ConfigError` and leaves ``config`` untouched."""
    valid = ("mode",) + BLE_KEYS + XN_KEYS
    unknown = sorted(set(updates) - set(valid))
    if unknown:
        raise ConfigError(f"unknown configuration key(s) {unknown}; valid keys: {', '.join(valid)}")
    mode = _normalise("mode", updates["mode"]) if "mode" in updates else config.mode
    foreign = BLE_KEYS if mode == MODE_XN else XN_KEYS
    for key in updates:
        if key in foreign:
            raise ConfigError(f"'{key}' is not valid in mode {mode}")
    merged = replace(config, mode=mode, **{k: _normalise(k, v) for k, v in updates.items() if k != "mode"})
    if mode == MODE_XN and merged.sync_mode == "address" and not merged.address:
        raise ConfigError("sync_mode 'address' needs an 'address' (3 to 5 hex bytes, TX_ADDR order)")
    return merged


def effective(config: SnifferConfig) -> dict:
    """The settings that matter in the current mode (for ``status`` and ``configure`` answers)."""
    keys = BLE_KEYS if config.mode == MODE_BLE else XN_KEYS
    values = asdict(config)
    out = {"mode": config.mode}
    for key in keys:
        if config.mode == MODE_XN and (
                (key == "address" and config.sync_mode != "address")
                or (key == "address_length" and config.sync_mode != "promiscuous")
                or (key in ("sync", "raw_length") and config.sync_mode != "raw")):
            continue
        out[key] = values[key]
    return out


def _xn_capture(config: SnifferConfig) -> tuple:
    """Return ``(sync word bytes, capture length, address/sync length)`` of the XN297L configuration."""
    body_len = (config.payload_length or xn297l.MAX_PAYLOAD) + 2 + config.extra_bytes
    if config.sync_mode == "raw":
        sync = bytes.fromhex(config.sync)
        return sync, config.raw_length, len(sync)
    if config.sync_mode == "address":
        tx_addr = bytes.fromhex(config.address)
        return xn297l.address_to_on_air(tx_addr, config.scrambled), body_len, len(tx_addr)
    return xn297l.PREAMBLE, config.address_length + body_len, config.address_length


def build_commands(config: SnifferConfig) -> list:
    """Firmware commands between ``stop`` and ``start`` for ``config``."""
    if config.mode == MODE_BLE:
        return ["mode ble", "bch " + config.adv_channels, f"bdwell {config.dwell_ms}",
                f"brssi {config.rssi_min}", "badv " + ("on" if config.only_advertising else "off"),
                "brsp " + ("on" if config.follow_scan_rsp else "off"), "bfollow " + config.follow]
    sync, capture_len, _ = _xn_capture(config)
    return ["mode xn297l", "sync " + sync.hex().upper(), f"len {min(capture_len, 250)}", "ch " + config.channels,
            f"dwell {config.xn_dwell_ms}", f"rate {config.rate}"]


def decode_context(config: SnifferConfig, gen: int) -> DecodeContext:
    """Decoder context for frames captured under ``config``."""
    if config.mode == MODE_BLE:
        return DecodeContext(gen=gen, mode=MODE_BLE)
    _, _, addr_len = _xn_capture(config)
    raw = config.sync_mode == "raw"
    return DecodeContext(gen=gen, mode=MODE_XN, addr_len=addr_len,
                         payload_len=0 if raw else config.payload_length, scrambled=config.scrambled,
                         promiscuous=config.sync_mode == "promiscuous", raw=raw, rate=xn297l.RATES[config.rate])
