"""Options of the Enphase Envoy integration."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    DEFAULT_DPEL_MIN_INTERVAL,
    DEFAULT_GETDATA_TIMEOUT,
    DEFAULT_REALTIME_UPDATE_THROTTLE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    ENABLE_ADDITIONAL_METRICS,
    READER,
)
from .envoy_endpoints import ENVOY_ENDPOINTS

# The endpoints that can be turned off. The communication check has its own
# option.
OPTIONAL_ENDPOINTS = [
    f"endpoint_{name}"
    for name, endpoint in ENVOY_ENDPOINTS.items()
    if endpoint["optional"] and name != "pcu_comm_check"
]


def _number(unit: str, minimum: int | None = None, maximum: int | None = None):
    """Return a validator for a whole number."""
    config = NumberSelectorConfig(
        mode=NumberSelectorMode.BOX, step=1, unit_of_measurement=unit
    )
    if minimum is not None:
        config["min"] = minimum
    if maximum is not None:
        config["max"] = maximum
    return vol.All(NumberSelector(config), vol.Coerce(int))


# The options per menu item, as (default, validator).
OPTIONS: dict[str, dict[str, tuple[Any, Any]]] = {
    "updates": {
        "time_between_update": (DEFAULT_SCAN_INTERVAL, _number("s", 5)),
        "enable_realtime_updates": (False, BooleanSelector()),
        "realtime_update_throttle": (
            DEFAULT_REALTIME_UPDATE_THROTTLE,
            _number("s", 0),
        ),
    },
    "dpel": {
        "dpel_min_interval": (DEFAULT_DPEL_MIN_INTERVAL, _number("s", 0, 3600)),
    },
    "values": {
        ENABLE_ADDITIONAL_METRICS: (False, BooleanSelector()),
        "enable_pcu_comm_check": (False, BooleanSelector()),
        "disable_negative_production": (False, BooleanSelector()),
        "lifetime_production_correction": (0, _number("Wh")),
    },
    "connection": {
        "getdata_timeout": (DEFAULT_GETDATA_TIMEOUT, _number("s", 30)),
        "reuse_connections": (True, BooleanSelector()),
        "devstatus_device_data": (False, BooleanSelector()),
        "disabled_endpoints": (
            [],
            SelectSelector(
                SelectSelectorConfig(
                    options=OPTIONAL_ENDPOINTS,
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                    translation_key="disabled_endpoints",
                )
            ),
        ),
    },
}


class EnvoyOptionsFlowHandler(OptionsFlow):
    """Menu with the options; every item is saved on its own.

    Saving an item returns to the menu, so the flow only ends when the user
    closes it. The integration is therefore reloaded here, after every change.
    """

    _token_type: str | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the menu."""
        data = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id, {})
        # Remembered, as there is no reader during the reload after a change.
        if reader := data.get(READER):
            self._token_type = reader.token_type
        return self.async_show_menu(
            step_id="init",
            menu_options=list(OPTIONS),
            description_placeholders={"token_type": self._token_type or "?"},
        )

    async def async_step_updates(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Options for how often the values are updated."""
        return await self._show_or_save("updates", user_input)

    async def async_step_dpel(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Options for DPEL."""
        return await self._show_or_save("dpel", user_input)

    async def async_step_values(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Options for extra sensors and corrections."""
        return await self._show_or_save("values", user_input)

    async def async_step_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Options for the connection and for solving problems."""
        return await self._show_or_save("connection", user_input)

    async def _show_or_save(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Show the options of a menu item, or save them and show the menu."""
        entry = self.config_entry
        current = {
            key: entry.options.get(key, default)
            for key, (default, _) in OPTIONS[step_id].items()
        }
        if "disabled_endpoints" in current:
            current["disabled_endpoints"] = [
                item
                for item in current["disabled_endpoints"]
                if item in OPTIONAL_ENDPOINTS
            ]

        if user_input is not None:
            if user_input != current:
                # Keep the options of the other menu items.
                self.hass.config_entries.async_update_entry(
                    entry, options={**entry.options, **user_input}
                )
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return await self.async_step_init()

        # Required, so an emptied list is also sent back and saved.
        schema = {
            vol.Required(key, default=current[key]): validator
            for key, (_, validator) in OPTIONS[step_id].items()
        }
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(schema))
