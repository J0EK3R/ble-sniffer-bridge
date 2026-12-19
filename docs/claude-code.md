# Using the bridge from Claude Code and test scripts

## Register the MCP server

```
claude mcp add --transport http ble-sniffer http://127.0.0.1:8765/mcp --header "Authorization: Bearer <token>"
```

or in a project `.mcp.json` (keep the token in an environment variable, not in the file):

```json
{
  "mcpServers": {
    "ble-sniffer": {
      "type": "http",
      "url": "http://testpc.local:8765/mcp",
      "headers": { "Authorization": "Bearer ${BLE_SNIFFER_MCP_TOKEN}" }
    }
  }
}
```

The server is stateless; it can be restarted any time without re-registering.

## Time correlation

Frames carry UTC epoch milliseconds (`t`). Keep the test PC and the machine running the system under test on NTP
(`w32tm /query /status`, `w32tm /resync`). Accuracy: the *absolute* time of a frame is the host arrival time of the
first packet plus the exact device clock spacing, so it is good to a few milliseconds (USB latency, PC clock); the
*relative* spacing of frames (`d`, unwrapped device microseconds) is exact to microseconds within one `epoch`
(see `get_frames detail=full`; the epoch counter increments when the device clock is re-anchored after a restart
or a drift of more than 2 s). The device clock wraps after 71 minutes; the bridge unwraps it.

The robust method does not depend on clocks at all: `mark` right before the stimulus and `wait_for(..., since=<mark seq>)`.

## Recipe: command goes out, device answers (MKH4.0 bench with the BC2 MCP server)

1. `status` - check `link: connected`, `running: true`; note `buffer.last_seq`.
2. `mark {"label":"before-cmd"}` - answer `{"seq":412,...}`.
3. BC2 MCP: send the command to the hub.
4. `wait_for {"filter":{"address":"C1C2C3C4C5","hex":"7D??A7"},"since":412,"timeout_s":3}` - was the frame on air?
5. `wait_for {"filter":{"mac":"11:22:33:44:55:66","pdu":"SCAN_RSP"},"since":412,"timeout_s":3}` - did the device answer?
6. `get_frames {"since":412,"detail":"full"}` for the complete trace between the mark and now.

If a test fails, `save_pcap {"name":"failed-case","since":412}` keeps the evidence as a pcapng file with the marker as
packet comment for Wireshark.

## Recipe: what is on the air?

```
configure {"mode":"ble","dwell_ms":200,"start":true}
list_devices {"sort":"rssi","limit":10}
follow_device {"address":"11:22:33:44:55:66"}
wait_for {"filter":{"kind":"conn","where":{"ev":"new"}},"timeout_s":30}
get_frames {"filter":{"pdu":"DATA"},"limit":20,"detail":"full"}
```

2.4 GHz protocol hunting with the XN297L backend:

```
configure {"mode":"xn297l","sync_mode":"promiscuous","channels":"2,26,80","dwell_ms":0,"start":true}
configure {"sync_mode":"raw","sync":"AAAAAA","raw_length":64,"channels":"0-83","xn_dwell_ms":50}
```

## Things to know

- The dongle has one radio: it hops channels and misses frames that appear on another channel (see `counters`,
  `dongle_dropped`, `gap` flags of data frames). It cannot follow encrypted payloads, only their metadata.
- Connection following is covered by unit tests and a simulation only; treat it as experimental until verified
  on hardware.
- Wireshark live capture and the bridge cannot share the COM port; use `disconnect` / `connect` or record files.
- Large dumps cost tokens: prefer filters, `detail: compact` and a small `hex_bytes`.
