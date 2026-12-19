# MQTT

Enable with `[mqtt] enabled = true` (or `--mqtt-host`). `base = <prefix>/<id>`, default `ble-sniffer/<hostname>`.
Payloads are UTF-8 compact JSON.

| Topic | Payload | QoS / retain |
|---|---|---|
| `<base>/availability` | `online` / `offline` (last will = `offline`) | 1 / retained |
| `<base>/status` | `{"online":true,"version","fw","link","mode","running","port","follow","buffer":{"last_seq"},"counters":{...},"ts"}` on change and every `status_interval_s` | 1 / retained |
| `<base>/frames/ble/<mac>` | advertising frame of one advertiser; `<mac>` lower-case without colons (SCAN_REQ and CONNECT_IND are filed under the advertiser) | 0 / no |
| `<base>/frames/ble/conn/<aa>` | data channel frame of a followed connection, `<aa>` lower-case hex | 0 / no |
| `<base>/frames/ble/_other` | advertising channel packets that could not be parsed | 0 / no |
| `<base>/frames/xn297l/<address>` | XN297L frame, address lower-case hex in TX_ADDR order | 0 / no |
| `<base>/frames/xn297l/_raw` | raw captures and XN297L frames without a valid CRC | 0 / no |
| `<base>/marker` | `{"seq","t","label"}` | 1 / no |
| `<base>/event` | `{"seq","t","ev":"new"\|"upd"\|"lost"\|"drop",...}` | 1 / no |

Frame payloads have exactly the `full` shape of `get_frames` ([mcp-tools.md](mcp-tools.md)) with `hex` limited to 64
bytes, so one schema serves MCP and MQTT.

## Rate limiting

All in `[mqtt.limits]`: `filter` (publish only matching frames; recommended on a busy bench: `{ crc_ok = true }`),
`max_per_topic_per_s` (10), `max_total_per_s` (100), `adv_dedupe_ms` (1000: identical advertising frames of one
advertiser are published once per window; data channel and XN297L frames are never de-duplicated). Markers, events
and status are never limited. The engine hands frames to the publisher through a bounded queue
(`queue_size`); if the queue is full or the broker is disconnected frames are dropped and counted (`status.mqtt`
shows `published`, `suppressed`, `dropped`) - a dead broker never slows the capture. paho reconnects with 1 to 30 s
delay and the retained status is published again on reconnect. A clean shutdown publishes `offline` explicitly.

## Home Assistant examples

```yaml
mqtt:
  binary_sensor:
    - name: "Sniffer online"
      state_topic: "ble-sniffer/testpc/availability"
      payload_on: "online"
      payload_off: "offline"
  sensor:
    - name: "Sniffer frames"
      state_topic: "ble-sniffer/testpc/status"
      value_template: "{{ value_json.counters.frames }}"
      availability_topic: "ble-sniffer/testpc/availability"
    - name: "MKH4 last RSSI"
      state_topic: "ble-sniffer/testpc/frames/ble/112233445566"
      value_template: "{{ value_json.rssi }}"
      unit_of_measurement: "dBm"
```

Watch everything with `mosquitto_sub -h <broker> -t "ble-sniffer/#" -v`.
