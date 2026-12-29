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


class EnvoyConfirmedMixin:
    """Tells with every entity whether the Envoy confirms its state."""

    def _get_unconfirmed_reason(self) -> str | None:
        """Return why the state is not confirmed, or None when it is."""
        raise NotImplementedError

    @property
    def state_attributes(self) -> dict[str, Any]:
        """Add the confirmation to the attributes.

        Not done in extra_state_attributes, as most entities have their own
        version of that.
        """
        attributes = dict(super().state_attributes or {})
        reason = self._get_unconfirmed_reason()
        attributes["confirmed"] = reason is None
        if reason is not None:
            attributes["unconfirmed_reason"] = reason
        return attributes


class EnvoyInstallerMixin:
    """Makes an entity unavailable when the token does not allow its command.

    The Envoy refuses these commands with a token of the type "owner". Has to
    come first in the list of base classes.
    """

    @property
    def available(self) -> bool:
        """Return False with an owner token."""
        return super().available and self.reader.token_type != "owner"


class EnvoyValueMixin(EnvoyConfirmedMixin):
    """Makes an entity unavailable when its own value is out of date.

    Has to come before CoordinatorEntity in the list of base classes.
    """

    # Name of the value in the coordinator data, when the key does not tell.
    _value_name: str | None = None

    def _find_value(self) -> tuple[str, bool]:
        """Return the name of the value, and whether it is read per device."""
        if self._value_name is not None:
            return self._value_name, False

        key = self.entity_description.key
        for start, value_name in _DEVICE_VALUES:
            if key.startswith(start):
                return value_name, value_name != "pcu_availability"
        return key, False

    def _get_unconfirmed_reason(self) -> str | None:
        name, _ = self._find_value()
        return self.coordinator.data.get("unconfirmed_values", {}).get(name)

    @property
    def available(self) -> bool:
        """Return False when the value is missing or out of date."""
        if not super().available:
            return False

        data = self.coordinator.data
        name, per_device = self._find_value()
        if name in data.get("unavailable_values", ()):
            return False
        # A device can be missing from an otherwise correct answer.
        return not per_device or self._device_serial_number in (data.get(name) or {})


class EnvoyDpelEntityMixin(EnvoyConfirmedMixin):
    """Behaviour shared by the DPEL switch, numbers and select.

    The entities stay available when the Envoy does not report the DPEL
    settings. They then show the last known settings as an assumed state.
    """

    @property
    def _dpel(self):
        entry_id = self.coordinator.config_entry.entry_id
        return self.hass.data[DOMAIN][entry_id][DPEL]

    def _get_unconfirmed_reason(self) -> str | None:
        if self._dpel.is_pending:
            return "waiting to be sent"
        return self.reader.dpel_unconfirmed_reason

    @property
    def assumed_state(self) -> bool:
        """Return True when the Envoy does not confirm the DPEL state."""
        return self.reader.dpel_is_assumed or self._dpel.is_pending

    async def _async_set_dpel(self, **settings: Any) -> None:
        """Send a DPEL change to the Envoy."""
        await self._dpel.async_set(**settings)
