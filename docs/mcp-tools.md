# MCP reference

The bridge is an MCP server (protocol versions `2025-06-18`, `2025-03-26`, `2024-11-05`) with 16 tools. All JSON
examples in this document are real answers of the bridge (running against the simulated dongle of the test suite),
trimmed where marked with `...`. Timestamps and file paths therefore differ from yours.

Contents: [Transport](#transport-and-protocol) | [Conventions](#conventions) | [Filters](#filters) |
[Limits](#limits) | Tools:
[status](#status) | [configure](#configure) | [start / stop](#start-and-stop) | [follow_device](#follow_device) |
[get_frames](#get_frames) | [wait_for](#wait_for) | [mark](#mark) | [record_start / record_stop](#record_start-and-record_stop) |
[save_pcap](#save_pcap) | [list_recordings](#list_recordings) | [list_devices](#list_devices) |
[clear_buffer](#clear_buffer) | [disconnect / connect](#disconnect-and-connect) | [Errors](#error-reference)

## Transport and protocol

| Item | Value |
|---|---|
| Endpoint | `POST http://<host>:<port>/mcp` (default `127.0.0.1:8765`) |
| Transport | MCP streamable HTTP, replies are plain `application/json` (no SSE, no sessions) |
| Authentication | header `Authorization: Bearer <token>` |
| Liveness | `GET /healthz` returns `{"ok":true}` without a token |
| Methods | `initialize`, `ping`, `tools/list`, `tools/call`; notifications (e.g. `notifications/initialized`) are accepted and answered with HTTP 202 |
| Batches | a JSON array of messages is supported |

HTTP status codes of the endpoint:

| Status | Body | Reason |
|---|---|---|
| 200 | JSON-RPC response | normal answer (also for tool errors, see `isError`) |
| 202 | empty | the message was a notification |
| 400 | `{"error":"invalid Content-Length"}` or a JSON-RPC parse error `-32700` / `-32600` (empty batch) | malformed request |
| 401 | `{"error":"unauthorized"}`, header `WWW-Authenticate: Bearer` | token missing or wrong |
| 403 | `{"error":"origin not allowed"}` | the `Origin` header does not match the `Host` header (DNS rebinding guard; normal MCP clients send no `Origin`) |
| 404 | `{"error":"not found"}` | other path than `/mcp`, `/healthz` |
| 405 | `{"error":"POST only"}`, header `Allow: POST` | `GET /mcp`, `DELETE` |
| 413 | `{"error":"request too large"}` | body larger than 256 KiB |

JSON-RPC errors (protocol level, HTTP 200): `-32700` invalid JSON, `-32600` not a JSON-RPC 2.0 message,
`-32601` `method not found: <method>`, `-32602` `unknown tool: <name>`, `-32603` `internal error`.

Real exchange with `curl` (Linux/macOS shell; PowerShell: see [install.md](install.md#9-smoke-test)):

```
curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" http://127.0.0.1:8765/mcp \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"mark","arguments":{"label":"hello"}}}'
```

```json
{"jsonrpc":"2.0","id":2,"result":{"content":[{"type":"text","text":"{\"seq\":151,\"t_ms\":1797676416840}"}],"isError":false}}
```

`initialize` answers with `serverInfo` `{"name":"ble-sniffer-bridge","version":"0.1.1"}`, `capabilities`
`{"tools":{}}` and an `instructions` text that summarises the race free test pattern; the protocol version is the
one the client asked for if supported, else `2025-06-18`.

## Conventions

- **Tool result**: `result.content[0].text` is a JSON document (compact, UTF-8) - the **answer** shown for every tool
  below. `result.isError` is `false` for success. MCP clients such as Claude show the parsed answer; in the
  examples below only the answer is printed.
- **Tool errors** are results with `isError: true` and the answer `{"error":"<text>"}` plus an optional
  `"hint"`. They are meant to be read and corrected. Arguments are validated before the tool runs against the
  schema (types, enums, ranges, required, **unknown arguments are rejected**).
- `since` always means "frames with `seq` greater than this". Take it from `status.buffer.last_seq`, `mark.seq` or a
  previous `next_seq`.
- Answers never exceed `max_response_chars` (30000 by default): frame lists are shortened from the end and flagged
  (`truncated: true`, `next_seq` = the last delivered seq).
- The frame JSON shape is described in [data-model.md](data-model.md).
- While the dongle is absent or released, control tools (`configure`, `start`, `stop`, `follow_device`) only store the
  new desired state and answer `applied: false, pending: true`; it is applied as soon as the dongle is connected.

## Filters

`get_frames`, `wait_for`, `save_pcap` and `[mqtt.limits] filter` take the same **filter object**. All given keys are
ANDed; a list value means OR over its entries; `{}` matches every frame. Unknown keys and malformed values are
errors that list the valid keys.

| Key | Value | Matches |
|---|---|---|
| `kind` | `"ble"`, `"xn"`, `"mark"`, `"conn"` or a list | frames of that kind |
| `mac` | `"11:22:33:44:55:66"` (colons, spaces optional, case insensitive) or list | BLE frames whose advertiser (`adv`) **or** target address (`target`) equals it |
| `aa` | 8 hex digits in display order, e.g. `"50655A21"`, or list | BLE frames with this access address (`"8E89BED6"` = all advertising packets) |
| `address` | 3 to 5 hex bytes, e.g. `"C1C2C3C4C5"`, or list | XN297L frames with this TX address (`addr`) |
| `name` | text | BLE frames whose name contains the text (case insensitive, substring) |
| `channel` | integer or list | frames received on this channel (BLE channel index, XN297L MHz - 2400) |
| `rssi_min`, `rssi_max` | integer dBm | packets at least / at most this strong (marks and events never match) |
| `crc_ok` | `true` / `false` | packets with a good / failed CRC (marks and events never match) |
| `pdu` | `"ADV_IND"`, `"SCAN_RSP"`, `"CONNECT_IND"`, `"DATA"`, ... or list (case insensitive) | frames whose decoded `pdu` equals one of the names |
| `dir` | `"M->S"` or `"S->M"` | data channel frames of that direction |
| `hex` | bytes with `??` wildcard bytes, e.g. `"7DB7A7??80"` (spaces ignored, at most 128 bytes) | frames whose bytes contain the pattern (see below) |
| `offset` | integer >= 0, only together with `hex` | anchors the pattern: it must start exactly at this byte offset |
| `where` | object `{field: value}` | frames whose fields equal all given values (exact JSON equality). Packets: the decoded fields, e.g. `{"tx":1}`, `{"evt":5}`, `{"conn":false}`. Connection events (`kind: "conn"`): the event fields, e.g. `{"ev":"new"}`, `{"ev":"lost"}`, `{"aa":"50655A21"}` |
| `label` | text | marker frames whose label contains the text (case sensitive) |

**Which bytes `hex` searches**: for BLE the PDU **header + payload** (no access address, no CRC; offset 0 is the
first header byte); for decoded XN297L frames the **payload** (scrambler removed); for raw captures the whole capture
(sync word + bytes). The `hex` field in the answers shows other bytes for BLE and XN297L, see
[data-model.md](data-model.md#which-bytes-the-filters-see).

Real filter examples (answers trimmed to `seq`):

```json
{"filter":{"mac":"11:22:33:44:55:66","pdu":["ADV_IND","SCAN_RSP"],"rssi_min":-60,"hex":"0201??0509","offset":8}}
```

matches an advertisement of that device whose advertising data starts (at PDU offset 8 = after header and address)
with flags `02 01 xx` followed by the name length/type `05 09` (answer: seq 1).

```json
{"filter":{"address":"C1C2C3C4C5","hex":"7D??A7","channel":26}}      XN297L frame with that payload pattern on RF channel 26
{"filter":{"name":"tes","channel":[37,39]}}                         name contains "tes", on channel 37 or 39
{"filter":{"kind":"mark","label":"before-cmd"}}                     a marker
{"filter":{"pdu":"DATA","dir":"S->M"}}                              data of a followed connection, peripheral to central
{"filter":{"crc_ok":false}}                                         broken frames only
```

Filter errors (real):

```json
{"error":"unknown filter key(s) ['colour']; valid keys: kind, mac, aa, address, name, channel, rssi_min, rssi_max, crc_ok, pdu, dir, hex, offset, where, label"}
{"error":"filter 'hex': 'ZZ' is not a hex byte or ??"}
{"error":"filter 'offset' needs 'hex'"}
{"error":"filter 'mac': '1234' is not 6 hex bytes"}
{"error":"filter 'dir' must be 'M->S' or 'S->M'"}
```

`where` works for connection events too: `{"kind":"conn","where":{"ev":"new"}}` matches only the `new` events (and
`{"kind":"conn","where":{"ev":"lost"}}` the end of the connection). Since 0.1.1; earlier versions never matched a
connection event with `where`.

## Limits

| What | Limit |
|---|---|
| `get_frames` `limit` | 1 .. 500, default 50 |
| `hex_bytes` | 0 .. 300, default 48 |
| `wait_for` `timeout_s` | 0 .. 120 (also capped by `[mcp] max_wait_s`), default 10 |
| `wait_for` `count` | 1 .. 20, default 1 |
| `mark` `label` | 1 .. 120 characters |
| recording `name` | 1 .. 64 characters of `A-Z a-z 0-9 . _ -`, no leading dot |
| `save_pcap` `limit` | 1 .. 1,000,000, default 20000 |
| `list_recordings` `limit` | 1 .. 200, default 20 |
| `list_devices` `limit` | 1 .. 200, default 30 |
| `hex` filter pattern | at most 128 bytes |
| answer size | `[mcp] max_response_chars`, default 30000 characters |
| request body | 256 KiB |
| ring buffer | `[sniffer] buffer_frames`, default 20000 frames |
| one command to the dongle | answered within 2 s, else `no answer from dongle for '<cmd>'` |

## status

Dongle link, firmware, mode, running state, effective configuration, buffer range, counters, recording and MQTT
state. Call it first, and before a stimulus to get `buffer.last_seq`. No arguments.

| Answer field | Meaning |
|---|---|
| `fw`, `fw_ok` | firmware version of the dongle; `fw_ok` is false for versions older than 2.1.0 |
| `port` | serial port in use (or the last selected one) |
| `link` | `connected`, `disconnected` (dongle absent / failed, retrying) or `released` (after `disconnect`) |
| `mode`, `config` | current mode and the effective configuration of that mode |
| `running` | the dongle is capturing right now |
| `want_running` | capturing is wanted (it starts as soon as the dongle is connected) |
| `recording` | `null`, or `{"active":true,"name":"<file>","frames":N,"bytes":N}` |
| `follow` | `{"addr":<followed device or null>,"connected":<bool>}`; while a connection exists also `aa` and `int_ms` |
| `buffer` | `count`, `capacity`, `oldest_seq`, `last_seq` |
| `counters` | `frames`, `ble`, `xn` (received packets), `crc_bad`, `dongle_dropped` (frames lost inside the dongle), `unknown_lines` (unparseable lines), `reconnects`, `rx_rate_per_s` (packets in the last second) |
| `last_error` | last link or configuration error text, or `null` |
| `uptime_s`, `now_ms` | seconds since start; host UTC epoch ms now |
| `diag` | the last (up to 20) unknown lines of the dongle, 200 characters each |
| `version` | bridge version |
| `mqtt` | `{"enabled":false}` or `{"enabled":true,"connected":bool,"published":N,"suppressed":N,"dropped":N,"connect_failures":N,"last_error":str|null}` |

Real answer (dongle connected, capturing, one advertiser seen):

```json
{"fw":"2.1.0","fw_ok":true,"port":"COM7","link":"connected","mode":"ble","running":true,"want_running":true,
 "config":{"mode":"ble","adv_channels":"37,38,39","dwell_ms":200,"rssi_min":-127,"only_advertising":false,
           "follow_scan_rsp":true,"follow":"112233445566,1"},
 "recording":{"active":true,"name":"bench-run1-20261219T102809123.pcapng","frames":3,"bytes":300},
 "follow":{"addr":"112233445566,1","connected":true,"aa":"50655A21","int_ms":30},
 "buffer":{"count":9,"capacity":20000,"oldest_seq":1,"last_seq":9},
 "counters":{"frames":6,"ble":6,"xn":0,"crc_bad":0,"dongle_dropped":3,"unknown_lines":0,"reconnects":0,"rx_rate_per_s":0},
 "last_error":null,"uptime_s":32,"now_ms":1797676102045,"diag":[],"version":"0.1.1",
 "mqtt":{"enabled":true,"connected":true,"published":9,"suppressed":0,"dropped":0,"connect_failures":0,"last_error":null}}
```

Dongle unplugged (real):

```json
{"fw":"2.1.0","fw_ok":true,"port":"COM7","link":"disconnected","mode":"ble","running":false,"want_running":true,
 "config":{"mode":"ble","adv_channels":"37,38,39","dwell_ms":300,"rssi_min":-127,"only_advertising":false,
           "follow_scan_rsp":true,"follow":"off"},
 "recording":null,"follow":{"addr":null,"connected":false},
 "buffer":{"count":0,"capacity":20000,"oldest_seq":1,"last_seq":0},
 "counters":{"frames":0,...,"reconnects":0,"rx_rate_per_s":0},
 "last_error":"serial port failed: device disconnected","uptime_s":4,"now_ms":1797676136768,"diag":[],
 "version":"0.1.1","mqtt":{"enabled":true,"connected":true,"published":0,"suppressed":0,"dropped":0,"connect_failures":0,"last_error":null}}
```

`running` is false but `want_running` stays true: capturing resumes after the replug. `follow.connected` reports the
last `new` / `upd` / `lost` connection event seen since the last `follow_device` / `follow` / `mode` change; it is
`false` while following is off or the mode is not `ble`.

## configure

Partially update the dongle configuration and apply it. Keys not given keep their value. The settings of both modes
are remembered: switching `mode` does not lose the other mode's values. Keys that belong to the other mode are
rejected. The configuration is re-applied automatically after every reconnect.

| Argument | Type | Range / values | Mode | Meaning |
|---|---|---|---|---|
| `mode` | string | `ble`, `xn297l` | both | capture mode (default at startup: `ble`) |
| `start` | boolean | | both | `true` start, `false` stop capturing after configuring; omitted: keep the state |
| `adv_channels` | string | `37`, `38`, `39`, each at most once, e.g. `"39,37"` | ble | advertising channels in hop order (default `37,38,39`) |
| `dwell_ms` | integer | 0 .. 60000 | ble | time per advertising channel; 0 = stay on the first (default 300) |
| `rssi_min` | integer | -127 .. 0 | ble | hide advertising packets weaker than this dBm; -127 = off (default) |
| `only_advertising` | boolean | | ble | never follow connections (default false) |
| `follow_scan_rsp` | boolean | | ble | also report SCAN_REQ / SCAN_RSP of the followed device (default true) |
| `follow` | string | `AA:BB:CC:DD:EE:FF`, optional `,0`/`,1`; `off` | ble | device to follow (same as `follow_device`) |
| `sync_mode` | string | `address`, `promiscuous`, `raw` | xn297l | how the radio finds packets (default `promiscuous`) |
| `address` | string | 3 to 5 hex bytes, TX_ADDR order, e.g. `C1C2C3C4C5` | xn297l | required for `sync_mode` `address` |
| `address_length` | integer | 3 .. 5 | xn297l | promiscuous: address length (default 5) |
| `payload_length` | integer | 0 .. 64 | xn297l | payload length; 0 = find it via the CRC (default 0) |
| `channels` | string | MHz-2400, 0..100, lists and ranges, max 84 entries, e.g. `2,26,80` or `0-83` | xn297l | RF channels to hop over (default `2,26,80`) |
| `xn_dwell_ms` | integer | 0 .. 60000 | xn297l | time per channel; 0 = stay on the first (default 300) |
| `rate` | string | `nrf1m`, `nrf2m`, `ble1m` | xn297l | data rate (default `nrf1m`) |
| `scrambled` | boolean | | xn297l | scrambler on (default true) |
| `extra_bytes` | integer | 0 .. 200 | xn297l | extra bytes captured after the frame, e.g. to look for acknowledgements (default 0) |
| `sync` | string | 3 to 5 hex bytes | xn297l raw | sync word (default `AAAAAA`) |
| `raw_length` | integer | 1 .. 250 | xn297l raw | bytes captured after the sync word (default 64) |

Note the different names `dwell_ms` (BLE) and `xn_dwell_ms` (XN297L).

Answer: `config` (the effective configuration of the resulting mode: BLE mode lists the BLE keys; XN297L mode lists the
XN297L keys, with `address` only for `sync_mode` address, `address_length` only for promiscuous and `sync` /
`raw_length` only for raw), `applied` (sent to the dongle), `pending` (stored, not yet sent: dongle absent or
released), `running`, `want_running`, and `recording_stopped` (the summary of a recording that was stopped because
the mode changed: a file holds one link type only).

Request and answer, switch to XN297L promiscuous scanning:

```json
{"mode":"xn297l","sync_mode":"promiscuous","channels":"2,26,80","xn_dwell_ms":0,"start":true}
```
```json
{"config":{"mode":"xn297l","sync_mode":"promiscuous","address_length":5,"payload_length":0,"channels":"2,26,80",
           "xn_dwell_ms":0,"rate":"nrf1m","scrambled":true,"extra_bytes":0},
 "applied":true,"pending":false,"running":true,"want_running":true}
```

Raw capture and address mode:

```json
{"sync_mode":"raw","sync":"AAAAAA","raw_length":8,"start":true}
{"sync_mode":"address","address":"C1C2C3C4C5","payload_length":4}
```

Dongle unplugged or released (real answer of `{"mode":"ble"}` after `disconnect`):

```json
{"config":{"mode":"ble","adv_channels":"37,38,39","dwell_ms":200,"rssi_min":-127,"only_advertising":false,
           "follow_scan_rsp":true,"follow":"off"},"applied":false,"pending":true,"running":false,"want_running":true}
```

Errors (real):

```json
{"error":"argument 'dwell_ms' must be 0..60000"}
{"error":"'sync_mode' is not valid in mode ble"}
{"error":"'dwell_ms' is not valid in mode xn297l"}
{"error":"'36' is not an advertising channel; use 37, 38 and 39, e.g. 37,38,39"}
{"error":"sync_mode 'address' needs an 'address' (3 to 5 hex bytes, TX_ADDR order)"}
{"error":"unknown argument 'bogus'","hint":"valid arguments: mode, start, adv_channels, ..."}
```

Further errors: firmware too old (`The dongle firmware does not support the BLE sniffer (command 'mode ble'
rejected). Flash firmware 2.1.0 or newer`, or `... cannot follow a device (command 'bfollow' rejected) ...`), a command
timeout (`no answer from dongle for '<cmd>'`) with the hint `check status.link; the dongle may be unplugged or
released`.

## start and stop

`start`: start capturing with the current configuration (the configuration is sent first if the dongle does not hold
it yet). `stop`: stop capturing; the ring buffer keeps its frames. No arguments. Both answer like `configure`. They
set `want_running` (so a reconnect resumes or stays stopped accordingly).

```json
{"config":{"mode":"ble","adv_channels":"37,38,39","dwell_ms":200,"rssi_min":-127,"only_advertising":false,
           "follow_scan_rsp":true,"follow":"112233445566,1"},"applied":true,"pending":false,"running":false,"want_running":false}
```

(real answer of `stop`; `start` gives `running:true,want_running:true`.) With the dongle absent the answer is
`applied:false,pending:true`.

## follow_device

BLE mode only: follow the connection of a device. When the dongle sees the `CONNECT_IND` of that device it
switches to the data channels and reports the connection's packets (`pdu: "DATA"`) and `conn` events. Only one
device is followed at a time.

| Argument | Type | Required | Meaning |
|---|---|---|---|
| `address` | string | yes | `AA:BB:CC:DD:EE:FF` (colons optional, case insensitive), or `off` / `all` / empty to stop following |
| `type` | integer 0 or 1 | no | `0` public, `1` random address; default: either. Ignored for `off`. |

Answer: `follow` (the stored value: 12 upper-case hex digits plus `,0`/`,1` if a type was given, or `off`), `applied`,
`pending`.

```json
{"address":"11:22:33:44:55:66","type":1}
```
```json
{"follow":"112233445566,1","applied":true,"pending":false}
```

Errors: `{"error":"'follow_device' is only valid in mode ble"}` (real) in XN297L mode;
`'<text>' is not a device address; use AA:BB:CC:DD:EE:FF optionally followed by ,0 (public) or ,1 (random)` for a
bad address. Following does not work with `only_advertising: true`.

## get_frames

Read frames after `since` that match `filter`.

| Argument | Type | Default | Range | Meaning |
|---|---|---|---|---|
| `since` | integer | 0 | >= 0 | only frames with seq greater than this |
| `limit` | integer | 50 | 1 .. 500 | maximum number of frames |
| `filter` | object | `{}` | | see [Filters](#filters) |
| `detail` | string | `compact` | `compact`, `full`, `hex` | fields per frame, see [data-model.md](data-model.md#detail-levels) |
| `hex_bytes` | integer | 48 | 0 .. 300 | bytes of `hex` per frame |
| `order` | string | `asc` | `asc`, `desc` | `asc` = oldest first starting after `since`; `desc` = the `limit` newest matches, newest first |

| Answer field | Meaning |
|---|---|
| `frames` | the frames |
| `count` | number of frames in this answer |
| `truncated` | `true` if frames were dropped from the end of the list to respect `max_response_chars` |
| `next_seq` | use it as `since` of the next call. `asc`: seq of the last returned frame when more matches exist (or the answer was truncated), else `last_seq`. `desc`: `last_seq`. |
| `last_seq` | newest seq in the buffer |
| `oldest_seq` | oldest seq still in the buffer |
| `gap` | `true` if frames after `since` were already overwritten |

Request and real answer:

```json
{"since":0,"limit":3}
```
```json
{"next_seq":3,"last_seq":4,"oldest_seq":1,"gap":false,
 "frames":[
  {"seq":1,"t":1797676083131,"d":14420780,"k":"ble","ch":37,"rssi":-58,"crc":1,"aa":"8E89BED6","pdu":"ADV_IND","adv":"11:22:33:44:55:66","name":"Test","hex":"D6BE898E400F665544332211020106050954657374ABCDEF","n":24},
  {"seq":2,"t":1797676083131,"d":14420807,"k":"ble","ch":38,"rssi":-71,"crc":1,"aa":"8E89BED6","pdu":"ADV_IND","adv":"66:77:88:99:AA:BB","hex":"D6BE898E0009BBAA99887766020106ABCDEF","n":18},
  {"seq":3,"t":1797676083131,"d":14420814,"k":"ble","ch":37,"rssi":-60,"crc":1,"aa":"8E89BED6","pdu":"SCAN_RSP","adv":"11:22:33:44:55:66","name":"Test","hex":"D6BE898E440C665544332211050954657374ABCDEF","n":21}],
 "count":3,"truncated":false}
```

`detail: "hex"` with `hex_bytes: 8` returns the smallest form:

```json
{"next_seq":1,"last_seq":4,"oldest_seq":1,"gap":false,"frames":[{"seq":1,"t":1797676083131,"d":14420780,"hex":"D6BE898E400F6655"}],"count":1,"truncated":false}
```

Paging through everything: call with `since: 0`; while the answer has `count > 0`, call again with `since = next_seq`.
Stop when `count` is 0 or `next_seq` equals `last_seq` and `truncated` is false. A truncated answer (real example:
`limit 500`, `detail full`, `hex_bytes 300` on a 150 frame buffer):

```json
{"next_seq":107,"last_seq":150,"oldest_seq":1,"gap":false,"count":107,"truncated":true,"frames":[...107 frames, 29950 characters...]}
```

After `clear_buffer` an empty answer looks like this (`gap` stays false: the frames were removed on purpose, not
overwritten):

```json
{"next_seq":150,"last_seq":150,"oldest_seq":151,"gap":false,"frames":[],"count":0,"truncated":false}
```

Errors (real): `{"error":"argument 'limit' must be 1..500"}`, `{"error":"unknown argument 'bogus'","hint":"valid arguments: since, limit, filter, detail, hex_bytes, order"}`, filter errors as above.

## wait_for

Block until `count` frames matching `filter` exist after `since`. This is the tool for test asserts.

**Race free recipe**: take `status.buffer.last_seq` (or `mark.seq`) **before** the stimulus and pass it as `since`;
frames that arrive between the stimulus and the `wait_for` call are found, none is missed. Without `since` the
wait starts at the frame that is newest at the time of the call (frames from before are not considered).

| Argument | Type | Default | Range | Meaning |
|---|---|---|---|---|
| `filter` | object | required | | see [Filters](#filters); `{}` matches every frame (including markers) |
| `since` | integer | now | >= 0 | only frames with seq greater than this |
| `timeout_s` | number | 10 | 0 .. 120 (and `max_wait_s`) | maximum wait; 0 = check once |
| `count` | integer | 1 | 1 .. 20 | matches needed |
| `detail`, `hex_bytes` | | `compact`, 48 | as for `get_frames` | frame rendering |

| Answer field | Meaning |
|---|---|
| `matched` | `true` if `count` frames matched |
| `timed_out` | `true` if the time ran out without enough matches. **A timeout is not an error.** |
| `waited_ms` | time spent waiting |
| `frames`, `count`, `truncated` | the matching frames (all collected matches if not enough; at most `count` if matched) |
| `next_seq` | seq of the last matched frame when `matched`, else `last_seq` at the end of the wait |
| `last_seq` | newest seq in the buffer |
| `link` | only present when the wait ended early because the dongle link is not connected (`disconnected` / `released`); then `matched` and `timed_out` are both `false` and `waited_ms` is small |

A successful wait (real), peripheral-to-central data frame after a mark:

```json
{"filter":{"pdu":"DATA","dir":"S->M"},"since":4,"timeout_s":3,"detail":"full"}
```
```json
{"matched":true,"timed_out":false,"waited_ms":0,"next_seq":7,"last_seq":9,
 "frames":[{"seq":7,"t":1797676089344,"d":20633647,"k":"ble","ch":12,"rssi":-61,"crc":1,"aa":"50655A21","pdu":"DATA","dir":"S->M","evt":1,"llid":2,"ll":"LL data (start/complete) 9 bytes","ts_us":1797676089344200,"epoch":2,"flags":7,"hex":"215A65500209070004001B2A000102010203","n":18}],
 "count":1,"truncated":false}
```

A timeout (real):

```json
{"matched":false,"timed_out":true,"waited_ms":500,"next_seq":9,"last_seq":9,"frames":[],"count":0,"truncated":false}
```

A wait while the dongle is absent or released returns at once (real):

```json
{"matched":false,"timed_out":false,"waited_ms":0,"next_seq":0,"last_seq":0,"link":"disconnected","frames":[],"count":0,"truncated":false}
```

A test should therefore check `matched`, and look at `link` when it is false and `timed_out` is false.

Several matches: `{"filter":{"mac":"11:22:33:44:55:66","pdu":"ADV_IND"},"since":150,"count":3,"timeout_s":5}` returns
the first three advertisements after seq 150 (`matched:true` when three exist).

## mark

Insert a labelled marker (host clock) into the stream. It becomes a frame (`k: "mark"`), a packet comment in running
recordings and exports, and an MQTT message on `<base>/marker`.

| Argument | Type | Required | Meaning |
|---|---|---|---|
| `label` | string | yes | 1 .. 120 characters |

Answer: `seq` (use it as `since`) and `t_ms` (host UTC epoch ms).

```json
{"label":"before-cmd"}
```
```json
{"seq":4,"t_ms":1797676084081}
```

Error (real): `{"error":"argument 'label' must be 1..120 characters long"}`.

## record_start and record_stop

`record_start` starts recording the packets of the current mode into a file in the record directory; `record_stop`
finishes it. One recording at a time. A mode change (`configure`) stops the recording automatically (see
`recording_stopped` in the `configure` answer). Details of the files: [recording.md](recording.md).

`record_start` arguments:

| Argument | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `name` | string | yes | | file name stem, 1 .. 64 characters of `A-Z a-z 0-9 . _ -`, no leading dot |
| `format` | string | no | `pcapng` | `pcapng` or `pcap` (classic pcap has no comments) |

The file is named `<name>-<UTC yyyymmddThhmmssmmm>.<pcapng|pcap>`. Answer: `recording` (true), `file` and absolute
`path`.

```json
{"name":"bench-run1"}
```
```json
{"recording":true,"file":"bench-run1-20261219T102809123.pcapng","path":"C:\\ble-sniffer\\recordings\\bench-run1-20261219T102809123.pcapng"}
```

(the real answer contained a Linux path; shown here with the Windows form of the same field).

`record_stop` has no arguments. Answer: `path`, `file`, `frames` (packets written), `bytes`, `duration_s`, `marks`
(the markers inserted during the recording: `[{"t":<ms>,"label":"..."}]`, at most 100).

```json
{"path":"/.../rec/xn-run-20261219T102831123.pcap","file":"xn-run-20261219T102831123.pcap","frames":2,"bytes":102,"duration_s":1.1,"marks":[{"t":1797676111620,"label":"stimulus"}]}
```

Errors (real): `{"error":"no recording is active"}`, `{"error":"name must be 1-64 characters of A-Z a-z 0-9 . _ - (no path, no leading dot)"}`;
also `already recording to <file>; stop it first`, `format must be 'pcapng' or 'pcap'`.

## save_pcap

Export frames that are **still in the ring buffer** to a file (retroactive recording): after a test failed, save what
happened. Markers in the range become packet comments. One link type per file.

| Argument | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `name` | string | yes | | file name stem as for `record_start` |
| `since` | integer | no | 0 | export frames with seq greater than this |
| `until` | integer | no | all | export frames up to this seq |
| `filter` | object | no | `{}` | only packets matching; markers are always included |
| `limit` | integer | no | 20000 | 1 .. 1,000,000 frames |
| `format` | string | no | `pcapng` | `pcapng` or `pcap` |

Answer like `record_stop`: `path`, `file`, `frames`, `bytes`, `duration_s` (time the export took), `marks`.

```json
{"name":"retro","since":4,"filter":{"kind":"ble"}}
```
```json
{"path":"/.../rec/retro-20261219T102822123.pcapng","file":"retro-20261219T102822123.pcapng","frames":3,"bytes":300,"duration_s":0.0,"marks":[]}
```

Errors (real): `{"error":"no packets to save (empty buffer or filter matches nothing)"}`,
`{"error":"buffer holds both BLE and XN297L frames; add a 'kind' to the filter"}` (add `"filter":{"kind":"ble"}` or
`"xn"`).

## list_recordings

Newest capture files (`.pcapng`, `.pcap`) of the record directory, newest first. Argument `limit` (1 .. 200,
default 20).

```json
{"recordings":[{"file":"retro-20261219T102822123.pcapng","bytes":300,"mtime_ms":1797676102115},
               {"file":"bench-run1-20261219T102809123.pcapng","bytes":300,"mtime_ms":1797676102099}]}
```

The list is empty if the directory does not exist yet.

## list_devices

Devices heard on the air with counters and RSSI statistics (see [data-model.md](data-model.md#device-table)).

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `kind` | string | `all` | `ble`, `xn` or `all` |
| `min_rssi` | integer | | only devices whose **best** RSSI is at least this dBm |
| `seen_within_s` | number >= 0 | | only devices heard within the last N seconds |
| `sort` | string | `last_seen` | `last_seen` (newest first), `rssi` (strongest first), `count` (most packets first) |
| `limit` | integer 1..200 | 30 | maximum entries |

Answer: `devices` and `total` (number of matching devices before `limit`), `truncated: true` only if the list had to be
shortened for the answer size cap.

| Device field | Meaning |
|---|---|
| `kind` | `ble` or `xn` |
| `id` | BLE: `"<address>,<tx bit>"` (`0` public, `1` random); XN297L: TX address |
| `name` | last name seen (BLE, if any) |
| `count`, `crc_bad` | packets counted, and how many had a failed CRC (`crc_bad` only if > 0) |
| `rssi_last`, `rssi_max`, `rssi_avg` | last, best and average RSSI (good frames only) |
| `first_ms`, `last_ms` | first / last time heard (UTC epoch ms) |
| `pdus`, `channels` | PDU types and channels seen |

```json
{"sort":"rssi","limit":5}
```
```json
{"devices":[{"kind":"ble","id":"11:22:33:44:55:66,1","count":3,"rssi_last":-58,"rssi_max":-58,"rssi_avg":-58.7,"first_ms":1797676083131,"last_ms":1797676089344,"pdus":["ADV_IND","SCAN_RSP"],"channels":[37,38],"name":"Test"},
             {"kind":"ble","id":"66:77:88:99:AA:BB,0","count":1,"rssi_last":-71,"rssi_max":-71,"rssi_avg":-71.0,"first_ms":1797676083131,"last_ms":1797676083131,"pdus":["ADV_IND"],"channels":[38]}],
 "total":2}
```

XN297L device (real): `{"kind":"xn","id":"C1C2C3C4C5","count":2,"rssi_last":-55,"rssi_max":-55,"rssi_avg":-55.0,"first_ms":1797676111792,"last_ms":1797676111792,"pdus":[],"channels":[2,26]}`.

## clear_buffer

Empty the ring buffer (sequence numbers continue, see [data-model.md](data-model.md#sequence-numbers)) and, by
default, the device table. Argument `devices` (boolean, default true). Answer: `cleared` (frames removed) and
`last_seq`.

```json
{"cleared":150,"last_seq":150}
```

Useful at the start of a test run. A `since` taken before the call is then older than `oldest_seq`, so a following
`get_frames` reports `gap: true`; use the new `last_seq` as `since`.

## disconnect and connect

`disconnect` releases the serial port (for example for a Wireshark live capture); `link` becomes `released` and no
reconnect is attempted. `connect` takes the port again (waits up to 3 s for the link to come up) and the
configuration is re-applied. No arguments. Both answer with the link state.

```json
{"link":"released"}
{"link":"connected"}
```

While released, `configure` / `start` / `follow_device` store their changes (`pending`), `wait_for` returns at once
with `link: "released"`, the ring buffer keeps its frames and MQTT keeps publishing the status. After `connect` the
answer may be `{"link":"disconnected"}` if the dongle did not answer within 3 s; it keeps retrying in the
background.

## Error reference

| Where | Error text (start) | Cause |
|---|---|---|
| any tool | `missing argument '<name>'` | required argument absent |
| any tool | `unknown argument '<name>'` + hint `valid arguments: ...` | typo; `additionalProperties` is false |
| any tool | `argument '<name>' must be of type <type>` | wrong JSON type (a boolean is not an integer) |
| any tool | `argument '<name>' must be one of [...]` | enum violation |
| any tool | `argument '<name>' must be <low>..<high>` | number out of range |
| any tool | `argument '<name>' must be <low>..<high> characters long` | string length |
| any tool | `arguments must be an object` | `arguments` is not a JSON object |
| filter tools | `unknown filter key(s) [...]; valid keys: ...`, `filter '<key>' ...` | malformed filter |
| `configure`, `follow_device` | `'<key>' is not valid in mode <mode>` | key of the other mode |
| `configure` | `unknown configuration key(s) ...` | not reachable through the tool schema, appears in config files |
| control tools | `The dongle firmware does not support the BLE sniffer ...` | firmware older than 2.1.0 |
| control tools | `dongle rejected '<cmd>': <text>`, `dongle is not connected`, `cannot write to the dongle: ...`, `no answer from dongle for '<cmd>'` + hint | the dongle refused, vanished or did not answer |
| recording tools | `no recording is active`, `already recording to ...`, name / format errors, `no packets to save ...` | see the tool sections |
| `tools/call` | JSON-RPC `-32602 unknown tool: <name>` | not a tool error but a protocol error |
| any tool | `internal error: <exception>` | a bug; the details are in the log (`ERROR`) |
