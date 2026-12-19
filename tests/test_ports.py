"""Tests of the serial port selection."""

import pytest

from ble_sniffer_bridge.ports import PortError, PortInfo, describe, select_port

SNIFFER = PortInfo("COM7", 0x2FE3, 0x0100, "XN297L Sniffer", "bluetooth-protocols")
OTHER = PortInfo("COM3", 0x0403, 0x6001, "USB Serial", "FTDI")
ZEPHYR = PortInfo("COM9", 0x2FE3, 0x0100, "Zephyr CDC", "Zephyr")


def test_configured_port_wins():
    assert select_port([SNIFFER, OTHER], configured="COM3") == "COM3"


def test_product_string_is_primary():
    assert select_port([OTHER, SNIFFER]) == "COM7"


def test_usb_id_fallback():
    assert select_port([OTHER, ZEPHYR]) == "COM9"
    assert select_port([OTHER, ZEPHYR], usb_ids=["0403:6001"]) == "COM3"


def test_single_port_is_taken():
    assert select_port([OTHER]) == "COM3"


def test_ambiguous_and_missing_report_candidates():
    with pytest.raises(PortError, match="COM3"):
        select_port([OTHER, PortInfo("COM4")])
    with pytest.raises(PortError, match="no serial ports"):
        select_port([])
    with pytest.raises(PortError, match="several"):
        select_port([SNIFFER, PortInfo("COM8", product="XN297L Sniffer")])


def test_describe_and_usb_id():
    assert SNIFFER.usb_id == "2FE3:0100" and PortInfo("x").usb_id == ""
    assert "COM7" in describe([SNIFFER])
