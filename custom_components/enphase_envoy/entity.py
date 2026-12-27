"""Shared entity behaviour for the Enphase Envoy integration."""

from __future__ import annotations

from typing import Any

from .const import DOMAIN, DPEL

# The values that are read per device, by the start of the entity key.
_DEVICE_VALUES = (
    ("inverter_pcu_communication_level", "pcu_availability"),
    ("relay_pcu_communication_level", "pcu_availability"),
    ("inverter_data_watts", "inverter_production"),
    ("inverter_data_", "inverter_device_data"),
    ("inverter_info_", "inverter_info"),
    ("relay_data_", "relay_device_data"),
    ("relay_info_", "relay_info"),
    ("batteries_power", "batteries_power"),
    ("batteries_", "batteries"),
)


class EnvoyValueMixin:
    """Makes an entity unavailable when its own value is out of date.

    Has to come before CoordinatorEntity in the list of base classes.
    """

    # Name of the value in the coordinator data, when the key does not tell.
    _value_name: str | None = None

    @property
    def available(self) -> bool:
        """Return False when the value is missing or out of date."""
        if not super().available:
            return False

        data = self.coordinator.data
        name = self._value_name
        per_device = False
        if name is None:
            name = key = self.entity_description.key
            for start, value_name in _DEVICE_VALUES:
                if key.startswith(start):
                    name = value_name
                    per_device = value_name != "pcu_availability"
                    break

        if name in data.get("unavailable_values", ()):
            return False
        # A device can be missing from an otherwise correct answer.
        return not per_device or self._device_serial_number in (data.get(name) or {})


class EnvoyDpelEntityMixin:
    """Behaviour shared by the DPEL switch, numbers and select.

    The entities stay available when the Envoy does not report the DPEL
    settings. They then show the last known settings as an assumed state.
    """

    @property
    def _dpel(self):
        entry_id = self.coordinator.config_entry.entry_id
        return self.hass.data[DOMAIN][entry_id][DPEL]

    @property
    def assumed_state(self) -> bool:
        """Return True when the Envoy does not confirm the DPEL state."""
        return self.reader.dpel_is_assumed or self._dpel.is_pending

    async def _async_set_dpel(self, **settings: Any) -> None:
        """Send a DPEL change to the Envoy."""
        await self._dpel.async_set(**settings)
