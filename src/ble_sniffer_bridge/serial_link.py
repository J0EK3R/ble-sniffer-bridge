"""
Serial link to the sniffer dongle: reader thread, command/answer matching, automatic reconnect.

Threads
-------
* **supervisor** - opens the port, starts the reader, performs the handshake (``stop``, ``info``),
  calls ``on_connect`` (the engine re-applies its configuration there), then waits until the
  reader thread dies (unplugged dongle) and starts over after a back-off delay.
* **reader** - one per open port. Reads lines; ``OK`` / ``E <text>`` complete the single command
  that is in flight, every other line goes to ``on_line(line, rx_us)`` together with the host
  arrival time. It never blocks on anything but the serial port.
* any caller thread may use :meth:`DongleLink.command`; one command is in flight at a time.

Serial object duck type: ``readline() -> bytes`` (empty on timeout), ``write(bytes)``, ``flush()``,
``close()``. Real ports come from :func:`open_serial`; tests inject a fake.
"""

import logging
import threading
import time
from dataclasses import dataclass, field

from . import protocol

log = logging.getLogger(__name__)

STATE_CONNECTED = "connected"
STATE_DISCONNECTED = "disconnected"
STATE_RELEASED = "released"

COMMAND_TIMEOUT_S = 2.0
FW_MIN_VERSION = (2, 1, 0)          # first firmware with 'mode ble' and 'bfollow'


class DongleError(RuntimeError):
    """The dongle answered ``E <text>`` or the link is down."""


class LinkDownError(DongleError):
    """No dongle is connected."""


def open_serial(port: str):
    """Open the real USB CDC port. Baud rate is irrelevant for CDC ACM; DTR must be asserted."""
    import serial
    ser = serial.Serial(port, 115200, timeout=0.2)
    try:
        ser.dtr = True
    except OSError:
        pass                        # pseudo terminals without modem lines
    time.sleep(0.2)                 # give the firmware a moment to see DTR
    ser.reset_input_buffer()
    return ser


def parse_version(text: str):
    """``'2.1.0'`` -> ``(2, 1, 0)``; ``None`` if malformed."""
    try:
        return tuple(int(p) for p in text.split("."))
    except ValueError:
        return None


@dataclass
class _Pending:
    """The command currently waiting for its answer."""

    event: threading.Event = field(default_factory=threading.Event)
    error: str | None = None        # text after "E ", or a link failure text
    ok: bool = False


