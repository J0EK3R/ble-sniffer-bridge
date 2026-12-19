"""
Simulated sniffer dongle for tests: implements the pyserial duck type and the firmware's text protocol.

``FakeDongle`` is the "device": it survives unplug / replug and keeps the list of received commands
(``sent``). ``FakeDongle.open(port)`` is the ``opener`` handed to the DongleLink; every successful
open creates a fresh serial session whose mode is reset to ``xn297l`` like the real firmware does
when a host opens the port.

Lines flow in stream order through one queue, so ``OK`` answers and emitted packets keep their
relative order exactly as on the real USB port.
"""

import queue
import threading

import serial
from xn_reference import reference_frame

from ble_sniffer_bridge import xn297l


class _Session:
    """One open serial connection (what ``DongleLink`` talks to)."""

    def __init__(self, dongle):
        self.dongle = dongle
        self.lines = queue.Queue()
        self.closed = False

    def _check(self):
        if self.closed or not self.dongle.plugged:
            raise serial.SerialException("device disconnected")

    def readline(self) -> bytes:
        """Next line or ``b''`` after 50 ms (like a port with a read timeout)."""
        self._check()
        try:
            line = self.lines.get(timeout=0.05)
        except queue.Empty:
            return b""
        self._check()
        return (line + "\n").encode("ascii")

    def write(self, data: bytes) -> int:
        self._check()
        for line in data.decode("ascii").splitlines():
            self.dongle.handle(self, line.strip())
        return len(data)

    def flush(self) -> None:
        self._check()

    def close(self) -> None:
        self.closed = True


class FakeDongle:
    """The simulated device."""

    def __init__(self, version: str = "2.1.0"):
        self.version = version
        self.plugged = True
        self.sent = []                  # every command line received, in order
        self.silent = False             # True: never answer (tests the command timeout)
        self.mode = "xn297l"
        self.running = False
        self.follow = "off"
        self.opens = 0
        self.session = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ test API

    def open(self, port: str):
        """``opener`` for the DongleLink: new session, firmware state reset like on a real port open."""
        if not self.plugged:
            raise serial.SerialException(f"could not open port {port}: not found")
        self.opens += 1
        self.mode, self.running = "xn297l", False
        self.session = _Session(self)
        return self.session

    def emit(self, line: str) -> None:
        """Put a raw line into the stream."""
        with self._lock:
            if self.session is not None:
                self.session.lines.put(line)

    def emit_ble(self, t_us, ch, rssi, flags, evt, hexdata, phy=1) -> None:
        """Emit a 'B' line (``flags`` int, ``hexdata`` as the firmware prints it)."""
        self.emit(f"B {t_us} {ch} {rssi} {phy} {flags:02X} {evt} {hexdata}")

    def emit_xn(self, t_us, ch, rssi, addr: bytes, payload: bytes, promiscuous=True) -> None:
        """Emit a 'P' line with a correctly scrambled XN297L frame."""
        frame = reference_frame(addr, payload)
        self.emit(f"P {t_us} {ch} {rssi} {(frame if promiscuous else frame[3:]).hex().upper()}")

    def unplug(self) -> None:
        """Remove the dongle: reads and writes raise ``SerialException``, opening fails."""
        self.plugged = False

    def replug(self) -> None:
        """Plug the dongle in again (the link reconnects by itself)."""
        self.plugged = True

    # ------------------------------------------------------------ firmware

    def handle(self, session: _Session, line: str) -> None:
        """Process one command line and queue the answer."""
        self.sent.append(line)
        if self.silent:
            return
        try:
            extra = self._execute(line)
        except ValueError as exc:
            session.lines.put(f"E {exc}")
            return
        for out in extra:
            session.lines.put(out)
        session.lines.put("OK")

    def _old(self) -> bool:
        """Firmware 2.0.x: no BLE mode, no bfollow."""
        return tuple(int(p) for p in self.version.split(".")) < (2, 1, 0)

    def _execute(self, line: str) -> list:
        """Run one command, return extra lines to print before OK; raise ValueError for 'E'."""
        cmd, _, arg = line.partition(" ")
        arg = arg.strip()
        if cmd == "stop":
            self.running = False
        elif cmd == "start":
            self.running = True
        elif cmd == "info":
            return [f"I version={self.version} sync=710F55 len=39 ch=2,26,80 dwell=300 rate=nrf1m "
                    f"state={'running' if self.running else 'stopped'} mode={self.mode} caps=ble"]
        elif cmd == "mode":
            if arg not in ("xn297l", "ble") or (arg == "ble" and self._old()):
                raise ValueError("unknown mode")
            self.mode, self.running = arg, False
        elif cmd == "sync":
            if len(bytes.fromhex(arg)) not in (3, 4, 5):
                raise ValueError("sync must be 3..5 bytes")
        elif cmd == "len":
            if not 1 <= int(arg) <= 250:
                raise ValueError("len out of range")
        elif cmd == "ch":
            xn297l.parse_channels(arg)
        elif cmd in ("dwell", "bdwell"):
            if not 0 <= int(arg) <= 60000:
                raise ValueError("dwell out of range")
        elif cmd == "rate":
            if arg not in xn297l.RATES:
                raise ValueError("unknown rate")
        elif cmd == "bch":
            xn297l.parse_adv_hop(arg)
        elif cmd == "brssi":
            xn297l.parse_rssi(arg)
        elif cmd in ("badv", "brsp", "bconn"):
            if arg not in ("on", "off"):
                raise ValueError("on or off expected")
        elif cmd == "bfollow":
            if self._old():
                raise ValueError("unknown command")
            self.follow = xn297l.parse_follow(arg)
        else:
            raise ValueError("unknown command")
        return []
