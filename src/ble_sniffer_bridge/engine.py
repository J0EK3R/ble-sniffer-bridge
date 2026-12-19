"""
Engine: the heart of the bridge. Owns the dongle link, decoder, ring buffer and device registry.

Data flow (threads)::

    serial reader thread --on_line--> decode --> [lock] buffer + devices + counters + notify [unlock]
                                                     |--> subscribers (MQTT queue, non-blocking)
    MCP HTTP threads  --> configure / start / stop / follow / mark / wait_for / get_frames / ...
    supervisor thread --on_connect--> re-apply the desired configuration

Two locks keep it deadlock free: ``_lock`` (with its condition ``cond``) guards the data the
reader writes and the tools read - it is held only for short, non-blocking sections; ``_ctl``
serialises *control* operations (anything that talks to the dongle and may block up to the
command timeout). The reader thread never takes ``_ctl``.

The engine remembers the **desired state** (configuration + running). While the dongle is absent
or released the tools only store it (``pending``) and it is applied on (re)connect - the
firmware forgets everything whenever a host re-opens the port.
"""

import logging
import threading
import time
from collections import deque

from . import sniffer_config as sc
from .decoder import Decoder
from .devices import DeviceRegistry
from .filters import compile_filter
from .model import KIND_BLE, KIND_CONN, KIND_MARK, KIND_XN, Frame
from .pcapwriter import FORMAT_PCAPNG, Recorder, export_frames
from .ringbuffer import FrameBuffer
from .serial_link import STATE_CONNECTED, DongleError, DongleLink, LinkDownError

log = logging.getLogger(__name__)

DIAG_LINES = 20                     # unknown lines kept for ``status``
RATE_WINDOW_US = 1_000_000


