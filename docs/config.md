# Configuration

Precedence: **command line > environment > TOML file > defaults**. Unknown keys are an error (typo guard).
File lookup without `--config`: `$BLE_SNIFFER_CONFIG`, `./ble-sniffer-bridge.toml`,
`%APPDATA%\ble-sniffer-bridge\config.toml` (Linux: `~/.config/ble-sniffer-bridge/config.toml`).
Relative paths inside the file (`record_dir`, `token_file`, `log.file`) are relative to the file.
[`config.example.toml`](../config.example.toml) is a complete commented example.

## Command line

| Flag | Meaning |
|---|---|
| `--config PATH` | config file |
| `--port COM7` | serial port (default: auto-detect) |
| `--list-ports` | list serial ports and exit |
| `--record-dir DIR` | recording directory |
| `--mcp-host HOST`, `--mcp-port N` | MCP bind address / port (default 127.0.0.1:8765) |
| `--no-mcp` | do not start the MCP server |
| `--no-auth` | MCP without token (only with a loopback host) |
| `--mqtt-host HOST`, `--mqtt-port N` | broker (giving a host enables MQTT) |
| `--no-mqtt` | disable MQTT |
| `--log-level LEVEL` | DEBUG, INFO, WARNING, ERROR |
| `--version` | print the version |

## Environment

| Variable | Meaning |
|---|---|
| `BLE_SNIFFER_MCP_TOKEN` | bearer token of the MCP endpoint (wins over `token_file`) |
| `BLE_SNIFFER_MQTT_USER` | MQTT user name (wins over the file) |
| `BLE_SNIFFER_MQTT_PASSWORD` | MQTT password (the only way to set it) |
| `BLE_SNIFFER_CONFIG` | config file path |

A `token` / `password` key in the TOML is rejected, so secrets cannot end up in a committed file.

## `[sniffer]`

| Key | Default | Meaning |
|---|---|---|
| `port` | auto | serial port |
| `usb_ids` | `["2FE3:0100"]` | VID:PID list for auto-detection |
| `autostart` | `true` | start capturing as soon as the dongle is connected |
| `buffer_frames` | `20000` | ring buffer capacity, 100 to 1000000 (about 1 MB per 10 000 frames of ~100 bytes plus Python overhead) |
| `record_dir` | `recordings` | where recordings go |

`[sniffer.initial]` holds the dongle configuration applied on every (re)connect; the keys are those of the
`configure` tool ([mcp-tools.md](mcp-tools.md)). It is validated at start.

## `[mcp]`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | run the MCP server |
| `host` / `port` | `127.0.0.1` / `8765` | bind address |
| `token_file` | none | file containing the token |
| `max_wait_s` | `120` | upper limit of `wait_for` |
| `max_response_chars` | `30000` | hard cap of one tool answer |

## `[mqtt]` and `[mqtt.limits]`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | publish to MQTT |
| `host` / `port` | `localhost` / 1883 (8883 with `tls`) | broker |
| `username` | none | user name |
| `tls`, `cafile`, `insecure` | `false`, none, `false` | TLS, CA file, skip host name check |
| `client_id` | `ble-sniffer-<id>` | MQTT client id |
| `id` | lower-case host name | topic id (`[a-z0-9_-]`) |
| `prefix` | `ble-sniffer` | topic prefix |
| `keepalive` | `30` | seconds |
| `status_interval_s` | `30` | retained status refresh |
| limits `filter` | `{}` | filter object (see mcp-tools.md), e.g. `{ crc_ok = true }` |
| limits `max_per_topic_per_s` | `10` | per topic |
| limits `max_total_per_s` | `100` | all frame topics together |
| limits `adv_dedupe_ms` | `1000` | suppress identical advertising frames of one advertiser |
| limits `queue_size` | `2000` | frames waiting for the publisher thread |

## `[log]`

`level` (default `INFO`) and `file` (rotating, 5 x 1 MB; empty = stderr only).
