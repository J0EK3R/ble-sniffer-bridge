"""
Serial port discovery for the sniffer dongle (pure selection logic over a list of port infos).

The firmware identifies itself over USB with the product string ``XN297L Sniffer`` (manufacturer
``bluetooth-protocols``); the vendor / product ids are the Zephyr defaults (``2FE3:0100``, not
verified on real hardware - ``--list-ports`` shows what the PC reports). Selection order:

1. an explicitly configured port,
2. a port whose product string contains ``XN297L Sniffer``,
3. a port whose ``VID:PID`` is in the configured ``usb_ids`` list,
4. the only serial port of the system,

otherwise :class:`PortError` lists the candidates.
"""

from dataclasses import dataclass

PRODUCT_MARKER = "xn297l sniffer"
DEFAULT_USB_IDS = ("2FE3:0100",)


class PortError(RuntimeError):
    """No (unique) dongle port could be determined."""


@dataclass(frozen=True)
class PortInfo:
    """What the operating system tells about one serial port."""

    device: str                     # COM7, /dev/ttyACM0
    vid: int | None = None
    pid: int | None = None
    product: str = ""
    manufacturer: str = ""

    @property
    def usb_id(self) -> str:
        """``VID:PID`` in upper-case hex, or an empty string for non-USB ports."""
        return f"{self.vid:04X}:{self.pid:04X}" if self.vid is not None and self.pid is not None else ""


def list_ports() -> list:
    """Enumerate the serial ports of this machine (needs pyserial)."""
    from serial.tools import list_ports as pyserial_ports  # imported lazily: keeps unit tests light
    return [PortInfo(p.device, p.vid, p.pid, p.product or "", p.manufacturer or "")
            for p in pyserial_ports.comports()]


def describe(infos) -> str:
    """Human readable table for ``--list-ports`` and error messages."""
    if not infos:
        return "no serial ports found"
    return "\n".join(f"{p.device}  {p.usb_id or '-':9}  {p.manufacturer or '-'} / {p.product or '-'}"
                     for p in infos)


def select_port(infos, configured: str | None = None, usb_ids=DEFAULT_USB_IDS) -> str:
    """Return the device name of the dongle; raise :class:`PortError` if it cannot be determined."""
    if configured:
        return configured
    by_product = [p for p in infos if PRODUCT_MARKER in p.product.lower()]
    wanted = {i.upper() for i in usb_ids}
    by_id = [p for p in infos if p.usb_id in wanted]
    for group in (by_product, by_id):
        if len(group) == 1:
            return group[0].device
        if len(group) > 1:
            raise PortError("several dongles found, set 'port' in the config or use --port:\n" + describe(group))
    if len(infos) == 1:
        return infos[0].device
    raise PortError("sniffer dongle not found; set 'port' in the config or use --port. Ports:\n" + describe(infos))
