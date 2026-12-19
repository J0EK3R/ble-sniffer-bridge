# MQTT reference

The bridge can publish what it hears to an MQTT broker (typically the Mosquitto of Home Assistant). MQTT is for
observation and automation: **frames, markers, connection events and the status**. It cannot control the dongle
(control goes through [MCP](mcp-tools.md)). MQTT is off by default; `[mqtt] enabled = true` or `--mqtt-host` switches
it on, see [config.md](config.md#mqtt).

Contents: [Topics](#topics) | [Payloads](#payloads) | [Rate limiting](#filter-de-duplication-and-rate-limiting) |
[Delivery and reconnects](#delivery-guarantees-and-reconnects) | [Mosquitto in Home Assistant](#mosquitto-in-home-assistant) |
[Home Assistant examples](#home-assistant-examples) | [Command line](#watching-with-mosquitto_sub)

All payloads are UTF-8 JSON in compact form (no spaces), except `availability` (plain text). The examples below are
real messages of the bridge captured with the topic id `testpc` against the simulated dongle of the test suite.

## Topics

`base` = `<prefix>/<id>` = `ble-sniffer/<host name>` by default (`[mqtt] prefix` and `id`). The id is lower-case and
only `a-z 0-9 _ -`. Hex values in topics are lower-case without separators.

| Topic | Content | QoS | Retained | When |
|---|---|---|---|---|
| `<base>/availability` | `online` / `offline` (plain text) | 1 | yes | `online` after every broker connect; `offline` as last will and on an orderly stop |
| `<base>/status` | status object | 1 | yes | after connect, when it changes, and at least every `status_interval_s` |
| `<base>/frames/ble/<mac>` | one advertising frame | 0 | no | per BLE advertising packet; `<mac>` = advertiser address, e.g. `112233445566` |
| `<base>/frames/ble/conn/<aa>` | one data channel frame | 0 | no | per packet of a followed connection; `<aa>` = access address, e.g. `50655a21` |
| `<base>/frames/ble/_other` | one BLE frame without advertiser | 0 | no | e.g. `SCAN_REQ`, `CONNECT_IND` (they carry a target, not an advertiser) and unparseable packets |
| `<base>/frames/xn297l/<address>` | one XN297L frame | 0 | no | `<address>` = TX address, e.g. `c1c2c3c4c5` |
| `<base>/frames/xn297l/_raw` | one raw or undecodable XN297L frame | 0 | no | raw mode, and frames whose CRC could not be matched |
| `<base>/marker` | marker | 1 | no | each `mark` call |
| `<base>/event` | connection event | 1 | no | `new` / `upd` / `lost` of the followed connection and `drop` (frames lost inside the dongle) |

Subscribe to `ble-sniffer/testpc/frames/#` for all frames, `ble-sniffer/testpc/+` for status, marker and events
(`availability`, `status`, `marker`, `event`).

## Payloads

### availability

```
ble-sniffer/testpc/availability  online
```

### status

Retained. A subset of the MCP `status` answer plus a timestamp:

```json
{"online":true,"version":"0.1.1","fw":"2.1.0","link":"connected","mode":"ble","running":true,"port":"COM7","follow":{"addr":"112233445566,1","connected":true,"aa":"50655A21","int_ms":30},"buffer":{"last_seq":9},"counters":{"frames":6,"ble":6,"xn":0,"crc_bad":0,"dongle_dropped":3,"unknown_lines":0,"reconnects":0,"rx_rate_per_s":3},"ts":1797676090145}
```

| Field | Meaning |
|---|---|
| `online` | always `true` in this message (an offline bridge is reported through `availability`) |
| `version`, `fw` | bridge version, dongle firmware version |
| `link` | `connected`, `disconnected`, `released` |
| `mode`, `running`, `port` | capture mode, capturing now, serial port |
| `follow` | followed device and connection state, as in MCP `status` |
| `buffer.last_seq` | newest seq |
| `counters` | as in MCP `status` |
| `ts` | host UTC epoch ms of this message |

The status is published after every broker connect and then whenever `online`, `fw`, `link`, `mode`, `running`,
`port` or `follow` change (checked once per second), and in any case every `status_interval_s` seconds (default 30)
so `counters` stay current. Changes of `counters` and `buffer` alone do not trigger a publication.

### frames

The payload is the `full` shape of the frame (see [data-model.md](data-model.md)) with `hex` cut to 64 bytes.
BLE advertisement on `ble-sniffer/testpc/frames/ble/112233445566`:

```json
{"seq":1,"t":1797676083131,"d":14420780,"k":"ble","ch":37,"rssi":-58,"crc":1,"aa":"8E89BED6","pdu":"ADV_IND","tx":1,"adv":"11:22:33:44:55:66","name":"Test","conn":true,"ts_us":1797676083131333,"epoch":2,"flags":1,"hex":"D6BE898E400F665544332211020106050954657374ABCDEF","n":24}
```

Data channel frame on `ble-sniffer/testpc/frames/ble/conn/50655a21`:

```json
{"seq":7,"t":1797676089344,"d":20633647,"k":"ble","ch":12,"rssi":-61,"crc":1,"aa":"50655A21","pdu":"DATA","dir":"S->M","evt":1,"llid":2,"ll":"LL data (start/complete) 9 bytes","ts_us":1797676089344200,"epoch":2,"flags":7,"hex":"215A65500209070004001B2A000102010203","n":18}
```

XN297L frame on `ble-sniffer/testpc/frames/xn297l/c1c2c3c4c5`:

```json
{"seq":11,"t":1797676111792,"d":43081464,"k":"xn","ch":26,"rssi":-55,"crc":1,"addr":"C1C2C3C4C5","plen":4,"payload":"7DB7A7F0","ts_us":1797676111792141,"epoch":4,"flags":0,"hex":"26758828440208830277D7","n":11}
```

Raw frame on `ble-sniffer/testpc/frames/xn297l/_raw`:

```json
{"seq":13,"t":1797676112794,"d":44083841,"k":"xn","ch":26,"rssi":-66,"crc":1,"sync":"AAAAAA","raw":"0102030405060708","ts_us":1797676112794383,"epoch":5,"flags":0,"hex":"AAAAAA0102030405060708","n":11}
```

### marker

`ble-sniffer/testpc/marker`:

```json
{"seq":4,"k":"mark","t":1797676084081,"label":"before-cmd"}
```

### event

`ble-sniffer/testpc/event`:

```json
{"seq":5,"k":"conn","t":1797676089344,"ev":"new","aa":"50655A21","int_ms":30,"to_ms":2000,"lat":0,"hop":7,"chsel":2,"sca":5,"map":"FFFFFFFF1F"}
{"seq":8,"k":"conn","t":1797676089344,"ev":"drop","n":3}
```

Field meanings: [data-model.md](data-model.md#connection-event-frames).

## Filter, de-duplication and rate limiting

Frames take three gates in this order before they are published (markers, events, availability and status skip all
of them):

1. **Filter** `[mqtt.limits] filter`: the same object as the `filter` of `get_frames`, e.g. `{ crc_ok = true }` or
   `{ kind = "xn" }`. Frames that do not match are `suppressed`.
2. **De-duplication** `adv_dedupe_ms` (default 1000): a BLE advertising frame that is byte-identical to a previous
   one from the same advertiser (same address, address type and PDU bytes; the channel does not matter) within the
   window is `suppressed`. A beacon that repeats the same data on three channels every 100 ms therefore produces
   one message per second. `0` switches it off. Data channel frames and XN297L frames are never de-duplicated.
3. **Rate limit**: a token bucket per topic (`max_per_topic_per_s`, default 10, burst = rate) and one for all
   frame topics (`max_total_per_s`, default 100). Excess frames are `suppressed`. The buckets of the 2000 most
   recently used topics are kept.

The MQTT feed is for monitoring and triggers, not for lossless capture: use [MCP](mcp-tools.md) (`get_frames`,
`wait_for`) or [recordings](recording.md) for complete data. Real figures from a test with de-duplication off where
150 frames arrived within a second on one topic (`status.mqtt` of the MCP answer): `"published":10,"suppressed":140`
(the burst of 10 passed, the rest was rate limited).

Counters (MCP `status`, field `mqtt`):

| Counter | Counts |
|---|---|
| `published` | frame, marker and event messages handed to the MQTT client (status and availability are not counted) |
| `suppressed` | frames removed by the filter, the de-duplication or a rate limit |
| `dropped` | frames not even queued: the broker is not connected, or the queue (`queue_size`) is full |
| `connect_failures` | failed connection attempts since the last successful connect (0 when connected) |
| `last_error` | last connection problem (`cannot connect to host:port`, `connection refused: ...`, `connection lost: ...`) or `null` |

## Delivery guarantees and reconnects

- The capture thread only puts frames into a bounded queue; a dead or slow broker never slows capturing down.
- While the broker is **not connected** frames are dropped (not buffered); the connection is retried by paho with a
  delay from 1 s growing to 30 s. A failed attempt is logged as
  `WARNING MQTT cannot connect to <host>:<port> (...); retrying, N failed attempt(s) so far` (the first one at once,
  then at most once per minute), a refused login as `WARNING MQTT connect refused: ...`, a lost connection as
  `WARNING MQTT disconnected: ...` and the recovery as `INFO MQTT broker reachable again ...`.
  `status.mqtt` shows `connected`, `connect_failures` (since the last success) and `last_error`.
- After every (re)connect the bridge publishes `online` and the status again.
- **Last will**: the broker publishes `offline` (QoS 1, retained) on `availability` when the bridge disappears without
  an orderly shutdown (crash, `Stop-ScheduledTask`, network loss). An orderly stop publishes `offline` itself.
- Frames are QoS 0; markers and events QoS 1 (at least once, duplicates possible after a reconnect).

## Mosquitto in Home Assistant

The Mosquitto broker app (add-on) of Home Assistant is the intended broker. Settings, Apps, Mosquitto broker,
*Install*, *Start*; then the MQTT integration is offered under Settings, Devices & services.

1. **User**: the Mosquitto app authenticates against Home Assistant users. Create a dedicated user (Settings,
   People, Users tab, *Add user*, name `sniffer`, no administrator, local access only is enough). Use that name as
   `[mqtt] username` or `BLE_SNIFFER_MQTT_USER`, and its password in `BLE_SNIFFER_MQTT_PASSWORD`.
2. **Access control** (optional hardening): restrict the user to its own prefix. With a stand-alone Mosquitto
   this is an ACL file:

   ```
   user sniffer
   topic readwrite ble-sniffer/#
   ```

   In the Home Assistant Mosquitto app ACLs are configured through its *customize* option (see the app's
   documentation). The bridge needs write access to `<prefix>/<id>/#` only; it never subscribes.
3. **Ports**: 1883 plain (LAN), 8883 TLS if you configured certificates in the app (`tls = true`, `cafile` for a
   private CA).
4. Test: `mosquitto_sub` (below) or the MQTT integration's *Listen to a topic* dialog with `ble-sniffer/#`.

Several bridges on one broker: give each a different `id` (the host name is the default).

## Home Assistant examples

Not run against a live Home Assistant by the author of this document, but built from the verified topics and
fields. Put them into `configuration.yaml` (or the matching package file).

Availability and link state as sensors:

```yaml
mqtt:
  binary_sensor:
    - name: "Sniffer online"
      unique_id: ble_sniffer_testpc_online
      state_topic: "ble-sniffer/testpc/availability"
      payload_on: "online"
      payload_off: "offline"
      device_class: connectivity
  sensor:
    - name: "Sniffer link"
      unique_id: ble_sniffer_testpc_link
      state_topic: "ble-sniffer/testpc/status"
      value_template: "{{ value_json.link }}"
      availability_topic: "ble-sniffer/testpc/availability"
    - name: "Sniffer frames received"
      unique_id: ble_sniffer_testpc_frames
      state_topic: "ble-sniffer/testpc/status"
      value_template: "{{ value_json.counters.frames }}"
      state_class: total_increasing
      availability_topic: "ble-sniffer/testpc/availability"
    - name: "Sniffer frames per second"
      unique_id: ble_sniffer_testpc_rate
      state_topic: "ble-sniffer/testpc/status"
      value_template: "{{ value_json.counters.rx_rate_per_s }}"
      unit_of_measurement: "frames/s"
      availability_topic: "ble-sniffer/testpc/availability"
```

Automation: react to a frame of an XN297L remote (address `C1C2C3C4C5`, payload starting with `7D`):

```yaml
automation:
  - alias: "Remote pressed"
    trigger:
      - platform: mqtt
        topic: "ble-sniffer/testpc/frames/xn297l/c1c2c3c4c5"
    condition:
      - condition: template
        value_template: "{{ trigger.payload_json.crc == 1 and trigger.payload_json.payload.startswith('7D') }}"
    action:
      - service: notify.persistent_notification
        data:
          message: "Remote frame {{ trigger.payload_json.payload }} at {{ trigger.payload_json.rssi }} dBm"
```

Automation: notify when the bridge goes offline:

```yaml
automation:
  - alias: "Sniffer bridge offline"
    trigger:
      - platform: mqtt
        topic: "ble-sniffer/testpc/availability"
        payload: "offline"
    action:
      - service: notify.persistent_notification
        data:
          message: "ble-sniffer-bridge on the test PC is offline"
```

Because frame topics are not retained, an automation only sees frames that arrive while Home Assistant is
subscribed. Use the rate limits (or a `filter` such as `{ crc_ok = true }`) to keep the load on Home Assistant low;
for high rate captures use MCP and pcap files instead.

## Watching with mosquitto_sub

```
# everything of this bridge, with topic names
mosquitto_sub -h homeassistant.local -u sniffer -P "<password>" -t "ble-sniffer/testpc/#" -v

# only status and availability (retained: you get the last values at once)
mosquitto_sub -h homeassistant.local -u sniffer -P "<password>" -t "ble-sniffer/testpc/status" -t "ble-sniffer/testpc/availability" -v

# only the frames of one device, pretty printed (needs jq)
mosquitto_sub -h homeassistant.local -u sniffer -P "<password>" -t "ble-sniffer/testpc/frames/ble/112233445566" | jq .

# markers and connection events
mosquitto_sub -h homeassistant.local -u sniffer -P "<password>" -t "ble-sniffer/testpc/marker" -t "ble-sniffer/testpc/event" -v

# check the last will: stop the bridge hard and watch the retained topic
mosquitto_sub -h homeassistant.local -u sniffer -P "<password>" -t "ble-sniffer/testpc/availability" -v
```

On Windows the Mosquitto tools come with the Mosquitto installer (`mosquitto_sub.exe`); the arguments are the same.
