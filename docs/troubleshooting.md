# Troubleshooting

First look in every case: the `status` tool (or the retained MQTT topic `<base>/status`) and the log. The fields
that matter: `link`, `fw`, `fw_ok`, `running`, `want_running`, `last_error`, `counters`, `diag`.

Contents: [COM port busy](#com-port-busy) | [Dongle not found](#dongle-not-found) |
[Unplug / replug](#unplug-and-replug) | [Firmware too old](#firmware-too-old) | [No frames](#no-frames) |
[Frames are missing](#frames-are-missing) | [Claude Code cannot connect](#claude-code-cannot-connect-401-timeout) |
[Port 8765 in use](#the-bridge-does-not-start) | [Firewall](#firewall-and-lan) |
[MQTT broker down](#mqtt-broker-down-or-unreachable) | [Connection following](#connection-following) |
[Logs](#logs) | [Configuration errors](#configuration-errors)

## COM port busy

Symptom: `status.link` is `disconnected`, `last_error` or the log shows an error from the serial driver when
opening the port (on Windows typically `could not open port 'COM7': PermissionError(13, 'Access is denied.', ...)`),
and the bridge keeps retrying (4 s, 8 s, then every 10 s).

Cause: only one program can hold the serial port. Usual suspects: Wireshark with the extcap live capture of the same
dongle, a terminal program (PuTTY, Arduino monitor, ...), a second bridge instance, or an earlier bridge process that
is still running (check Task Manager for `python.exe` / `pythonw.exe`, or `Get-ScheduledTask`).

Fix: close the other program. To use Wireshark live capture on purpose, call the tool `disconnect` first (the link
becomes `released`, no retries) and `connect` afterwards. Recordings (`record_start`, `save_pcap`) avoid the problem.

## Dongle not found

Symptom: console / log every few seconds:

```
WARNING ble_sniffer_bridge.serial_link: dongle link: sniffer dongle not found; set 'port' in the config or use --port. Ports:
no serial ports found
```

(the list below the message shows the ports the bridge saw). Checks:

1. `ble-sniffer-bridge --list-ports`. Is a port with `XN297L Sniffer` listed? If not: other USB port or cable
   (charge-only cables have no data lines), Device Manager, Ports (COM & LPT).
2. The dongle shows a drive `UF2BOOT` instead of a COM port: it is in the bootloader (button pressed, or no valid
   firmware). Copy the `.uf2` again ([install.md](install.md#4-flash-the-dongle)) or unplug and replug.
3. Another serial device present and the product string differs: set `port = "COM7"` in `[sniffer]` (or `--port`). If
   several dongles are connected the message is `several dongles found, set 'port' ...`.
4. The COM number changes with the USB port: pin the dongle to one port, or use auto-detection (do not set `port`).

The bridge itself stays up while the dongle is absent; the MCP tools work and store the configuration
(`pending`).

## Unplug and replug

Unplugging a running dongle is handled: `link` becomes `disconnected`, `running` false (`want_running` stays true),
`last_error` shows `serial port failed: device disconnected`. The bridge retries; after the replug it reconnects, the
`reconnects` counter increases and the full configuration (mode, options, follow, start) is sent again. The ring
buffer, sequence numbers and a running recording survive; the dongle's device clock restarts, which increments
`epoch` of the frames. `wait_for` calls that are waiting return at once with `link` set (they do not wait for the
dongle to come back). Frames sent while the dongle was unplugged are of course lost.

If the dongle does not come back after the replug, see "Dongle not found" and "COM port busy".

## Firmware too old

`status.fw_ok` is `false`, or a `configure` / `start` answers `The dongle firmware does not support the BLE sniffer
(command 'mode ble' rejected). Flash firmware 2.1.0 or newer (firmware/prebuilt/).` or `... cannot follow a device
(command 'bfollow' rejected) ...`. Flash the 2.1.0 `.uf2` ([install.md](install.md#4-flash-the-dongle)). XN297L mode
works with older firmware, BLE mode and following need 2.1.0.

## No frames

Check in this order (`status`):

| Check | If wrong |
|---|---|
| `link` is `connected` | see the sections above |
| `running` is `true` | capturing is stopped: call `start`, or set `autostart = true`. `want_running` true but `running` false means the dongle is absent |
| `mode` is the one you expect | XN297L frames are not captured in BLE mode and vice versa; `configure {"mode":"xn297l"}` |
| `counters.frames` grows | if it grows but your query finds nothing, the filter is wrong (try `get_frames` without filter, then add keys one at a time) |
| `counters.unknown_lines` and `diag` | non-zero: the dongle sends lines the bridge does not understand; `diag` shows the last ones (firmware version mismatch) |
| `rssi_min` | a value above -127 hides weak advertising packets |
| BLE `adv_channels` / `dwell_ms` | a single channel with `dwell_ms: 0` misses advertisers on the other two |
| XN297L `channels` / `sync_mode` / `address` | the transmitter is on another channel or uses another address; use `promiscuous` with a wide channel list first, then narrow down |
| `buffer.oldest_seq` | frames older than the buffer are gone (`gap`); raise `buffer_frames` |

The LED of the dongle: red = receiver stopped, blue = running, short green flash = a frame was received. A running
dongle that never flashes green hears nothing on the configured channels. Place the dongle closer to the device
(RSSI) and away from the USB 3 ports and Wi-Fi adapters (2.4 GHz noise); a USB extension cable helps.

Frames with `crc: 0` are kept in the buffer and counted in `counters.crc_bad`; a filter `{"crc_ok":true}` hides
them.

## Frames are missing

The dongle has one radio and listens on one channel at a time. Advertising packets of a device on channel 38 are
missed while the dongle dwells on 37 or 39. Reduce `dwell_ms`, use `adv_channels: "38"`, or accept that a device
advertising often enough is caught within a few cycles. Frames lost inside the dongle (USB or CPU overload) are
reported as `conn` events with `ev: "drop"` and counted in `counters.dongle_dropped`. `get_frames` answers with
`gap: true` when you ask for frames the ring buffer already overwrote, and with `truncated: true` when the answer
was cut to `max_response_chars` (continue with `since = next_seq`).

## Claude Code cannot connect (401, timeout)

| Symptom | Cause and fix |
|---|---|
| `HTTP 401` / `unauthorized` | the token is wrong or not sent. The header must be `Authorization: Bearer <token>` without quotes or line breaks; compare the value with `echo %BLE_SNIFFER_MCP_TOKEN%` (cmd) or `$env:BLE_SNIFFER_MCP_TOKEN` on the bridge side. A token changed with `setx` only reaches **new** processes: restart the bridge (or the scheduled task). The token from the environment wins over `token_file`. With `.mcp.json` the variable must exist in the environment of the machine running Claude Code. |
| `HTTP 403 origin not allowed` | a browser or proxy sends an `Origin` header that differs from the `Host` header; call the endpoint without a proxy that rewrites `Host`. |
| timeout, connection refused | the bridge is not running (`curl http://<host>:8765/healthz`), the URL has the wrong host or port, the server listens on `127.0.0.1` only while the client is on another machine, or the firewall blocks it, see below. |
| the tool list is empty or the server is shown as failed | check the path: it must be `/mcp`, not `/` |
| `HTTP 405` | the client used `GET /mcp`; the server only answers `POST` |
| `HTTP 413` | request larger than 256 KiB |

A quick check from any machine: `curl http://<host>:8765/healthz` must print `{"ok":true}`; then the `ping` / `status`
calls from [mcp-tools.md](mcp-tools.md#transport-and-protocol).

## The bridge does not start

| Output | Meaning |
|---|---|
| `configuration error: ...` (exit 2) | see [Configuration errors](#configuration-errors) |
| `ERROR ble_sniffer_bridge.cli: cannot bind MCP port 127.0.0.1:8765: ...` (exit 3) | the port is used: another bridge instance (Task Manager, `netstat -ano | findstr 8765`), another program, or the address does not exist on this PC. Use `--mcp-port` or stop the other process. |
| nothing visible with `pythonw.exe` | there is no console: run it once with `python.exe` in a shell, or set `[log] file` |
| `No module named ble_sniffer_bridge` in the scheduled task | the task was registered with another Python (older script versions used the system one): register it again from the activated venv or with `-Python C:\ble-sniffer\venv\Scripts\pythonw.exe` ([install.md](install.md#11-autostart-at-logon-task-scheduler)) |

## Firewall and LAN

From the machine that runs Claude Code: `Test-NetConnection <testpc> -Port 8765` (PowerShell) or
`curl http://<testpc>:8765/healthz`. If it fails while the bridge runs on the PC:

1. `[mcp] host` must be `0.0.0.0` (or the PC's LAN address), not `127.0.0.1`; the log line `MCP endpoint:` shows the
   configured host.
2. The inbound rule exists and matches the network profile (Private / Public) of the PC:
   `Get-NetFirewallRule -DisplayName "ble-sniffer-bridge MCP"` and `Get-NetConnectionProfile`
   ([install.md](install.md#10-access-from-another-machine)).
3. The name resolves (`testpc.local` needs mDNS on Windows; try the IP address).

## MQTT broker down or unreachable

An unreachable broker is logged as `WARNING MQTT cannot connect to <host>:<port> ...` (first failure at once, then at
most once per minute; paho retries with a delay of 1 s growing to 30 s). The signs are `status.mqtt.connected: false`
with `connect_failures` and `last_error`, no `online` message on the broker, and `status.mqtt.dropped` growing (frames
are not buffered while disconnected). Check host, port (`1883` plain / `8883` TLS), user and password (a refused login
logs `WARNING MQTT connect refused: <reason>`), `tls` / `cafile` and whether the PC can reach the broker
(`Test-NetConnection homeassistant.local -Port 1883`). With the Home Assistant Mosquitto app the user must be a Home
Assistant user ([mqtt.md](mqtt.md#mosquitto-in-home-assistant)). A connection that was lost later is logged as
`WARNING MQTT disconnected: ...`. The MCP side and the capture are not affected by a broker outage.

If the broker is reachable but nothing arrives on a topic: frames are filtered and rate limited
([mqtt.md](mqtt.md#filter-de-duplication-and-rate-limiting)); watch `status.mqtt.suppressed`.

## Connection following

- Following catches the `CONNECT_IND` of one device: call `follow_device` **before** the central connects. A
  connection that already exists cannot be followed.
- The address is the advertiser's (peripheral's) address; give `type` (0 public, 1 random) if the same address exists
  in both forms. `list_devices` shows the type as the number after the comma.
- The dongle hops with the connection but has one radio: packets of a connection event can be missed (`gap: true` on a
  data frame, `drop` events). Long intervals and short, regular traffic follow best.
- Encrypted payloads are captured as they are.
- `only_advertising: true` disables following; BLE mode is required (`follow_device` is rejected in XN297L mode).
- Following is verified by tests and a simulation, not yet on real hardware. If it does not work with a real device,
  save a pcap of the advertising phase and report the `status.diag` lines.

## Logs

Log lines go to stderr (console) and, with `[log] file`, to a rotating file (1 MB per file, 5 old files):

```
2026-12-19 11:29:30,490 INFO ble_sniffer_bridge.app: ble-sniffer-bridge 0.1.1 starting
```

| Level | What is logged |
|---|---|
| `ERROR` | MCP port cannot be bound; tool handler crashes with a traceback |
| `WARNING` | dongle link problems (`dongle link: ...`, once per attempt), MQTT connect refused / disconnected |
| `INFO` (default) | start, MCP endpoint, MQTT connected, one line per tool call (`tool wait_for ok in 12 ms` / `failed`), stop |
| `DEBUG` | additionally every HTTP request line and serial close problems |

`--log-level DEBUG` (or `[log] level`) for a diagnosis session; remember that the scheduled task has no console, so
use `[log] file`. Tool failures are also visible to the caller (`isError: true` with the text); the log only says
`failed`.

## Configuration errors

The bridge prints `configuration error: ...` and exits with code 2 before anything starts. Examples (real):

```
configuration error: no MCP token: set the environment variable BLE_SNIFFER_MCP_TOKEN or [mcp] token_file (--no-auth is only allowed together with a loopback host)
configuration error: [mcp] unknown key 'foo'; valid keys: enabled, host, max_response_chars, max_wait_s, port, token_file
configuration error: [mcp] token: secrets must not be stored in the config file; use the environment variable BLE_SNIFFER_MCP_TOKEN or token_file
```

Other typical ones: `[sniffer] buffer_frames must be 100..1000000`, `[log] level must be one of DEBUG, INFO, WARNING, ERROR`,
`[sniffer] port: expected str` (wrong TOML type), `<file>: Expected ']' at the end of a table declaration (at line 1, column 5)` (TOML syntax error with line and column),
`cannot read <file>: No such file or directory`, and errors from `[sniffer.initial]` / `[mqtt.limits] filter` with the
same text as the `configure` tool or the filter parser. All keys: [config.md](config.md).
