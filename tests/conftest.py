"""Shared pytest fixtures: engine with a fake dongle, polling helper."""

import time

import pytest
from fakes.fake_dongle import FakeDongle

from ble_sniffer_bridge.engine import Engine


def wait_until(predicate, timeout: float = 3.0, interval: float = 0.01) -> bool:
    """Poll ``predicate`` until it is true or ``timeout`` expires; returns the last value."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


@pytest.fixture
def dongle():
    """A fresh simulated dongle (firmware 2.1.0)."""
    return FakeDongle()


@pytest.fixture
def make_engine(dongle, tmp_path):
    """Factory for engines connected to ``dongle``; all engines are closed at teardown."""
    engines = []

    def factory(wait_connected: bool = True, **kwargs) -> Engine:
        kwargs.setdefault("retry_initial_s", 0.05)
        kwargs.setdefault("retry_max_s", 0.1)
        kwargs.setdefault("record_dir", str(tmp_path / "rec"))
        engine = Engine(dongle.open, lambda: "FAKE0", **kwargs)
        engines.append(engine)
        engine.open()
        if wait_connected:
            assert wait_until(lambda: engine.link.state == "connected"), "dongle did not connect"
        return engine

    yield factory
    for engine in engines:
        engine.close()


@pytest.fixture
def engine(make_engine):
    """A connected engine."""
    return make_engine()