class DongleLink:
    """Owns the serial port: connect, read, reconnect, command/answer."""

    def __init__(self, opener, port_selector, on_line, on_state=None, on_connect=None,
                 retry_initial_s: float = 2.0, retry_max_s: float = 10.0, clock_us=None):
        self._opener = opener
        self._port_selector = port_selector
        self._on_line = on_line
        self._on_state = on_state or (lambda state: None)
        self._on_connect = on_connect or (lambda: None)
        self._retry_initial_s, self._retry_max_s = retry_initial_s, retry_max_s
        self._clock_us = clock_us or (lambda: time.time_ns() // 1000)

        self._stopped = threading.Event()
        self._wake = threading.Event()      # interrupts waits (release / stop)
        self._released = False
        self._ser = None
        self._pending = None
        self._cmd_lock = threading.Lock()   # one command in flight
        self._state_lock = threading.Lock()
        self._supervisor = None
        self.state = STATE_DISCONNECTED
        self.port = None
        self.info = {}                      # last 'I version=...' line of the dongle
        self.last_error = None
        self.reconnects = 0
        self._connections = 0

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Start the supervisor thread (returns immediately; the dongle may be absent)."""
        self._supervisor = threading.Thread(target=self._supervise, name="dongle-supervisor", daemon=True)
        self._supervisor.start()

    def close(self) -> None:
        """Stop all threads and close the port (best effort ``stop`` command first)."""
        if self.state == STATE_CONNECTED:
            try:
                self.command("stop")
            except (DongleError, TimeoutError):
                pass
        self._stopped.set()
        self._wake.set()
        self._drop_port()
        if self._supervisor is not None:
            self._supervisor.join(timeout=5)

    def release(self) -> None:
        """Give the port back (e.g. for Wireshark); no reconnect until :meth:`reacquire`."""
        self._released = True
        self._drop_port()
        self._set_state(STATE_RELEASED)

    def reacquire(self) -> None:
        """Take the port again after :meth:`release`."""
        self._released = False
        self._wake.set()

    @property
    def fw_version(self) -> str | None:
        """Firmware version reported by the dongle."""
        return self.info.get("version")

    @property
    def fw_ok(self) -> bool:
        """True if the firmware supports BLE sniffing and connection following."""
        version = parse_version(self.info.get("version", ""))
        return version is not None and version >= FW_MIN_VERSION

    # -------------------------------------------------------------- commands

    def command(self, cmd: str, timeout: float = COMMAND_TIMEOUT_S) -> None:
        """Send one command and wait for ``OK``; raises :class:`DongleError` on ``E``."""
        with self._cmd_lock:
            ser = self._ser
            if ser is None:
                raise LinkDownError("dongle is not connected")
            pending = _Pending()
            self._pending = pending
            try:
                try:
                    ser.write((cmd + "\n").encode("ascii"))
                    ser.flush()
                except Exception as exc:
                    raise LinkDownError(f"cannot write to the dongle: {exc}") from exc
                if not pending.event.wait(timeout):
                    raise TimeoutError(f"no answer from dongle for '{cmd}'")
                if pending.error is not None:
                    raise DongleError(f"dongle rejected '{cmd}': {pending.error}")
            finally:
                self._pending = None

    # ------------------------------------------------------------ internals

    def _set_state(self, state: str) -> None:
        """Change the state and notify the engine."""
        with self._state_lock:
            changed = state != self.state
            self.state = state
        if changed:
            self._on_state(state)

    def _drop_port(self) -> None:
        """Close the serial object (unblocks and ends the reader)."""
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                log.debug("closing the serial port failed", exc_info=True)

    def _supervise(self) -> None:
        """Connect, serve, reconnect - until closed."""
        delay = self._retry_initial_s
        while not self._stopped.is_set():
            if self._released:
                self._wake.wait()
                self._wake.clear()
                continue
            try:
                self._serve_once()
                delay = self._retry_initial_s
            except Exception as exc:  # noqa: BLE001 - any failure means: try again later
                self.last_error = str(exc)
                log.warning("dongle link: %s", exc)
                delay = min(delay * 2, self._retry_max_s)
            self._set_state(STATE_RELEASED if self._released else STATE_DISCONNECTED)
            if not self._stopped.is_set() and not self._released:
                self._wake.wait(delay)      # back-off before the next attempt (woken by close/release)
                self._wake.clear()

    def _serve_once(self) -> None:
        """One connection: open, handshake, wait until the port dies."""
        self.port = self._port_selector()
        ser = self._opener(self.port)
        self._ser = ser
        reader_dead = threading.Event()
        reader = threading.Thread(target=self._read_loop, args=(ser, reader_dead), name="dongle-reader",
                                  daemon=True)
        reader.start()
        try:
            self.command("stop")
            self.command("info")
            self.last_error = None
            self._connections += 1
            self.reconnects = self._connections - 1
            self._set_state(STATE_CONNECTED)
            try:
                self._on_connect()
            except Exception:  # noqa: BLE001 - a failing configuration must not drop the link
                log.exception("applying the configuration after connect failed")
            while not reader_dead.wait(0.2) and not self._stopped.is_set():
                pass
        finally:
            self._drop_port()
            reader.join(timeout=2)

    def _read_loop(self, ser, dead: threading.Event) -> None:
        """Reader thread: split the stream into command answers and data lines."""
        try:
            while self._ser is ser:
                raw = ser.readline()
                if not raw:
                    continue
                rx_us = self._clock_us()
                line = raw.decode("ascii", errors="replace").strip()
                if line:
                    self._dispatch(line, rx_us)
        except Exception as exc:  # noqa: BLE001 - unplugged dongle, closed port
            if self._ser is ser:
                self.last_error = f"serial port failed: {exc}"
        finally:
            dead.set()
            pending = self._pending
            if pending is not None:
                pending.error = "link went down"
                pending.event.set()

    def _dispatch(self, line: str, rx_us: int) -> None:
        """Route one line: command answer, 'I version' info, or data for the engine."""
        pending = self._pending
        if pending is not None and (line == "OK" or line.startswith("E ")):
            if line != "OK":
                pending.error = line[2:]
            pending.event.set()
            return
        if line.startswith("I version="):
            self.info = protocol.parse_info_line(line) or {}
            return
        self._on_line(line, rx_us)
