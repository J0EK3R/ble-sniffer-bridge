# Architecture

```
 serial reader thread ----> Decoder ----> [engine lock] FrameBuffer + DeviceRegistry + counters + Recorder
        ^                    (timebase,        |  notify condition --> wait_for callers
        | lines, OK/E        BLE / XN297L)     +--> MqttPublisher.offer() --> bounded queue --> publisher thread --> paho
 DongleLink  <---- commands ---- Engine <---- MCP HTTP threads (one per connection) <--- Claude
        ^
 supervisor thread: open, handshake, on_connect -> Engine re-applies the desired configuration, reconnect loop
```

## Modules

| Module | Role |
|---|---|
| `serial_link.py` | `DongleLink`: reader thread, command/answer matching (`OK` / `E ...`, one command in flight, 2 s timeout), supervisor with reconnect |
| `protocol.py`, `decoder.py` | line parsers; line -> `Frame`; per-generation decode context; timebase |
| `xn297l.py`, `ble_pdu.py`, `ble_phdr.py` | copied helpers, see [origin.md](origin.md) |
| `sniffer_config.py` | validation, partial merge and firmware command sequences of both modes |
| `ringbuffer.py`, `filters.py`, `devices.py` | storage, query language, per-device statistics |
| `engine.py` | owns all of the above, desired state, `wait_for`, status |
| `pcapwriter.py` | pcapng / pcap writers, live `Recorder`, ring buffer export |
| `tools.py`, `mcp_server.py` | MCP tools (schemas, validation, size cap) and the HTTP / JSON-RPC server |
| `mqtt_publisher.py` | topic / payload builders, token buckets, de-duplication, paho thread |
| `config.py`, `app.py`, `cli.py` | settings, wiring, command line |

## Threads and locks

- The **reader thread** is the only producer: it decodes a line and appends frames under the engine lock `_lock`
  (guarding buffer, devices, counters), notifies the condition `cond`, and offers frames to subscribers without
  blocking. It never waits for MCP or MQTT.
- MCP tools run in their own HTTP threads. `wait_for` waits on `cond`. Control operations (configure, start, stop,
  follow) serialise on a second lock `_ctl` because they talk to the dongle and may block up to the command timeout;
  the reader never takes `_ctl`.
- The **supervisor thread** opens the port, performs the handshake and calls the engine's connect hook.

## Desired state

The engine remembers the configuration and whether capturing is wanted. The firmware forgets everything when a host
opens the port (it starts in XN297L mode), so on every (re)connect the engine sends `stop`, the mode and all
options, and `start`. While the dongle is absent or released the tools only store the new state
(`applied:false, pending:true`).

## Decode context and timebase

Frames carry the configuration generation they were decoded with. The engine switches the decoder context right
after the dongle acknowledged `stop`: every older frame was decoded before that answer and none can arrive before
`start`. Device time is a 32 bit microsecond counter that wraps every 71.6 minutes; the unwrapper keeps it
monotonic and the first packet anchors it to the host clock (re-anchored on `start`, reconnect, or when the mapping
drifts more than 2 s from the arrival time; each re-anchor increments `epoch`).

## Ring buffer

`FrameBuffer` stores up to `buffer_frames` frames in a deque; `seq` is assigned on append, starts at 1 and never
resets, so `since` queries stay valid and overwritten ranges are detected (`gap`). `clear_buffer` keeps numbering.

## Why an own MCP implementation

The official SDK pulls in an async web stack that complicates the threaded serial engine and offline tests. The
subset needed (initialize, ping, tools/list, tools/call over `POST /mcp` with JSON replies) is small and fully
covered by tests over a real socket.
