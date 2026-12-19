"""Tests of the serial link: handshake, command answers, timeouts, reconnect, release."""

import threading

import pytest
from conftest import wait_until
from fakes.fake_dongle import FakeDongle

from ble_sniffer_bridge.serial_link import DongleError, DongleLink, LinkDownError, parse_version


def make_link(dongle, lines=None, **kwargs):
    states, connects = [], []
    link = DongleLink(dongle.open, lambda: "FAKE0", lambda line, rx: (lines if lines is not None else []).append(line),
                      states.append, lambda: connects.append(1), retry_initial_s=0.05, retry_max_s=0.1, **kwargs)
    return link, states, connects


@pytest.fixture
def link_env():
    created = []

    def factory(dongle, **kwargs):
        env = make_link(dongle, **kwargs)
        created.append(env[0])
        env[0].start()
        return env

    yield factory
    for link in created:
        link.close()


def test_handshake_reads_firmware_info(link_env):
    dongle = FakeDongle()
    link, states, connects = link_env(dongle)
    assert wait_until(lambda: link.state == "connected")
    assert dongle.sent[:2] == ["stop", "info"] and link.fw_version == "2.1.0" and link.fw_ok
    assert states == ["connected"] and connects == [1] and link.port == "FAKE0"


def test_old_firmware_is_not_ok(link_env):
    link, *_ = link_env(FakeDongle("2.0.0"))
    assert wait_until(lambda: link.state == "connected")
    assert not link.fw_ok


def test_command_ok_error_and_data_lines(link_env):
    dongle = FakeDongle()
    lines = []
    link, *_ = link_env(dongle, lines=lines)
    assert wait_until(lambda: link.state == "connected")
    dongle.emit("B 1 2 3")                      # data goes to on_line, not to the command
    link.command("mode ble")
    with pytest.raises(DongleError, match="unknown command"):
        link.command("frobnicate")
    assert wait_until(lambda: "B 1 2 3" in lines)


def test_command_timeout(link_env):
    dongle = FakeDongle()
    link, *_ = link_env(dongle)
    assert wait_until(lambda: link.state == "connected")
    dongle.silent = True
    with pytest.raises(TimeoutError):
        link.command("start", timeout=0.2)


def test_command_without_connection():
    link, *_ = make_link(FakeDongle())
    with pytest.raises(LinkDownError):
        link.command("stop")


def test_unplug_and_replug(link_env):
    dongle = FakeDongle()
    link, states, connects = link_env(dongle)
    assert wait_until(lambda: link.state == "connected")
    dongle.unplug()
    assert wait_until(lambda: link.state == "disconnected")
    assert link.last_error
    dongle.replug()
    assert wait_until(lambda: link.state == "connected")
    assert link.reconnects == 1 and len(connects) == 2 and states == ["connected", "disconnected", "connected"]


def test_command_fails_when_the_link_dies_while_waiting(link_env):
    dongle = FakeDongle()
    link, *_ = link_env(dongle)
    assert wait_until(lambda: link.state == "connected")
    dongle.silent = True
    errors = []
    thread = threading.Thread(target=lambda: errors.append(_catch(link)))
    thread.start()
    dongle.unplug()
    thread.join(5)
    assert errors and errors[0] is not None


def _catch(link):
    try:
        link.command("start", timeout=3)
    except (DongleError, TimeoutError) as exc:
        return exc
    return None


def test_release_and_reacquire(link_env):
    dongle = FakeDongle()
    link, *_ = link_env(dongle)
    assert wait_until(lambda: link.state == "connected")
    opens = dongle.opens
    link.release()
    assert link.state == "released"
    assert not wait_until(lambda: dongle.opens > opens, timeout=0.4)      # no reconnect while released
    link.reacquire()
    assert wait_until(lambda: link.state == "connected") and dongle.opens == opens + 1


def test_dongle_absent_at_start_connects_later(link_env):
    dongle = FakeDongle()
    dongle.unplug()
    link, *_ = link_env(dongle)
    assert not wait_until(lambda: link.state == "connected", timeout=0.3)
    dongle.replug()
    assert wait_until(lambda: link.state == "connected")


def test_close_sends_stop(link_env):
    dongle = FakeDongle()
    link, *_ = link_env(dongle)
    assert wait_until(lambda: link.state == "connected")
    link.close()
    assert dongle.sent[-1] == "stop"


def test_parse_version():
    assert parse_version("2.1.0") == (2, 1, 0) and parse_version("x") is None
