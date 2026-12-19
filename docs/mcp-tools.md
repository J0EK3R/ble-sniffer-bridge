# MCP tools

Endpoint: `POST http://<host>:8765/mcp` (streamable HTTP, JSON-RPC 2.0, plain `application/json` replies, stateless),
header `Authorization: Bearer <token>`. Supported methods: `initialize`, `ping`, `tools/list`, `tools/call` and all
notifications. Tool results are `{"content":[{"type":"text","text":"<compact JSON>"}],"isError":false}`. Domain
errors (bad arguments, dongle problems) are results with `isError: true` and text
`{"error":"...","hint":"..."}`, never HTTP errors. Unknown tools and malformed requests are JSON-RPC errors.

Examples use the answer JSON only. Optional arguments are in brackets with their defaults.

## Frames

Every frame has a `seq` (starts at 1, never resets while the process lives, not even after `clear_buffer`).
Shapes (absent keys are not sent):

| Kind | `k` | Example (compact) |
|---|---|---|
| BLE advertising | `ble` | `{"seq":12,"t":1766140000123,"d":4126532,"k":"ble","ch":37,"rssi":-58,"crc":1,"aa":"8E89BED6","pdu":"ADV_IND","adv":"11:22:33:44:55:66","name":"Test","hex":"D6BE89...","n":29}` |
| BLE data (followed connection) | `ble` | `{"seq":..,"k":"ble","ch":12,"rssi":-61,"crc":1,"aa":"50655A21","pdu":"DATA","dir":"M->S","evt":5,"ll":"LL control LL_VERSION_IND","anchor":true,"hex":"..","n":..}` |
| XN297L | `xn` | `{"seq":..,"k":"xn","ch":2,"rssi":-55,"crc":1,"addr":"C1C2C3C4C5","payload":"AD1234808080","hex":"..","n":..}` |
| marker | `mark` | `{"seq":..,"k":"mark","t":..,"label":"before-cmd"}` |
| connection event | `conn` | `{"seq":..,"k":"conn","t":..,"ev":"new","aa":"50655A21","int_ms":30,"to_ms":2000,"lat":0,"hop":7,"chsel":2,"map":"FFFFFFFF1F"}`; `ev` is `new`, `upd`, `lost` (with `reason`) or `drop` (with `n`) |

- `t` = UTC epoch milliseconds, `d` = unwrapped device time in microseconds (exact spacing between frames; see
  [claude-code.md](claude-code.md) for accuracy). `crc` is 1 when the dongle's CRC check passed (XN297L: payload CRC;
  raw captures have no CRC and report 1).
- `hex` = the first `hex_bytes` bytes (default 48, max 300) of the on-air data: BLE = access address + PDU + CRC,
  XN297L = bytes starting at the address (preamble removed), raw = sync word + captured bytes. `n` = total length.
- `detail`: `compact` (above), `full` (adds all decoded fields such as `tx`, `target`, `conn`, `llid`, `plen`, plus
  `ts_us`, `epoch`, `flags`), `hex` (only `seq,t,d,hex`).

## Filters

An object; all keys ANDed; a list value means OR; `{}` matches everything. Unknown keys are an error.

| Key | Meaning |
|---|---|
| `kind` | `ble`, `xn`, `mark`, `conn` (or a list) |
| `mac` | BLE address `AA:BB:CC:DD:EE:FF` (colons optional, case-insensitive); matches advertiser or target |
| `aa` | BLE access address (display order), advertising is `8E89BED6` |
| `address` | XN297L address (TX_ADDR order hex) |
| `name` | substring of the BLE name, case-insensitive |
| `channel` | BLE channel index or XN297L RF channel (int or list) |
| `rssi_min` / `rssi_max` | dBm |
| `crc_ok` | true / false |
| `pdu` | `ADV_IND`, `SCAN_RSP`, `CONNECT_IND`, ... or `DATA` (data channel) |
| `dir` | `M->S` / `S->M` |
| `hex` | byte pattern, `??` = any byte, e.g. `7D??A7` (max 128 bytes). Searched in the PDU: BLE header + payload, XN297L payload, raw capture |
| `offset` | with `hex`: the pattern must start exactly at this byte offset |
| `where` | equality on decoded fields, e.g. `{"evt":5,"ll":"LL control LL_TERMINATE_IND"}` |
| `label` | substring of a marker label |

## Tools

### status
`status()` returns link (`connected` / `disconnected` / `released`), `fw`, `fw_ok`, `port`, `mode`, `running`, the
effective `config`, `follow`, `buffer` (`count`, `capacity`, `oldest_seq`, `last_seq`), `counters` (`frames`, `ble`,
`xn`, `crc_bad`, `dongle_dropped`, `unknown_lines`, `reconnects`, `rx_rate_per_s`), `recording`, `mqtt`, `uptime_s`,
`now_ms`, `diag` (last unknown lines), `last_error`, `version`.

### configure
`configure(mode, start, ...)` merges a partial update into the configuration and applies it.
`start: true|false` overrides the running state (default: stays as it was). Keys of the other mode are rejected
(`'address' is not valid in mode ble`). Answer: `{"config":{...},"applied":true,"pending":false,"running":true,...}`;
while the dongle is absent or released it is `applied:false, pending:true` and applied on connect. Switching
the mode stops a running recording (`recording_stopped` in the answer).

