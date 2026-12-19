# Using the bridge from Claude Code and test scripts

Contents: [Register](#register-the-mcp-server) | [Prompts that work](#how-to-talk-to-it) |
[Time correlation](#time-correlation) | [Race free pattern](#the-race-free-test-pattern) |
[Recipes](#recipes) | [Example session](#example-session) | [Test scripts](#test-scripts-without-claude) |
[Limits](#limits-of-the-dongle)

## Register the MCP server

On the machine that runs Claude Code (this can be the test PC itself or another machine in the LAN, see
[install.md](install.md#10-access-from-another-machine)):

```
claude mcp add --transport http ble-sniffer http://127.0.0.1:8765/mcp --header "Authorization: Bearer <token>"
claude mcp list
```

Replace `127.0.0.1` with the name or address of the test PC when Claude runs elsewhere. The scope option decides who
sees the entry: `--scope local` (default, this project and you), `--scope project` (written to `.mcp.json`, shared in
the repository), `--scope user` (all your projects). A shared `.mcp.json` should not contain the token itself;
Claude Code expands environment variables in it:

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

Set `BLE_SNIFFER_MCP_TOKEN` in the environment of the machine that runs Claude Code. Inside Claude Code the command
`/mcp` shows the connection state and the 16 tools (`mcp__ble-sniffer__status`, `mcp__ble-sniffer__wait_for`, ...).
The server is stateless: it can be restarted at any time without re-registering, a tool call simply fails while it is
down. Remove the entry with `claude mcp remove ble-sniffer`.

If the connection fails see [troubleshooting.md](troubleshooting.md#claude-code-cannot-connect-401-timeout).

## How to talk to it

Claude sees the tool descriptions and the server instructions, so plain requests work:

- "Check the sniffer status and tell me whether the dongle is capturing."
- "List the BLE devices around, strongest first."
- "Switch the sniffer to XN297L promiscuous mode on channels 2, 26 and 80 and tell me which addresses transmit."
- "Mark the stream, send the stop command to the hub with the BC2 tools, then check that the hub reacted within
  3 seconds (BLE write seen on the air). Save a pcap if not."

Tell Claude the device address or name, the expected frame (pattern with `??` wildcards) and the time limit; it
translates this into a filter and a `wait_for`. Large dumps cost tokens: ask for filters, `detail: compact` or `hex`
and a small `hex_bytes` instead of "all frames".

## Time correlation

Frames carry UTC epoch milliseconds (`t`, host clock) and device microseconds (`d`). Keep the test PC and every
machine that records events you want to compare (the PC running the system under test, Home Assistant, ...) on NTP:
`w32tm /query /status` and `w32tm /resync` on Windows. The accuracy is described in
[data-model.md](data-model.md#timestamps): absolute time a few milliseconds, spacing of frames exact to
microseconds within one `epoch`.

The robust method does not depend on clocks at all: `mark` right before the stimulus and `wait_for(..., since=<mark
seq>)`.

## The race free test pattern

A naive test sends the command and then asks "is there a frame?" - the answer may have arrived before the question
or belong to an earlier command. Use the buffer position instead:

1. `mark {"label":"before-cmd"}` (or read `status.buffer.last_seq`) - the answer contains `seq`, say 412.
2. Send the stimulus (BC2 MCP command, button press, ...).
3. `wait_for {"filter":{...},"since":412,"timeout_s":3}`. Every frame after seq 412 is considered, including those
   that arrived between step 1 and step 3. The call returns as soon as enough matches exist.
4. Check `matched`. If it is `false` and `timed_out` is `true` the frame did not appear; if `link` is present the
   dongle was not connected.

## Recipes

### Command goes out, device answers (BC2 bench with the BC2 MCP server)

1. `status`: `link` is `connected`, `running` is `true`.
2. `mark {"label":"before-cmd"}`: answer `{"seq":412,...}`.
3. BC2 MCP: send the command to the hub.
4. Was the frame on air? `wait_for {"filter":{"address":"C1C2C3C4C5","hex":"7D??A7"},"since":412,"timeout_s":3}`
   (XN297L), or for a BLE device `{"filter":{"mac":"11:22:33:44:55:66","pdu":"ADV_IND"},...}`.
5. Did the device answer? `wait_for {"filter":{"mac":"11:22:33:44:55:66","pdu":"SCAN_RSP"},"since":412,"timeout_s":3}`.
6. The whole trace between the mark and now: `get_frames {"since":412,"detail":"full"}`.
7. On failure keep the evidence: `save_pcap {"name":"failed-case","since":412,"filter":{"kind":"ble"}}`. The marker
   becomes the comment of the first packet after it.

### What is on the air?

```
configure {"mode":"ble","dwell_ms":200,"start":true}
list_devices {"sort":"rssi","limit":10}
get_frames {"filter":{"name":"Test"},"limit":20}
```

### Follow a connection (BLE)

```
follow_device {"address":"11:22:33:44:55:66","type":1}
wait_for {"filter":{"kind":"conn"},"timeout_s":30}            the dongle reported the CONNECT_IND (ev "new")
get_frames {"filter":{"pdu":"DATA"},"limit":20,"detail":"full"}
wait_for {"filter":{"pdu":"DATA","dir":"M->S","hex":"1B??"},"since":<seq>,"timeout_s":5}
follow_device {"address":"off"}
```

The device must start its connection **after** `follow_device`: the dongle only catches the `CONNECT_IND`. A
`conn` frame has `ev` `new`, `upd` or `lost`; select on it with `{"kind":"conn","where":{"ev":"new"}}` (the
`wait_for` above then returns only the connect, not later parameter updates).

### 2.4 GHz protocol hunting (XN297L)

```
configure {"mode":"xn297l","sync_mode":"promiscuous","channels":"2,26,80","xn_dwell_ms":0,"start":true}
list_devices {"kind":"xn"}
configure {"sync_mode":"address","address":"C1C2C3C4C5","payload_length":4,"channels":"26"}
configure {"sync_mode":"raw","sync":"AAAAAA","raw_length":64,"channels":"0-83","xn_dwell_ms":50}
```

Note `xn_dwell_ms`, not `dwell_ms`, in XN297L mode. In promiscuous mode the dongle finds transmitters by noise-level
sync matches: first get the address and channel with `list_devices`, then switch to `address` mode on that channel
for a reliable capture.

### Count frames per second (is the device still transmitting?)

`status` shows `counters.rx_rate_per_s`; `list_devices {"seen_within_s":2}` lists what was heard in the last two
seconds.

### Correlate with MQTT / Home Assistant

The same markers appear on `<base>/marker` and frames on the frame topics ([mqtt.md](mqtt.md)); the `seq` and `t`
values are identical in MCP and MQTT payloads, so an event seen in Home Assistant can be found in the buffer with
`get_frames {"since":<seq>}`.

## Example session

Real answers of the bridge running against the simulated dongle, assembled from several runs (what Claude sends and gets back; `...` = trimmed):

```
> status
{"fw":"2.1.0","link":"connected","mode":"ble","running":true,...,"buffer":{"count":3,"capacity":20000,"oldest_seq":1,"last_seq":3},...}

> mark {"label":"before-cmd"}
{"seq":4,"t_ms":1797676084081}

  ... Claude now sends the command to the device with the BC2 MCP tool; the device connects and talks ...

> wait_for {"filter":{"pdu":"DATA","dir":"S->M"},"since":4,"timeout_s":3,"detail":"compact"}
{"matched":true,"timed_out":false,"waited_ms":0,"next_seq":7,"last_seq":9,
 "frames":[{"seq":7,"t":1797676089344,"d":20633647,"k":"ble","ch":12,"rssi":-61,"crc":1,"aa":"50655A21","pdu":"DATA","dir":"S->M","evt":1,"ll":"LL data (start/complete) 9 bytes","hex":"215A65500209070004001B2A000102010203","n":18}],
 "count":1,"truncated":false}

> save_pcap {"name":"case-17","since":4,"filter":{"kind":"ble"}}
{"path":"C:\\ble-sniffer\\recordings\\case-17-20261219T102822123.pcapng","file":"case-17-20261219T102822123.pcapng","frames":3,"bytes":300,"duration_s":0.0,"marks":[]}
```

(The `save_pcap` answer of the run had a Linux path, and `since` 4 excludes the marker itself, hence `marks` is empty;
with `since` 3 the marker would be listed and become the comment of the first packet.)

## Test scripts without Claude

The MCP endpoint is plain JSON-RPC over HTTP, so any test script can use it. A minimal Python client (standard
library only, checked against the bridge):

```python
"""Minimal client for the ble-sniffer-bridge MCP endpoint (standard library only)."""
import json
import os
import urllib.request

URL = os.environ.get("BLE_SNIFFER_URL", "http://127.0.0.1:8765/mcp")
TOKEN = os.environ["BLE_SNIFFER_MCP_TOKEN"]


def call(tool: str, **arguments):
    """Call one tool and return its answer as a dict; raises RuntimeError for tool errors."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": arguments}}).encode()
    request = urllib.request.Request(URL, body, {"Authorization": f"Bearer {TOKEN}",
                                                 "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=150) as response:   # wait_for may block up to 120 s
        result = json.load(response)["result"]
    answer = json.loads(result["content"][0]["text"])
    if result["isError"]:
        raise RuntimeError(answer["error"])
    return answer


# race free assert: remember the position, send the stimulus, wait for the reaction
since = call("status")["buffer"]["last_seq"]
# ... send the command to the device under test here ...
answer = call("wait_for", filter={"name": "Test", "channel": 38}, since=since, timeout_s=5)
assert answer["matched"], "device did not answer"
print(answer["frames"][0]["adv"])
```

With `curl` the same call is shown in [mcp-tools.md](mcp-tools.md#transport-and-protocol). MQTT subscribers
(`paho-mqtt`, `mosquitto_sub`) see the same data on the topics of [mqtt.md](mqtt.md).

## Limits of the dongle

- The dongle has **one radio**: it hops over the configured channels (`dwell_ms`) and misses frames that appear on
  another channel while it listens elsewhere. Watch `counters.dongle_dropped`, the `gap` flag of data frames and
  `conn` events with `ev: "drop"`. For a single known advertising channel use `adv_channels: "37"` and `dwell_ms: 0`.
- It cannot decrypt: encrypted connections show their metadata (direction, length, LL opcode) only.
- BLE **connection following** is covered by unit tests and a simulation; it has not been verified on real hardware by
  the author of this repository. Treat it as experimental until you have seen a real connection in a capture.
- Following needs the `CONNECT_IND`: start the connection after `follow_device`.
- Wireshark live capture and the bridge cannot share the COM port; use `disconnect` / `connect` or record files
  ([recording.md](recording.md)).
- The bridge cannot transmit; it is a receiver only.
