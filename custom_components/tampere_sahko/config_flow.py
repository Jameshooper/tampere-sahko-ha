"""Config flow."""
from __future__ import annotations

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.util import dt as dt_util

from .api import ApiError, AuthError, OmaNrgClient
from .const import CONF_EMAIL, CONF_GSRN, CONF_PASSWORD, DOMAIN


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input:
            await self.async_set_unique_id(user_input[CONF_GSRN])
            self._abort_if_unique_id_configured()
            client = OmaNrgClient(
                async_create_clientsession(self.hass), user_input[CONF_GSRN],
                user_input[CONF_EMAIL], user_input[CONF_PASSWORD],
            )
            try:
                await client.async_day(dt_util.now().date())
            except AuthError:
                errors["base"] = "invalid_auth"
            except ApiError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=f"Tampere Sähkö {user_input[CONF_GSRN]}", data=user_input
                )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {vol.Required(CONF_GSRN): str,
                 vol.Required(CONF_EMAIL): str,
                 vol.Required(CONF_PASSWORD): str}
            ),
            errors=errors,
        )
