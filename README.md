# ble-sniffer-bridge

[![CI](https://github.com/J0EK3R/ble-sniffer-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/J0EK3R/ble-sniffer-bridge/actions/workflows/ci.yml)

A small console service that owns an nRF52840 sniffer dongle (BLE and XN297L 2.4 GHz), keeps what it hears in a
ring buffer and hands it to **Claude through MCP** (control, raw and decoded frames, `wait_for` for test asserts,
pcapng recording) and to **Home Assistant's Mosquitto through MQTT**.

```
 nRF52840 dongle --USB CDC--> ble-sniffer-bridge --MCP (HTTP)--> Claude / test scripts
 (sniffer firmware)           ring buffer + decoder --MQTT-----> Mosquitto / Home Assistant
                                      |
                                      +--> pcapng files for Wireshark
```

## Features

- BLE advertising scan, connection following (`follow_device`), XN297L address / promiscuous / raw capture
- Ring buffer with monotonic sequence numbers, filters (MAC, address, name, RSSI, byte patterns with wildcards, ...)
- `wait_for` that blocks until a matching frame arrives: race free via `since`
- Markers (`mark`), pcapng / pcap recording and retroactive export of the buffer
- MQTT: frames per address, retained status with last-will, markers, rate limiting and de-duplication
- Dongle unplug / replug recovers by itself and re-applies the configuration
- Python 3.11+, only `pyserial` and `paho-mqtt` as dependencies, Windows and Linux

## Quick start

1. Flash the dongle with the prebuilt sniffer firmware 2.1.0
   ([bluetooth-protocols / Tools/xn297l-sniffer](https://github.com/J0EK3R/bluetooth-protocols/tree/main/Tools/xn297l-sniffer),
   `firmware/prebuilt`).
2. Install and run:

   ```
   pip install .
   copy config.example.toml ble-sniffer-bridge.toml      (edit: MQTT host, ...)
   set BLE_SNIFFER_MCP_TOKEN=<a long random string>
   ble-sniffer-bridge --config ble-sniffer-bridge.toml
   ```

3. Register it in Claude Code:

   ```
   claude mcp add --transport http ble-sniffer http://127.0.0.1:8765/mcp --header "Authorization: Bearer <token>"
   ```

## Documentation

| Topic | Document |
|---|---|
| Setup on the Windows test PC, autostart, update | [install](docs/install.md) |
| All settings, flags, environment variables | [configuration](docs/config.md) |
| MCP tools with examples, filters, limits | [MCP tools](docs/mcp-tools.md) |
| MQTT topics, payloads, Home Assistant | [MQTT](docs/mqtt.md) |
| Frames, timestamps, decoded fields | [data model](docs/data-model.md) |
| pcap / pcapng files and Wireshark | [recording](docs/recording.md) |
| Claude Code registration, test recipes | [Claude Code and test recipes](docs/claude-code.md) |
| Problems and their causes | [troubleshooting](docs/troubleshooting.md) |
| Internals | [architecture](docs/architecture.md), [development](docs/development.md), [origin of copied code](docs/origin.md) |

MIT licence.