class Engine:
    """Capture engine; see the module docstring."""

    def __init__(self, opener, port_selector, buffer_frames: int = 20000, clock_us=None,
                 retry_initial_s: float = 2.0, retry_max_s: float = 10.0, record_dir: str = "recordings"):
        self._clock_us = clock_us or (lambda: time.time_ns() // 1000)
        self._lock = threading.RLock()
        self.cond = threading.Condition(self._lock)
        self._ctl = threading.RLock()
        self.decoder = Decoder()
        self.buffer = FrameBuffer(buffer_frames)
        self.devices = DeviceRegistry()
        self.subscribers = []                   # objects with offer(frame)
        self.recorder = Recorder(record_dir)
        self.sinks = [self.recorder]            # objects with write(frame), called under the lock
        self.link = DongleLink(opener, port_selector, self._on_line, self._on_state, self._on_connect,
                               retry_initial_s, retry_max_s, self._clock_us)
        # desired state
        self.config = sc.SnifferConfig()
        self.want_running = False
        self._dirty = True                      # dongle does not hold ``config`` yet
        self._running = False                   # the dongle is capturing
        self._gen = 0
        self._follow_floor = 0                  # conn events up to this seq belong to an older follow target
        self._connect_applies = 0               # completed on-connect applies (readiness signal)
        self.last_error = None
        # statistics
        self._started = time.time()
        self.counters = {"frames": 0, "ble": 0, "xn": 0, "crc_bad": 0, "dongle_dropped": 0, "unknown_lines": 0}
        self._diag = deque(maxlen=DIAG_LINES)
        self._rate = deque()

    # ------------------------------------------------------------ lifecycle

    def open(self) -> None:
        """Start the link supervisor (the dongle may be absent)."""
        self.link.start()

    def close(self) -> None:
        """Finish a running recording, stop the dongle and release the port."""
        if self.recorder.active:
            self.recorder.stop()
        self.link.close()

    # ------------------------------------------------------- reader thread

    def _on_line(self, line: str, rx_us: int) -> None:
        """Decode one data line and publish its frames (reader thread, must never block)."""
        frames = self.decoder.decode_line(line, rx_us)
        if frames is None:
            with self._lock:
                self.counters["unknown_lines"] += 1
                self._diag.append(line[:200])
            return
        for frame in frames:
            self._ingest(frame)

    def _ingest(self, frame: Frame) -> None:
        """Store a frame, update statistics, wake waiters and feed the subscribers."""
        with self.cond:
            self.buffer.append(frame)
            self.devices.update(frame)
            self._count(frame)
            for sink in self.sinks:
                sink.write(frame)
            self.cond.notify_all()
        for subscriber in self.subscribers:
            subscriber.offer(frame)

    def _count(self, frame: Frame) -> None:
        """Update counters and the 1 s receive rate window (lock held)."""
        if frame.kind in (KIND_BLE, KIND_XN):
            self.counters["frames"] += 1
            self.counters[frame.kind] += 1
            if not frame.crc_ok:
                self.counters["crc_bad"] += 1
            self._rate.append(frame.ts_us)
        elif frame.kind == KIND_CONN and frame.info.get("ev") == "drop":
            self.counters["dongle_dropped"] += frame.info["n"]

    def _on_state(self, state: str) -> None:
        """Link state changed: wake ``wait_for`` callers so they notice."""
        if state != STATE_CONNECTED:
            with self._lock:
                self._running = False
                self._dirty = True
        with self.cond:
            self.cond.notify_all()

    # ------------------------------------------------------------ control

    def _on_connect(self) -> None:
        """The link is up (supervisor thread): push the desired configuration into the dongle."""
        with self._ctl:
            self._dirty = True
            try:
                self._apply()
            finally:
                self._connect_applies += 1      # handshake attempt over, whatever its outcome

    def _command(self, cmd: str, firmware_text: str | None = None) -> None:
        """Send one command; a rejection becomes a clear firmware message when ``firmware_text`` is given."""
        try:
            self.link.command(cmd)
        except DongleError as exc:
            if firmware_text and not isinstance(exc, LinkDownError):
                raise sc.ConfigError(firmware_text) from exc
            raise

    def _apply(self) -> None:
        """Send the complete configuration (and ``start`` if wanted). ``_ctl`` must be held."""
        config = self.config
        self.last_error = None
        try:
            self.link.command("stop")
            self._gen += 1
            # every older frame was decoded before the 'stop' answer: switch the decoder now
            self.decoder.set_context(sc.decode_context(config, self._gen))
            for cmd in sc.build_commands(config):
                text = None
                if cmd == "mode ble":
                    text = sc.FIRMWARE_TOO_OLD
                elif cmd.startswith("bfollow"):
                    text = sc.FIRMWARE_NO_FOLLOW
                self._command(cmd, text)
            self._dirty = False
            self._running = False
            if self.want_running:
                self.decoder.reset_timebase()
                self.link.command("start")
                self._running = True
        except (DongleError, TimeoutError, sc.ConfigError) as exc:
            self.last_error = str(exc)
            raise

    @property
    def settled(self) -> bool:
        """True once the dongle is connected and the on-connect apply has finished (successfully or not)."""
        # taking ``_ctl`` waits for a running apply, so the answer never describes a half-sent handshake
        with self._ctl:
            return self._connected() and self._connect_applies > 0

    def _connected(self) -> bool:
        """True if commands can be sent right now."""
        return self.link.state == STATE_CONNECTED

    def _result(self, applied: bool) -> dict:
        """Common answer of the control tools."""
        return {"config": sc.effective(self.config), "applied": applied, "pending": not applied,
                "running": self._running, "want_running": self.want_running}

    def configure(self, updates: dict, start: bool | None = None) -> dict:
        """Merge ``updates`` into the configuration and apply it (``start`` overrides running)."""
        with self._ctl:
            new_config = sc.merge(self.config, updates)     # raises ConfigError before anything changes
            stopped = None
            if self.recorder.active and new_config.mode != self.config.mode:
                stopped = self.recorder.stop()              # a file holds one link type only
            if (new_config.follow, new_config.mode) != (self.config.follow, self.config.mode):
                self._reset_follow_state()
            self.config = new_config
            if start is not None:
                self.want_running = start
            self._dirty = True
            result = self._result(False)
            if self._connected():
                self._apply()
                result = self._result(True)
            if stopped is not None:
                result["recording_stopped"] = stopped
            return result

    def start(self) -> dict:
        """Start capturing (applies the configuration first if the dongle does not hold it yet)."""
        with self._ctl:
            self.want_running = True
            if not self._connected():
                return self._result(False)
            if self._dirty:
                self._apply()
            else:
                self.decoder.reset_timebase()
                self.link.command("start")
                self._running = True
            return self._result(True)

    def stop(self) -> dict:
        """Stop capturing (the buffer stays)."""
        with self._ctl:
            self.want_running = False
            if not self._connected():
                return self._result(False)
            self.link.command("stop")
            self._running = False
            return self._result(True)

    def follow_device(self, address: str, addr_type=None) -> dict:
        """Follow one BLE device (``address`` may be 'off'); only valid in BLE mode."""
        with self._ctl:
            if self.config.mode != sc.MODE_BLE:
                raise sc.ConfigError("'follow_device' is only valid in mode ble")
            text = "off" if str(address).lower() in ("off", "", "all") else str(address)
            if addr_type is not None and text != "off":
                text = f"{text},{addr_type}"
            self.config = sc.merge(self.config, {"follow": text})
            self._reset_follow_state()
            if not self._connected():
                self._dirty = True
                return {"follow": self.config.follow, "applied": False, "pending": True}
            if self._dirty:
                self._apply()
            else:
                self._command("bfollow " + self.config.follow, sc.FIRMWARE_NO_FOLLOW)
            return {"follow": self.config.follow, "applied": True, "pending": False}

    def _reset_follow_state(self) -> None:
        """Forget connection events seen so far: they described a previous follow target or mode."""
        with self._lock:
            self._follow_floor = self.buffer.last_seq

    def disconnect(self) -> None:
        """Release the serial port (for Wireshark); no automatic reconnect."""
        self.link.release()

    def connect(self) -> None:
        """Take the serial port again."""
        self.link.reacquire()

    # --------------------------------------------------------------- data

    def now_us(self) -> int:
        """Host clock in UTC epoch microseconds."""
        return self._clock_us()

    def mark(self, label: str) -> Frame:
        """Insert a marker frame (host clock) into the stream."""
        frame = self.decoder.host_frame(KIND_MARK, self._clock_us())
        frame.label = label
        self._ingest(frame)
        return frame

    def last_seq(self) -> int:
        """Sequence number of the newest frame."""
        with self._lock:
            return self.buffer.last_seq

    def get_frames(self, since: int = 0, limit: int = 50, spec: dict | None = None, order: str = "asc") -> dict:
        """Frames after ``since`` matching the filter. ``next_seq`` is the ``since`` for the next call."""
        flt = compile_filter(spec)
        with self._lock:
            frames = self.buffer.since(since)
            last_seq, oldest_seq = self.buffer.last_seq, self.buffer.oldest_seq
            gap = self.buffer.has_gap(since)
        matches = [f for f in frames if flt.match(f)]
        if order == "desc":
            chosen, next_seq = matches[-limit:][::-1], last_seq
        else:
            chosen = matches[:limit]
            next_seq = chosen[-1].seq if len(matches) > limit else last_seq
        return {"frames": chosen, "next_seq": next_seq, "last_seq": last_seq, "oldest_seq": oldest_seq,
                "gap": gap, "total_matches": len(matches)}

    def wait_for(self, spec: dict | None, since: int | None = None, timeout_s: float = 10.0, count: int = 1) -> dict:
        """Block until ``count`` frames matching the filter exist after ``since`` (default: now).

        Race free: pass the ``seq`` taken *before* sending the stimulus as ``since``.
        """
        flt = compile_filter(spec)
        started = time.monotonic()
        deadline = started + timeout_s
        matches, link_down = [], False
        with self.cond:
            cursor = self.buffer.last_seq if since is None else since
            while True:
                for frame in self.buffer.since(cursor):
                    cursor = frame.seq
                    if flt.match(frame):
                        matches.append(frame)
                if len(matches) >= count:
                    break
                remaining = deadline - time.monotonic()
                if not self._connected():
                    link_down = True
                    break
                if remaining <= 0:
                    break
                self.cond.wait(min(remaining, 0.5))
            last_seq = self.buffer.last_seq
        matched = len(matches) >= count
        chosen = matches[:count] if matched else matches
        result = {"matched": matched, "timed_out": not matched and not link_down,
                  "waited_ms": int((time.monotonic() - started) * 1000), "frames": chosen,
                  "next_seq": chosen[-1].seq if matched else last_seq, "last_seq": last_seq}
        if link_down and not matched:
            result["link"] = self.link.state
        return result

    def record_start(self, name: str, fmt: str = FORMAT_PCAPNG) -> dict:
        """Start a live recording of the current mode's packets into the record directory."""
        return self.recorder.start(name, KIND_BLE if self.config.mode == sc.MODE_BLE else KIND_XN, fmt)

    def record_stop(self) -> dict:
        """Finish the live recording."""
        return self.recorder.stop()

    def save_pcap(self, name: str, since: int = 0, until: int | None = None, spec: dict | None = None,
                  limit: int = 20000, fmt: str = FORMAT_PCAPNG) -> dict:
        """Export frames still in the ring buffer (retroactive recording); markers become comments."""
        flt = compile_filter(spec)
        with self._lock:
            frames = self.buffer.since(since)
        frames = [f for f in frames if (until is None or f.seq <= until) and (f.kind == KIND_MARK or flt.match(f))]
        return export_frames(self.recorder.directory, name, frames[:limit], fmt)

    def clear_buffer(self, devices: bool = True) -> dict:
        """Empty the ring buffer (and the device table); sequence numbers continue."""
        with self._lock:
            cleared = len(self.buffer)
            self.buffer.clear()
            if devices:
                self.devices.clear()
            return {"cleared": cleared, "last_seq": self.buffer.last_seq}

    def list_devices(self, **query) -> dict:
        """Devices seen so far (see :meth:`DeviceRegistry.query`)."""
        with self._lock:
            devices, total = self.devices.query(now_ms=self._clock_us() // 1000, **query)
        return {"devices": devices, "total": total}

    def status(self) -> dict:
        """Snapshot of the engine for the ``status`` tool and the MQTT status topic."""
        now_us = self._clock_us()
        with self._lock:
            while self._rate and now_us - self._rate[0] > RATE_WINDOW_US:
                self._rate.popleft()
            counters = dict(self.counters, reconnects=self.link.reconnects, rx_rate_per_s=len(self._rate))
            buffer = {"count": len(self.buffer), "capacity": self.buffer.capacity,
                      "oldest_seq": self.buffer.oldest_seq, "last_seq": self.buffer.last_seq}
            diag = list(self._diag)
        return {"fw": self.link.fw_version, "fw_ok": self.link.fw_ok, "port": self.link.port,
                "link": self.link.state, "mode": self.config.mode, "running": self._running,
                "want_running": self.want_running, "config": sc.effective(self.config),
                "recording": self.recorder.status(), "follow": self._follow_status(), "buffer": buffer,
                "counters": counters,
                "last_error": self.last_error or self.link.last_error, "uptime_s": int(time.time() - self._started),
                "now_ms": now_us // 1000, "diag": diag}

    def _follow_status(self) -> dict:
        """Followed device and the state of its connection (from the last 'conn' frame).

        Never connected while following is off or the mode is not BLE, and only events newer than
        the last follow / mode change count (older ones describe a previous target).
        """
        following = self.config.follow != "off" and self.config.mode == sc.MODE_BLE
        follow = {"addr": self.config.follow if following else None, "connected": False}
        if not following:
            return follow
        with self._lock:
            for frame in reversed(self.buffer.latest(2000)):
                if frame.seq <= self._follow_floor:
                    break
                if frame.kind == KIND_CONN and frame.info.get("ev") in ("new", "upd", "lost"):
                    follow["connected"] = frame.info["ev"] != "lost"
                    if follow["connected"]:
                        follow.update({k: v for k, v in frame.info.items() if k in ("aa", "int_ms")})
                    break
        return follow
