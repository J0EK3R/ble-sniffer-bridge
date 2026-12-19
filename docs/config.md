# Configuration reference

Three sources, highest priority first:

1. **command line** flags,
2. **environment** variables (only the ones listed below: token, MQTT user and password, config file path),
3. the **TOML file**,
4. built in defaults.

The whole configuration is validated before anything starts. An error prints `configuration error: <reason>` to
stderr and exits with code **2**; nothing is started. Unknown sections and keys are errors (typo guard, the message
lists the valid keys), and so is a value of the wrong TOML type (`[sniffer] buffer_frames: expected int`).
[`config.example.toml`](../config.example.toml) is a commented starting point; a full example is at the end of this
page.

Contents: [File lookup](#config-file-lookup) | [Command line](#command-line) | [Environment](#environment) |
[`[sniffer]`](#sniffer) | [`[sniffer.initial]`](#snifferinitial) | [`[mcp]`](#mcp) |
[Token and authentication](#mcp-token-and-authentication) | [`[mqtt]`](#mqtt) | [`[mqtt.limits]`](#mqttlimits) |
[`[log]`](#log) | [Full example](#full-example)

## Config file lookup

With `--config PATH` that file is used (a missing or unreadable file is a configuration error). Without it the first
**existing** file of this list is used:

1. the path in the environment variable `BLE_SNIFFER_CONFIG`,
2. `ble-sniffer-bridge.toml` in the current directory,
3. Windows: `%APPDATA%\ble-sniffer-bridge\config.toml`; Linux/macOS: `~/.config/ble-sniffer-bridge/config.toml`.

If none exists the bridge runs on the defaults (MCP on `127.0.0.1:8765`, no MQTT) and still needs a token.

**Relative paths** in the file (`[sniffer] record_dir`, `[mcp] token_file`, `[log] file`) are relative to the
directory of the config file. Without a config file they are relative to the current directory. A relative
`--record-dir` is relative to the current directory.

## Command line

`ble-sniffer-bridge [options]` or `python -m ble_sniffer_bridge [options]`.

| Flag | Overrides | Meaning |
|---|---|---|
| `--config PATH` | | config file (see lookup above) |
| `--port NAME` | `[sniffer] port` | serial port of the dongle, e.g. `COM7`, `/dev/ttyACM0` |
| `--list-ports` | | print the serial ports (`device`, `VID:PID`, manufacturer / product) and exit with 0 |
| `--record-dir DIR` | `[sniffer] record_dir` | directory for recordings |
| `--mcp-host HOST` | `[mcp] host` | bind address of the MCP server |
| `--mcp-port N` | `[mcp] port` | port of the MCP server |
| `--no-mcp` | `[mcp] enabled = false` | do not start the MCP server (then no token is needed) |
| `--no-auth` | | run the MCP server without a token (even if one is configured); only accepted with a loopback MCP host |
| `--mqtt-host HOST` | `[mqtt] host` and `enabled = true` | broker host; giving it **enables** MQTT |
| `--mqtt-port N` | `[mqtt] port` | broker port |
| `--no-mqtt` | `[mqtt] enabled = false` | disable MQTT (wins over `--mqtt-host`) |
| `--log-level LEVEL` | `[log] level` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `--version` | | print `ble-sniffer-bridge 0.1.0` and exit |
| `-h`, `--help` | | usage |

## Environment

| Variable | Meaning |
|---|---|
| `BLE_SNIFFER_MCP_TOKEN` | bearer token of the MCP endpoint; wins over `[mcp] token_file` |
| `BLE_SNIFFER_MQTT_USER` | MQTT user name; wins over `[mqtt] username` |
| `BLE_SNIFFER_MQTT_PASSWORD` | MQTT password; the **only** way to set it (a `password` key in the file is rejected) |
| `BLE_SNIFFER_CONFIG` | path of the config file (lookup step 1) |

Secrets never belong into the TOML file: `[mcp] token` and `[mqtt] password` are rejected with
`secrets must not be stored in the config file; use the environment variable ...`.

## `[sniffer]`

The dongle and the capture buffer.

| Key | Type | Default | Range / values | Effect |
|---|---|---|---|---|
| `port` | string | unset (auto-detect) | device name | Serial port of the dongle. Unset: detect by product string `XN297L Sniffer`, then by `usb_ids`, then the only serial port (see [install.md](install.md#5-find-the-com-port)). |
| `usb_ids` | list of strings | `["2FE3:0100"]` | `"VID:PID"` hex | USB ids used by the auto-detection when the product string does not match. |
| `autostart` | bool | `true` | | Start capturing as soon as the dongle is connected (and again after every reconnect). `false`: the dongle stays stopped until the `start` tool is called. |
| `buffer_frames` | int | `20000` | 100 .. 1000000 | Size of the ring buffer in frames. When full, the oldest frames are overwritten (`gap` in the answers). |
| `record_dir` | string | `recordings` | path | Directory for `record_start`, `save_pcap` and `list_recordings` files. Created on first use. |
| `initial` | table | empty | see below | Dongle configuration applied at every start and reconnect. |

## `[sniffer.initial]`

The configuration the dongle gets at start and after every reconnect. The keys are **exactly the keys of the
`configure` tool** except `start` (use `autostart` for that); they are validated at startup with the same parser, so
a typo or an invalid value is a configuration error. Mode specific keys of the other mode are rejected. Because
the dongle forgets its settings every time a program opens the port, this is the place to put the permanent setup.
`configure` calls at run time change the configuration until the bridge is restarted; they are re-applied after a
reconnect but not saved to the file.

| Key | Type | Default | Range / values | Mode |
|---|---|---|---|---|
| `mode` | string | `"ble"` | `ble`, `xn297l` | both |
| `adv_channels` | string | `"37,38,39"` | list of 37, 38, 39, each at most once, in hop order | ble |
| `dwell_ms` | int | `300` | 0 .. 60000 (0 = stay on the first channel) | ble |
| `rssi_min` | int | `-127` | -127 .. 0 (-127 = off) | ble |
| `only_advertising` | bool | `false` | | ble |
| `follow_scan_rsp` | bool | `true` | | ble |
| `follow` | string | `"off"` | `AA:BB:CC:DD:EE:FF`, optionally `,0` (public) or `,1` (random); `off` | ble |
| `sync_mode` | string | `"promiscuous"` | `address`, `promiscuous`, `raw` | xn297l |
| `address` | string | unset | 3 to 5 hex bytes in TX_ADDR order, e.g. `C1C2C3C4C5`; required for `sync_mode = "address"` | xn297l |
| `address_length` | int | `5` | 3 .. 5 | xn297l, promiscuous |
| `payload_length` | int | `0` | 0 .. 64 (0 = find the length via the CRC) | xn297l |
| `channels` | string | `"2,26,80"` | channel = MHz - 2400, 0 .. 100, single values and ranges (`2,26,80`, `0-83`), at most 84 entries | xn297l |
| `xn_dwell_ms` | int | `300` | 0 .. 60000 (0 = stay on the first channel) | xn297l |
| `rate` | string | `"nrf1m"` | `nrf1m`, `nrf2m`, `ble1m` | xn297l |
| `scrambled` | bool | `true` | | xn297l |
| `extra_bytes` | int | `0` | 0 .. 200 | xn297l |
| `sync` | string | `"AAAAAA"` | 3 to 5 hex bytes | xn297l, raw |
| `raw_length` | int | `64` | 1 .. 250 (bytes captured after the sync word) | xn297l, raw |

Details of the keys: [mcp-tools.md, `configure`](mcp-tools.md#configure). The dongle itself is only touched when the
connection is up; until then the values are kept as the desired state.

```toml
[sniffer.initial]
mode = "xn297l"
sync_mode = "promiscuous"
channels = "2,26,80"
xn_dwell_ms = 50
```

## `[mcp]`

| Key | Type | Default | Range / values | Effect |
|---|---|---|---|---|
| `enabled` | bool | `true` | | Start the MCP HTTP server. `false` (or `--no-mcp`): no endpoint, no token needed (MQTT only). |
| `host` | string | `"127.0.0.1"` | address | Bind address. `"0.0.0.0"` listens on all interfaces (LAN access, see [install.md](install.md#10-access-from-another-machine)). |
| `port` | int | `8765` | 1 .. 65535, or 0 | TCP port. `0` = let the OS choose (the log line `MCP endpoint:` shows the real port). |
| `token_file` | string | unset | path | File whose content (stripped) is the bearer token; used if the environment variable is empty. |
| `max_wait_s` | float | `120.0` | any | Upper limit of `wait_for`: the effective timeout is `min(timeout_s, max_wait_s)`. The tool schema itself allows 0 .. 120, so values above 120 have no effect. |
| `max_response_chars` | int | `30000` | any | Hard cap of the size of one tool answer (characters of the JSON text); frame lists are shortened to fit (`truncated`, `next_seq`). |

## MCP token and authentication

Every `POST /mcp` needs the header `Authorization: Bearer <token>` (compared in constant time); a wrong or missing
token gives HTTP 401. Only `GET /healthz` is open.

Token source, first match wins: environment `BLE_SNIFFER_MCP_TOKEN`, then `[mcp] token_file`. Startup rules:

| Situation | Result |
|---|---|
| MCP enabled, token found | authentication is on |
| MCP enabled, no token, no `--no-auth` | exit 2: `no MCP token: set the environment variable BLE_SNIFFER_MCP_TOKEN or [mcp] token_file (--no-auth is only allowed together with a loopback host)` |
| MCP enabled, no token, `--no-auth`, loopback host (`127.0.0.1`, `localhost`, `::1`) | runs without authentication |
| `--no-auth` with another host | exit 2: `--no-auth is only allowed with a loopback MCP host` |
| MCP disabled | no token needed |
| `token_file` unreadable | exit 2: `[mcp] token_file <path>: <reason>` |

`--no-auth` always switches authentication **off**, also when a token is configured (loopback hosts only).

## `[mqtt]`

Details of topics and payloads: [mqtt.md](mqtt.md).

| Key | Type | Default | Range / values | Effect |
|---|---|---|---|---|
| `enabled` | bool | `false` | | Publish to MQTT. `--mqtt-host` switches it on. |
| `host` | string | `"localhost"` | | Broker host name or address. |
| `port` | int | `0` | 0 .. 65535 | `0` = `1883`, or `8883` when `tls = true`. |
| `username` | string | unset | | Broker user name; `BLE_SNIFFER_MQTT_USER` wins. The password is only read from `BLE_SNIFFER_MQTT_PASSWORD`. |
| `tls` | bool | `false` | | TLS to the broker. |
| `cafile` | string | `""` | path | CA certificate file for `tls`; empty = system trust store. |
| `insecure` | bool | `false` | | Do not verify the broker's host name (`tls_insecure_set`); for tests only. |
| `client_id` | string | `ble-sniffer-<id>` | | MQTT client id. Not in the example file but accepted. |
| `id` | string | host name of the PC | | Topic id, lower-cased, characters other than `a-z 0-9 _ -` become `-`. Several bridges on one broker need different ids. |
| `prefix` | string | `"ble-sniffer"` | | Topic prefix (leading and trailing `/` are removed). Topics are `<prefix>/<id>/...`. |
| `keepalive` | int | `30` | >= 1 | MQTT keepalive in seconds. After roughly 1.5 x keepalive the broker publishes the last will `offline` when the bridge dies. |
| `status_interval_s` | int | `30` | | The retained status is re-published at least this often (and, checked once per second, as soon as `online`, `fw`, `link`, `mode`, `running`, `port` or `follow` change). |

paho reconnects by itself with a delay growing from 1 to 30 seconds. Client certificates (mutual TLS) are not supported.

## `[mqtt.limits]`

Rate limits and filter for **frame** topics. Markers, connection events, status and availability are never limited.
The keys are also accepted directly under `[mqtt]`, but `[mqtt.limits]` is the documented place.

| Key | Type | Default | Range | Effect |
|---|---|---|---|---|
| `filter` | table | `{}` | same object as the `filter` of `get_frames` | Only matching frames are published. Validated at startup. Example: `filter = { crc_ok = true }`. |
| `max_per_topic_per_s` | int | `10` | >= 1 | Token bucket (rate = burst) per topic, i.e. per advertiser / connection / XN297L address. |
| `max_total_per_s` | int | `100` | >= 1 | Token bucket for all frame topics together. |
| `adv_dedupe_ms` | int | `1000` | 0 = off | A BLE advertising frame that is byte-identical to the previous one of the same advertiser (same address, address type and PDU bytes) within this many ms is suppressed. Data channel and XN297L frames are never de-duplicated. |
| `queue_size` | int | `2000` | >= 1 | Capacity of the queue between the capture thread and the publisher. When it is full, new frames are dropped (counted in `dropped`). |

## `[log]`

| Key | Type | Default | Range / values | Effect |
|---|---|---|---|---|
| `level` | string | `"INFO"` | `DEBUG`, `INFO`, `WARNING`, `ERROR` (case insensitive) | Log level. `INFO` logs every tool call; `DEBUG` adds HTTP request lines and port-close problems. |
| `file` | string | `""` | path | Additionally write a rotating log file (1 MB per file, 5 old files kept, UTF-8). Empty = console only. |

Log lines look like `2026-12-19 11:29:30,490 INFO ble_sniffer_bridge.app: ...` and go to stderr.

## Full example

```toml
# C:\ble-sniffer\ble-sniffer-bridge.toml
# Secrets are NOT stored here:
#   BLE_SNIFFER_MCP_TOKEN, BLE_SNIFFER_MQTT_USER, BLE_SNIFFER_MQTT_PASSWORD (environment)

[sniffer]
port = "COM7"                    # unset = auto-detect
usb_ids = ["2FE3:0100"]          # VID:PID fallback of the auto-detection
autostart = true                 # capture as soon as the dongle is connected
buffer_frames = 50000            # 100 .. 1000000
record_dir = "recordings"        # relative to this file

[sniffer.initial]                # applied at start and after every reconnect; keys of the configure tool
mode = "ble"
adv_channels = "37,38,39"
dwell_ms = 300
rssi_min = -100
only_advertising = false
follow_scan_rsp = true
follow = "off"

[mcp]
enabled = true
host = "0.0.0.0"                 # LAN access; firewall rule + token required
port = 8765
token_file = "mcp-token.txt"     # alternative to BLE_SNIFFER_MCP_TOKEN
max_wait_s = 120
max_response_chars = 30000

[mqtt]
enabled = true
host = "homeassistant.local"
port = 0                         # 0 = 1883 (8883 with tls)
username = "sniffer"
tls = false
# cafile = "ca.pem"
insecure = false
id = "testpc"                    # topics: ble-sniffer/testpc/...
prefix = "ble-sniffer"
keepalive = 30
status_interval_s = 30

[mqtt.limits]
filter = { crc_ok = true }       # publish only frames with a valid CRC
max_per_topic_per_s = 10
max_total_per_s = 100
adv_dedupe_ms = 1000
queue_size = 2000

[log]
level = "INFO"
file = "bridge.log"
```
