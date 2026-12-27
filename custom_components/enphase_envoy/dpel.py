"""Sending DPEL commands to the Envoy."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .envoy_reader import EnvoyReader
from .helpers import envoy_command_errors

_LOGGER = logging.getLogger(__name__)

DPEL_KEYS = (
    "dpel_enabled",
    "dpel_limit",
    "dpel_mode",
    "dpel_slew_rate",
    "dpel_last_command",
)


class DpelCommander:
    """Sends the DPEL changes of the actions and the entities.

    With a minimum interval, changes that follow too soon are combined and
    sent when the interval has passed, so the last value always reaches the
    Envoy. Turning DPEL on or off is never delayed.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: DataUpdateCoordinator,
        reader: EnvoyReader,
        min_interval: float,
    ) -> None:
        """Initialize the commander."""
        self._hass = hass
        self._coordinator = coordinator
        self._reader = reader
        self._min_interval = min_interval
        self._last_sent = float("-inf")
        self._pending: dict[str, Any] = {}
        self._cancel_timer: CALLBACK_TYPE | None = None

    @property
    def is_pending(self) -> bool:
        """Return True when a change still has to be sent."""
        return bool(self._pending)

    async def async_set(self, **settings: Any) -> None:
        """Send a change, or combine it with the ones that are waiting."""
        changes = {key: value for key, value in settings.items() if value is not None}
        switches = "enable" in changes and bool(changes["enable"]) != bool(
            self._coordinator.data.get("dpel_enabled")
        )
        self._pending.update(changes)

        remaining = self._last_sent + self._min_interval - time.monotonic()
        if switches or remaining <= 0:
            await self._async_send()
            return

        if self._cancel_timer is None:
            self._cancel_timer = async_call_later(
                self._hass, remaining, self._async_send_later
            )
        self._publish()

    @callback
    def apply_pending(self, data: dict[str, Any]) -> None:
        """Show the changes that are waiting in the data of the coordinator."""
        for setting, key in (
            ("enable", "dpel_enabled"),
            ("watt", "dpel_limit"),
            ("slew", "dpel_slew_rate"),
        ):
            if setting in self._pending:
                data[key] = self._pending[setting]
        if "export_limit" in self._pending:
            data["dpel_mode"] = (
                "Export" if self._pending["export_limit"] else "Production"
            )

    async def async_shutdown(self) -> None:
        """Send what is still waiting, before the integration stops."""
        await self._async_send_later(refresh=False)

    @callback
    def _publish(self) -> None:
        """Show the current settings, without waiting for the next poll."""
        for key in DPEL_KEYS:
            self._coordinator.data[key] = self._reader.data.get(key)
        self.apply_pending(self._coordinator.data)
        self._coordinator.async_update_listeners()

    async def _async_send(self, refresh: bool = True) -> None:
        """Send all changes that are waiting in one command."""
        if self._cancel_timer:
            self._cancel_timer()
            self._cancel_timer = None
        if not self._pending:
            return

        changes, self._pending = self._pending, {}
        self._last_sent = time.monotonic()
        try:
            with envoy_command_errors():
                await self._reader.set_dpel(**changes)
        finally:
            # Also after a refusal, to show the settings that still apply.
            self._publish()

        # The refresh confirms the settings, when the Envoy reports them.
        if refresh:
            await self._coordinator.async_request_refresh()

    async def _async_send_later(
        self, _now: datetime | None = None, refresh: bool = True
    ) -> None:
        """Send the waiting changes when nobody is there to see an error."""
        try:
            await self._async_send(refresh)
        except HomeAssistantError as err:
            _LOGGER.error("Delayed DPEL command failed: %s", err)
