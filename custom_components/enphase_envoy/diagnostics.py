"""Diagnostics support for Enphase Envoy."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CONF_SERIAL, COORDINATOR, DOMAIN, READER, REALTIME_MONITOR
from .envoy_reader import EnvoyReader

TO_REDACT = {
    CONF_HOST,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
}


class _SerialMask:
    """Replaces every serial number by a label.

    The same serial number always gets the same label, so the data of one
    device can still be combined.
    """

    def __init__(self, serials: set[str]) -> None:
        known = sorted((s for s in serials if s), key=len, reverse=True)
        # Serial numbers of devices we do not know of also have 12 digits.
        self._pattern = re.compile(
            "|".join([*map(re.escape, known), r"(?<!\d)\d{12}(?!\d)"])
        )
        self._labels: dict[str, str] = {}

    def _label(self, match: re.Match) -> str:
        return self._labels.setdefault(match[0], f"serial_{len(self._labels) + 1}")

    def mask(self, value: Any) -> Any:
        """Return a copy of the value without serial numbers."""
        if isinstance(value, dict):
            return {self.mask(key): self.mask(item) for key, item in value.items()}
        if isinstance(value, (list, tuple, set)):
            return [self.mask(item) for item in value]
        if isinstance(value, str):
            return self._pattern.sub(self._label, value)
        if isinstance(value, int) and self._pattern.fullmatch(str(value)):
            return self.mask(str(value))
        return value


@callback
def _known_serials(hass: HomeAssistant, entry: ConfigEntry) -> set[str]:
    """Return the serial numbers of the Envoy and all its devices."""
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return {
        str(entry.data.get(CONF_SERIAL) or ""),
        str(entry.unique_id or ""),
        *(str(id_[1]) for d in devices for id_ in d.identifiers if id_[0] == DOMAIN),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator: DataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id][COORDINATOR]
    reader: EnvoyReader = hass.data[DOMAIN][entry.entry_id][READER]

    monitor = hass.data[DOMAIN][entry.entry_id][REALTIME_MONITOR]

    diagnostics = async_redact_data(
        {
            "entry": entry.as_dict(),
            "data": coordinator.data,
            # The raw answers, to see why a state is not confirmed.
            "answers": {
                endpoint: reader.data.data.get(endpoint)
                for endpoint in ("endpoint_production_power", "endpoint_dpel")
            },
            "account": {
                "token_type": reader.token_type,
                "disable_installer_account_use": reader.disable_installer_account_use,
            },
            "realtime": monitor.statistics() if monitor else None,
            "endpoints": {
                endpoint: {
                    "status": getattr(getattr(reader, endpoint), "status_code", None),
                    "failures": settings["failures"],
                    "issue": reader.endpoint_issue(endpoint),
                }
                for endpoint, settings in reader.uri_registry.items()
            },
        },
        TO_REDACT,
    )
    return _SerialMask(_known_serials(hass, entry)).mask(diagnostics)
