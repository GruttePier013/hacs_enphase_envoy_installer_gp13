"""Warning in the repairs that a token is about to expire."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .const import CONF_TOKEN_SOURCE, DOMAIN
from .envoy_reader import EnvoyReader

TOKEN_WARNING = timedelta(days=7)
# An installer token is only valid for 12 hours.
TOKEN_WARNING_SHORT = timedelta(hours=1)


def _issue_id(entry: ConfigEntry) -> str:
    return f"token_expires_{entry.entry_id}"


@callback
def async_delete_token_issue(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the repair for the token."""
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))


@callback
def async_check_token(
    hass: HomeAssistant, entry: ConfigEntry, reader: EnvoyReader
) -> None:
    """Ask for a new token when the one the user entered is about to expire.

    The other tokens are renewed by the integration. Once the token has
    expired, Home Assistant asks for a new one by itself.
    """
    expires = reader.token_time("exp")
    if entry.data.get(CONF_TOKEN_SOURCE) == "manual" and expires is not None:
        issued = reader.token_time("iat")
        is_short = issued is not None and expires - issued <= TOKEN_WARNING
        warning = TOKEN_WARNING_SHORT if is_short else TOKEN_WARNING
        if timedelta(0) < expires - dt_util.utcnow() <= warning:
            ir.async_create_issue(
                hass,
                DOMAIN,
                _issue_id(entry),
                data={"entry_id": entry.entry_id},
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="token_expires",
                translation_placeholders={
                    "name": entry.title,
                    "expires": dt_util.as_local(expires).strftime("%Y-%m-%d %H:%M"),
                },
            )
            return

    async_delete_token_issue(hass, entry)