| Mode | Keys |
|---|---|
| BLE | `adv_channels` ["37,38,39"], `dwell_ms` [300], `rssi_min` [-127], `only_advertising` [false], `follow_scan_rsp` [true], `follow` ["off"] |
| XN297L | `sync_mode` ["promiscuous"; `address`, `raw`], `address` (3-5 hex bytes, TX_ADDR order), `address_length` [5], `payload_length` [0 = find via CRC], `channels` ["2,26,80", `0-83`; max 84], `xn_dwell_ms` [300], `rate` [`nrf1m`, `nrf2m`, `ble1m`], `scrambled` [true], `extra_bytes` [0], `sync` (raw, e.g. `AAAAAA`), `raw_length` [64] |

```json
{"name":"configure","arguments":{"mode":"xn297l","sync_mode":"address","address":"C1C2C3C4C5","channels":"2","start":true}}
```

### start / stop
`start()` / `stop()` return `{"running":..,"applied":..,"config":..}`. `start` without a configuration starts the BLE
advertising scan with defaults. The buffer survives `stop`.

### follow_device
`follow_device(address, type)`: BLE only. `address` is `AA:BB:CC:DD:EE:FF` or `off`; `type` 0 public / 1 random
(default: either). The dongle then reports only that device's packets, catches its CONNECT_IND and follows the
connection (encrypted payloads stay encrypted; following is not yet verified on hardware). Answer:
`{"follow":"112233445566,1","applied":true}`.

### get_frames
`get_frames(since [0], limit [50, max 500], filter, detail, hex_bytes, order ["asc"|"desc"])` answers
`{"frames":[...],"count":2,"next_seq":57,"last_seq":60,"oldest_seq":1,"gap":false,"truncated":false}`.
Use `next_seq` as the next `since`. `gap:true` means frames after `since` were already overwritten. The whole answer
is capped at 30 000 characters: if frames had to be dropped `truncated` is true and `next_seq` points after the last
delivered one.

### wait_for
`wait_for(filter, since [now], timeout_s [10, max 120], count [1, max 20], detail, hex_bytes)` blocks until `count`
matching frames exist after `since` (a match already in the buffer returns immediately).

```json
{"matched":true,"timed_out":false,"waited_ms":212,"frames":[{...}],"next_seq":61,"last_seq":63}
```

A timeout is a normal answer (`matched:false, timed_out:true`). If the dongle link is down while waiting the answer is
`matched:false, timed_out:false, link:"disconnected"`. **Race-free recipe:** take `seq` from `mark` (or
`status.buffer.last_seq`) *before* the stimulus and pass it as `since`.

### mark
`mark(label)` (1-120 characters) inserts a marker with the host clock into the buffer, running recordings (pcapng
packet comment on the next packet) and MQTT `<base>/marker`. Answer `{"seq":61,"t_ms":1766140000555}`.

### record_start / record_stop
`record_start(name, format ["pcapng"|"pcap"])` writes packets of the current mode to
`<record_dir>/<name>-<UTC yyyymmddThhmmss>.<ext>`; `name` matches `[A-Za-z0-9._-]{1,64}` (no path, no leading dot).
One recording at a time. `record_stop()` answers `{"path":"...","file":"...","frames":120,"bytes":9876,"duration_s":12.3,"marks":[{"t":..,"label":".."}]}`.
Link types: BLE = 256 (LE LL with pseudo header, built-in Wireshark dissector), XN297L = `DLT_USER0` 147 with a 12-byte
pseudo header (open with `Tools/xn297l-sniffer/wireshark/xn297l.lua`).

### save_pcap
`save_pcap(name, since [0], until, filter, limit [20000], format)` exports frames still in the ring buffer (retroactive
"save the last minutes") and answers like `record_stop`. One link type per file: with BLE and XN297L frames in the
buffer add `{"kind":"ble"}` to the filter. Markers in the range become packet comments.

### list_recordings
`list_recordings(limit [20])` -> `{"recordings":[{"file":"..","bytes":..,"mtime_ms":..}]}` newest first.

### list_devices
`list_devices(kind ["all"|"ble"|"xn"], min_rssi, seen_within_s, sort ["last_seen"|"rssi"|"count"], limit [30, max 200])`
-> `{"devices":[{"kind":"ble","id":"11:22:33:44:55:66,1","name":"Test","count":42,"rssi_last":-58,"rssi_max":-52,"rssi_avg":-60.1,"first_ms":..,"last_ms":..,"pdus":["ADV_IND"],"channels":[37,38,39]}],"total":3}`.
BLE devices are counted from advertising frames with a good CRC (`id` = address,address type); XN297L devices by
address (`crc_bad` counts failed CRCs).

### clear_buffer
`clear_buffer(devices [true])` -> `{"cleared":120,"last_seq":120}`; numbering continues.

### disconnect / connect
`disconnect()` releases the COM port (no auto-reconnect; `status.link` = `released`), `connect()` takes it again.
Both answer `{"link":"..."}`.

## Limits

`get_frames.limit` 500, `hex_bytes` 300, `wait_for.timeout_s` 120, `count` 20, answer size 30 000 characters
(`[mcp] max_response_chars`), filter `hex` 128 bytes, `mark` label 120 characters, request body 256 KiB.
