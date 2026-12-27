"""Measures how fast the Envoy sends realtime data."""

from __future__ import annotations

import time
from collections import deque
from typing import Any

# The statistics cover the last five minutes.
WINDOW_SECONDS = 300


class _Intervals:
    """The time between events, for the events in the window."""

    def __init__(self) -> None:
        self._intervals: deque[tuple[float, float]] = deque()
        self._last: float | None = None

    def add(self, now: float) -> None:
        """Register an event."""
        if self._last is not None:
            self._intervals.append((now, now - self._last))
        self._last = now
        self._prune(now)

    def interrupt(self) -> None:
        """Do not count the time until the next event as an interval."""
        self._last = None

    def values(self, now: float) -> list[float]:
        """Return the intervals, with the current one when that is the longest."""
        self._prune(now)
        values = [interval for _, interval in self._intervals]
        if self._last is not None and values and now - self._last > max(values):
            # The Envoy stopped sending; do not wait for the next event.
            values.append(now - self._last)
        return values

    def _prune(self, now: float) -> None:
        while self._intervals and now - self._intervals[0][0] > WINDOW_SECONDS:
            self._intervals.popleft()


class RealtimeMonitor:
    """Compares the pace of the realtime stream with the configured interval.

    The Envoy decides how often it sends a message. Messages that arrive
    within the configured interval are skipped, so both are measured: the
    messages of the Envoy, and the updates in Home Assistant.
    """

    def __init__(self, configured_interval: float) -> None:
        """Initialize the monitor."""
        self._configured_interval = configured_interval
        self._messages = _Intervals()
        self._updates = _Intervals()
        self._connection_losses = 0

    def message_received(self) -> None:
        """Register a message of the Envoy."""
        self._messages.add(time.monotonic())

    def updated(self) -> None:
        """Register an update of the entities."""
        self._updates.add(time.monotonic())

    def connection_lost(self) -> None:
        """Register that the stream ended and has to be started again."""
        self._connection_losses += 1
        self._messages.interrupt()
        self._updates.interrupt()

    def statistics(self) -> dict[str, Any] | None:
        """Return the statistics, or None when nothing was received."""
        now = time.monotonic()
        messages = self._messages.values(now)
        if not messages:
            return None

        updates = self._updates.values(now)
        average = sum(messages) / len(messages)
        return {
            "message_interval": round(average, 2),
            "difference": round(average - self._configured_interval, 2),
            "configured_interval": self._configured_interval,
            "longest_interval": round(max(messages), 2),
            "update_interval": (
                round(sum(updates) / len(updates), 2) if updates else None
            ),
            "messages": len(messages),
            "connection_losses": self._connection_losses,
        }
