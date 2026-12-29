"""Repairs of the Enphase Envoy integration."""

from __future__ import annotations

from typing import Any

import httpx
import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .config_flow import (
    ADVANCED_OPTIONS,
    CannotConnect,
    InvalidAuth,
    InvalidToken,
    validate_input,
)
from .const import CONF_TOKEN_SOURCE, DOMAIN

CONF_TOKEN = "token"
TOKEN_URL = "https://entrez.enphaseenergy.com"


class TokenRepairFlow(RepairsFlow):
    """Ask for a new token, and use it when the Envoy accepts it."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the flow."""
        self._entry_id = entry_id

    async def async_step_init(
        self, _data: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Start the flow; Home Assistant gives the issue id here."""
        return await self.async_step_token()

    async def async_step_token(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Ask for the token."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_removed")

        errors = {}
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            try:
                await validate_input(
                    self.hass,
                    {
                        **entry.data,
                        ADVANCED_OPTIONS: {
                            CONF_TOKEN_SOURCE: "manual",
                            CONF_TOKEN: token,
                        },
                    },
                )
            except (InvalidToken, InvalidAuth):
                errors["base"] = "invalid_token"
            except (CannotConnect, httpx.HTTPError):
                errors["base"] = "cannot_connect"
            else:
                self.hass.config_entries.async_update_entry(
                    entry,
                    data={
                        **entry.data,
                        CONF_TOKEN_SOURCE: "manual",
                        CONF_TOKEN: token,
                    },
                )
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_create_entry(data={})

        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id)
        placeholders = (issue and issue.translation_placeholders) or {}
        return self.async_show_form(
            step_id="token",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TOKEN): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    )
                }
            ),
            errors=errors,
            description_placeholders={**placeholders, "url": TOKEN_URL},
        )


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the flow that fixes an issue."""
    return TokenRepairFlow(data["entry_id"])
