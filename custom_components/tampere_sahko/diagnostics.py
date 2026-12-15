"""Diagnostics with credentials, tokens, the GSRN and the address-identifying title removed."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import TampereSahkoConfigEntry
from .const import CONF_EMAIL, CONF_GSRN, CONF_PASSWORD

TO_REDACT = {CONF_EMAIL, CONF_PASSWORD, CONF_GSRN, "title", "unique_id"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TampereSahkoConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    data = coordinator.data or {}
    last = data.get("last")
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "last_update_success": coordinator.last_update_success,
        "last_exception": repr(coordinator.last_exception) if coordinator.last_exception else None,
        "latest_interval_start": last[0].isoformat() if last else None,
        "today_kwh": data.get("today"),
        "yesterday_kwh": data.get("yesterday"),
        "yesterday_complete": data.get("yesterday_complete"),
        "has_login_token": coordinator.client.has_token,
        # How often the stored password is used, and how long the OmaNRG web session
        # cookie lives (names and lifetimes only, never values).
        "password_logins": coordinator.client.password_logins,
        "session_renewals": coordinator.client.session_renewals,
        "last_password_login": (
            coordinator.client.last_password_login.isoformat()
            if coordinator.client.last_password_login else None
        ),
        "session_cookies": coordinator.client.session_cookies,
    }
