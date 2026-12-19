# Installation

## Requirements

- Python 3.11 or newer (Windows or Linux)
- An nRF52840 dongle flashed with the sniffer firmware **2.1.0** or newer
  (`firmware/prebuilt/xn297l_sniffer_nrf52840_mdk_usb_dongle.uf2` in
  [bluetooth-protocols / Tools/xn297l-sniffer](https://github.com/J0EK3R/bluetooth-protocols/tree/main/Tools/xn297l-sniffer);
  copy the file to the dongle's UF2 drive after entering the bootloader). The firmware is used unchanged.

## Install

```
python -m venv .venv
.venv\Scripts\activate                 (Linux: source .venv/bin/activate)
pip install .                          (development: pip install -e .[dev])
```

Runtime dependencies are only `pyserial` and `paho-mqtt`.

## Find the dongle

```
ble-sniffer-bridge --list-ports
```

prints every serial port with its `VID:PID`, manufacturer and product string. The bridge picks the dongle by
(1) `--port` / `[sniffer] port`, (2) the product string `XN297L Sniffer`, (3) a `VID:PID` from `usb_ids`
(default `2FE3:0100`, the Zephyr default; not verified on real hardware, check the list), (4) the only serial port
of the machine. If that is ambiguous the error lists the candidates. On Windows the dongle appears as a
`COMx` port without extra driver (Windows 10 and later use the built-in CDC driver). On Linux add your user to the
`dialout` group.

The dongle may be absent at start: the link stays `disconnected` and retries every 2 s (back-off to 10 s).

## Run

```
set BLE_SNIFFER_MCP_TOKEN=<a long random string>
ble-sniffer-bridge --config ble-sniffer-bridge.toml
```

Ctrl+C / SIGTERM / Ctrl+Break stop it in an orderly way (recording closed, `stop` sent to the dongle, MQTT
`offline` published). Exit codes: 0 ok, 2 configuration error, 3 the MCP port cannot be bound.

Generate a token, for example: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. The server refuses
to start without a token unless `--no-auth` is given and the host is a loopback address.

## Autostart on Windows (Task Scheduler)

`scripts/register-autostart.ps1` registers a task that starts the bridge at logon of the current user and restarts
it after a failure (every minute, up to 999 times):

```
setx BLE_SNIFFER_MCP_TOKEN "<token>"                 (user-level variable, open a new shell afterwards)
.\scripts\register-autostart.ps1 -Config C:\ble-sniffer\ble-sniffer-bridge.toml
Start-ScheduledTask -TaskName ble-sniffer-bridge
```

The task runs only while the user is logged on (the dongle is a USB device). It uses `pythonw.exe` (no console
window); pass `-Python python.exe` to see the log, or set `[log] file` to write a rotating log file.
`GET http://127.0.0.1:8765/healthz` answers `{"ok":true}` without authentication for monitoring.

## LAN access

Set `host = "0.0.0.0"` in `[mcp]` to reach the endpoint from another machine and restrict it with a firewall rule
to your LAN. The bearer token is mandatory then. The endpoint speaks plain HTTP: do not expose it to untrusted
networks (put a TLS reverse proxy in front if needed).

## Time

Frames carry UTC timestamps; keep the PC on NTP (`w32tm /query /status`, `w32tm /resync`). See
[claude-code.md](claude-code.md) for the accuracy figures.

## Wireshark and the bridge

Only one program can hold the COM port. Use the `disconnect` tool (and `connect` afterwards) to release it for a
live Wireshark capture, or record files with `record_start` / `save_pcap` and open them in Wireshark.
