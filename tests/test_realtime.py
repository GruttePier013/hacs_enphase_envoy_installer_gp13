"""Tests for the statistics of the realtime stream."""

import importlib.util

import pytest

spec = importlib.util.spec_from_file_location(
    "enphase_envoy_realtime", "custom_components/enphase_envoy/realtime.py"
)
realtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(realtime)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1000.0

        def monotonic(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(realtime, "time", clock)
    return clock


def receive(monitor, clock, count, interval):
    for _ in range(count):
        clock.now += interval
        monitor.message_received()


def test_nothing_received(clock):
    monitor = realtime.RealtimeMonitor(2)
    assert monitor.statistics() is None
    monitor.message_received()
    assert monitor.statistics() is None


@pytest.mark.parametrize(("interval", "difference"), [(1, -1), (2, 0), (3.5, 1.5)])
def test_difference_with_configured_interval(clock, interval, difference):
    monitor = realtime.RealtimeMonitor(2)
    receive(monitor, clock, 20, interval)

    statistics = monitor.statistics()
    assert statistics["message_interval"] == interval
    assert statistics["difference"] == difference
    assert statistics["configured_interval"] == 2


def test_updates_are_measured_separately(clock):
    monitor = realtime.RealtimeMonitor(2)
    for number in range(20):
        clock.now += 1
        monitor.message_received()
        if number % 2:
            monitor.updated()

    statistics = monitor.statistics()
    assert statistics["message_interval"] == 1
    assert statistics["update_interval"] == 2


def test_only_the_last_minutes_count(clock):
    monitor = realtime.RealtimeMonitor(1)
    receive(monitor, clock, 10, 30)
    receive(monitor, clock, realtime.WINDOW_SECONDS + 1, 1)
    assert monitor.statistics()["message_interval"] == 1


def test_silence_shows_before_the_next_message(clock):
    monitor = realtime.RealtimeMonitor(1)
    receive(monitor, clock, 3, 1)
    clock.now += 40
    statistics = monitor.statistics()
    assert statistics["longest_interval"] == 40
    assert statistics["difference"] > 0


def test_time_without_connection_is_no_interval(clock):
    monitor = realtime.RealtimeMonitor(1)
    receive(monitor, clock, 5, 1)
    monitor.connection_lost()
    clock.now += 35
    assert monitor.statistics()["longest_interval"] == 1
    receive(monitor, clock, 5, 1)

    statistics = monitor.statistics()
    assert statistics["longest_interval"] == 1
    assert statistics["connection_losses"] == 1
