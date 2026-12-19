# Frame and data model

Everything the bridge captures becomes a **frame** in a ring buffer. The same JSON shape is used by `get_frames`,
`wait_for`, the MQTT frame topics and the documentation here. All examples below are real output of the bridge
(running against the simulated dongle used by the test suite; trimmed where noted).

Contents: [Kinds](#frame-kinds) | [Sequence numbers](#sequence-numbers) | [Timestamps](#timestamps) |
[Common fields](#common-fields) | [BLE advertising](#ble-advertising-frames) | [BLE data channel](#ble-data-channel-frames) |
[XN297L](#xn297l-frames) | [Markers](#marker-frames) | [Connection events](#connection-event-frames) |
[Detail levels](#detail-levels) | [Raw hex layout](#raw-hex-layout) | [Device table](#device-table) |
[Decoded fields in filters](#which-bytes-the-filters-see)

## Frame kinds

| `k` | Origin | Time source | Stored in recordings |
|---|---|---|---|
| `ble` | BLE packet heard by the dongle (advertising channels, or data channels of a followed connection) | dongle clock | yes (link type 256) |
| `xn` | XN297L or raw 2.4 GHz capture | dongle clock | yes (link type 147) |
| `mark` | label inserted by the `mark` tool | host clock | as packet comment |
| `conn` | event line of the dongle: followed connection `new` / `upd` / `lost`, or `drop` (frames lost inside the dongle) | dongle clock, `drop` host clock | no |

## Sequence numbers

`seq` is an integer counter assigned when a frame enters the ring buffer. It starts at 1, increases by one per frame
(markers and connection events count too), is **never reset** (not by `clear_buffer`, not by a dongle reconnect) and
is the same in MCP answers, MQTT payloads and recordings of one bridge run. A restart of the bridge restarts it at 1.

The buffer holds at most `buffer_frames` frames. `oldest_seq` is the seq of the oldest frame still stored
(`last_seq + 1` when the buffer is empty). Queries with `since` return frames with `seq > since`; if frames after
`since` were already overwritten (`since + 1 < oldest_seq`) the answer has `gap: true`. Frames removed by
`clear_buffer` are not a gap: `since = 0` after a clear reports `gap: false` (only frames overwritten afterwards count).

## Timestamps

| Field | Unit | Meaning |
|---|---|---|
| `t` | ms | **UTC epoch milliseconds** of the host (`1797676083131` = 2026-12-19 11:28:03 UTC). For packets: arrival time of the first packet of the capture plus the exact dongle clock spacing. |
| `d` | us | **Device time** in microseconds, unwrapped. The dongle has a 32 bit microsecond counter that wraps every 71.6 minutes; the bridge unwraps it so `d` increases monotonically. Differences of `d` are exact to microseconds. |
| `ts_us` | us | (`detail=full`) UTC epoch microseconds, the value `t` is derived from; also written into recordings. |
| `epoch` | count | (`detail=full`) Number of the time base. `d` differences are only comparable inside one epoch. It increments when the dongle is started, after a reconnect, and when the mapping to the host clock drifts by more than 2 s. |

Accuracy: the **absolute** `t` is good to a few milliseconds (USB latency, PC clock, NTP). The **relative** spacing
of two frames in one epoch (`d`) is exact to microseconds. For tests prefer `mark` + `wait_for(since=...)` over
comparing clocks, see [claude-code.md](claude-code.md#time-correlation). `mark` frames and `drop` events carry only
the host time (`t`, no `d`).

## Common fields

Packet frames (`ble`, `xn`) always carry:

| Field | Type | Meaning |
|---|---|---|
| `seq` | int | sequence number |
| `t`, `d` | int | time, see above |
| `k` | string | `"ble"` or `"xn"` |
| `ch` | int | BLE: channel index 0..39 (37, 38, 39 = advertising; 0..36 data channels). XN297L: RF channel = MHz - 2400 |
| `rssi` | int | signal strength in dBm |
| `crc` | int | `1` CRC ok, `0` CRC failed (a frame with a failed CRC is kept; its decoded fields may be missing) |
| `hex` | string | upper-case hex of the on-air bytes, cut to `hex_bytes` (default 48, max 300) |
| `n` | int | full length of the on-air bytes (`hex` may be shorter) |

## BLE advertising frames

Real compact example (`get_frames`, `detail=compact`):

```json
{"seq":1,"t":1797676083131,"d":14420780,"k":"ble","ch":37,"rssi":-58,"crc":1,"aa":"8E89BED6","pdu":"ADV_IND",
 "adv":"11:22:33:44:55:66","name":"Test","hex":"D6BE898E400F665544332211020106050954657374ABCDEF","n":24}
```

| Field | Detail | Meaning |
|---|---|---|
| `aa` | compact | access address in display order (`8E89BED6` is the fixed advertising access address) |
| `pdu` | compact | PDU type: `ADV_IND`, `ADV_DIRECT_IND`, `ADV_NONCONN_IND`, `SCAN_REQ`, `SCAN_RSP`, `CONNECT_IND`, `ADV_SCAN_IND`, `ADV_EXT_IND`, `AUX_CONNECT_RSP` (anything else is shown with its numeric type) |
| `adv` | compact | advertiser address `AA:BB:CC:DD:EE:FF` (ADV_IND, ADV_DIRECT_IND, ADV_NONCONN_IND, SCAN_RSP, ADV_SCAN_IND; for ADV_EXT_IND when the extended header carries it) |
| `target` | full | target address of `ADV_DIRECT_IND`, `SCAN_REQ`, `CONNECT_IND` (there `adv` is not set) |
| `name` | compact | device name from the advertising data (shortened or complete local name), if present |
| `tx` | full | address type bit of the packet: `0` public, `1` random |
| `conn` | full | `true` if the PDU type is connectable (`ADV_IND`, `ADV_DIRECT_IND`) |

The decoded fields are only present when the packet could be parsed; a frame with a failed CRC or a truncated PDU
may have only `aa` (and possibly `pdu`).

## BLE data channel frames

Only present after `follow_device` caught the `CONNECT_IND` of a device. Real compact example (the first packet of
a connection event, sent by the central):

```json
{"seq":6,"t":1797676089344,"d":20633626,"k":"ble","ch":12,"rssi":-61,"crc":1,"aa":"50655A21","pdu":"DATA",
 "dir":"M->S","evt":1,"ll":"LL control LL_VERSION_IND","anchor":true,"hex":"215A655003060C0901020304010203","n":15}
```

| Field | Detail | Meaning |
|---|---|---|
| `aa` | compact | access address of the connection |
| `pdu` | compact | always `"DATA"` |
| `dir` | compact | `M->S` central (master) to peripheral (slave), `S->M` the other way |
| `evt` | compact | connection event counter as reported by the dongle |
| `ll` | compact | short description of the link layer PDU: `LL control <opcode name>`, `LL data (start/complete) 9 bytes`, `LL data (continuation) ...`, `LL empty PDU`; `MD` is appended when the More Data bit is set |
| `llid` | full | link layer id 0..3 (3 = control) |
| `anchor` | compact | `true` on the first packet of a connection event |
| `gap` | compact | `true` if the dongle probably missed a packet of this event |

Encrypted payloads are captured but not decrypted. Connection following is covered by unit tests and a simulation;
it has not been verified on real hardware by the author (see [claude-code.md](claude-code.md#limits-of-the-dongle)).

## XN297L frames

Address mode / promiscuous mode, real compact example:

```json
{"seq":11,"t":1797676111792,"d":43081464,"k":"xn","ch":26,"rssi":-55,"crc":1,"addr":"C1C2C3C4C5",
 "payload":"7DB7A7F0","hex":"26758828440208830277D7","n":11}
```

| Field | Detail | Meaning |
|---|---|---|
| `addr` | compact | TX address in TX_ADDR order (5 bytes shown here; 3 to 5 depending on the configuration) |
| `payload` | compact | payload bytes after removing the scrambler |
| `plen` | full | payload length (known, or found via the CRC when `payload_length = 0`) |

`hex` holds the **on-air** bytes starting at the address (the 3 byte preamble `71 0F 55` that the dongle prepends
in promiscuous mode is removed), i.e. address, payload and the 16 bit CRC with the scrambler still applied: 5 + 4 + 2
= 11 bytes in the example. If no payload length with a valid CRC is found, the frame has `crc: 0`, no `addr` /
`payload`, and only the bytes in `hex`.

Raw mode (`sync_mode = "raw"`), real example:

```json
{"seq":13,"t":1797676112794,"d":44083841,"k":"xn","ch":26,"rssi":-66,"crc":1,"sync":"AAAAAA",
 "raw":"0102030405060708","hex":"AAAAAA0102030405060708","n":11}
```

`sync` is the configured sync word, `raw` the `raw_length` captured bytes after it (no decoding, no CRC check: `crc`
is always 1).

## Marker frames

```json
{"seq":10,"k":"mark","t":1797676111620,"label":"stimulus"}
```

Markers take a seq like frames, so `mark.seq` can be used as `since` ("everything after this point"). They have no
`d`, `ch`, `rssi`. They appear in `get_frames` / `wait_for` results when the filter does not exclude them (use
`{"kind":"ble"}` or `{"kind":"xn"}` to skip them) and as comments in recordings.

## Connection event frames

Real examples:

```json
{"seq":5,"k":"conn","t":1797676089344,"ev":"new","aa":"50655A21","int_ms":30,"to_ms":2000,"lat":0,"hop":7,"chsel":2,"sca":5,"map":"FFFFFFFF1F"}
{"seq":8,"k":"conn","t":1797676089344,"ev":"drop","n":3}
```

| Field | Present for | Meaning |
|---|---|---|
| `ev` | all | `new` (CONNECT_IND caught), `upd` (parameter update), `lost` (connection ended), `drop` (frames lost inside the dongle) |
| `aa` | new, upd, lost | access address of the connection |
| `int_ms` | if reported | connection interval in ms (units of 1.25 ms, converted) |
| `to_ms` | if reported | supervision timeout in ms |
| `lat` | if reported | peripheral latency |
| `evt` | if reported | connection event counter |
| `hop`, `chsel`, `sca` | if reported | hop increment, channel selection algorithm (1 or 2), sleep clock accuracy class |
| `map` | if reported | channel map as hex |
| `reason` | if reported | reason text of a `lost` event |
| `n` | drop | number of lost frames (added to `counters.dongle_dropped`) |

Connection events are not packets: they are not written to recordings and not matched by `hex` / `rssi` filters. The
`status.follow` object is derived from the newest `new` / `upd` / `lost` event.

## Detail levels

`get_frames` and `wait_for` accept `detail`:

| `detail` | Fields |
|---|---|
| `compact` (default) | common fields plus the decoded fields marked "compact" above; no `tx`, `conn`, `llid`, `target`, `plen` |
| `full` | all decoded fields plus `ts_us`, `epoch`, `flags` (the firmware flag bits as integer: 1 = CRC ok, 2 = slave to master, 4 = data channel, 32 = anchor, 64 = gap) |
| `hex` | only `seq`, `t`, `d`, `hex` (smallest, for bulk transfer) |

Marker and connection event frames look the same in every detail level. MQTT frame topics use `full` with `hex`
cut to 64 bytes. Real `full` example:

```json
{"seq":1,"t":1797676083131,"d":14420780,"k":"ble","ch":37,"rssi":-58,"crc":1,"aa":"8E89BED6","pdu":"ADV_IND","tx":1,
 "adv":"11:22:33:44:55:66","name":"Test","conn":true,"ts_us":1797676083131333,"epoch":2,"flags":1,
 "hex":"D6BE898E400F665544332211020106050954657374ABCDEF","n":24}
```

## Raw hex layout

`hex` is what the dongle reported, de-whitened, as one string without separators. Example advertising frame
(`D6BE898E400F665544332211020106050954657374ABCDEF`):

| Bytes | Hex | Meaning |
|---|---|---|
| 0-3 | `D6 BE 89 8E` | access address, little endian on air (display order `8E89BED6`) |
| 4 | `40` | PDU header byte 0: type = 0 (`ADV_IND`), TxAdd = 1 (random address) |
| 5 | `0F` | length of the payload (15) |
| 6-11 | `66 55 44 33 22 11` | advertiser address, **reversed** (displayed `11:22:33:44:55:66`) |
| 12-... | `02 01 06` `05 09 54 65 73 74` | advertising data: flags; complete local name "Test" |
| last 3 | `AB CD EF` | CRC |

Data channel frame: access address (4, little endian) + header (2: LLID and flags, length) + payload + CRC (3).
XN297L frame: see the XN297L section; raw capture: sync word + captured bytes.

## Which bytes the filters see

The `hex` filter key searches a different byte string than the `hex` field shows for BLE:

| Kind | Filter `hex` / `offset` operate on | `hex` field shows |
|---|---|---|
| `ble` | PDU header + payload (the access address and the CRC are **not** included; offset 0 = header byte 0) | access address + header + payload + CRC |
| `xn` (decoded) | the payload bytes (scrambler removed) | on-air bytes from the address on, scrambled |
| `xn` (raw) | the whole capture (sync word + raw bytes) | the same |

Details and examples: [mcp-tools.md, filters](mcp-tools.md#filters).

## Device table

The engine keeps a table of the devices heard (`list_devices`), a least-recently-seen cache of 500 entries. BLE
devices are keyed by advertiser address and address type (`id` = `"11:22:33:44:55:66,1"`, the number is the `tx`
bit) and only counted for advertising frames with a good CRC; XN297L devices by their TX address (`id` =
`"C1C2C3C4C5"`). Per device: packet count, count of CRC errors, first / last seen (`first_ms`, `last_ms`), last /
best / average RSSI (only from good-CRC frames), the PDU types and channels seen, the last name.
