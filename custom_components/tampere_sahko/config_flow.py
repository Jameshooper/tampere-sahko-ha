"""Config flow."""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import ApiError, AuthError, OmaNrgClient, new_session
from .const import CONF_EMAIL, CONF_GSRN, CONF_PASSWORD, DOMAIN

_LOGGER = logging.getLogger(__name__)
GSRN_RE = re.compile(r"^\d{18}$")

EMAIL = TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username"))
PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def _check(self, gsrn: str, email: str, password: str) -> str | None:
        """Try a login and one day of data; return an error key or None."""
        # A throwaway session per attempt, closed afterwards (no leak on repeated tries).
        session = new_session(self.hass, auto_cleanup=False)
        client = OmaNrgClient(session, gsrn, email, password)
        try:
            if not await client.async_validate():
                return "gsrn_not_found"
        except AuthError:
            return "invalid_auth"
        except ApiError:
            return "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error during setup")
            return "unknown"
        finally:
            await session.close()
            session.detach()
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input:
            gsrn = user_input[CONF_GSRN].strip()
            if not GSRN_RE.match(gsrn):
                errors[CONF_GSRN] = "invalid_gsrn"
            else:
                await self.async_set_unique_id(gsrn)
                self._abort_if_unique_id_configured()
                if err := await self._check(gsrn, user_input[CONF_EMAIL], user_input[CONF_PASSWORD]):
                    errors["base"] = err
                else:
                    return self.async_create_entry(
                        title=f"Tampere Sähkö {gsrn}",
                        data={**user_input, CONF_GSRN: gsrn},
                    )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_GSRN): str,
                    vol.Required(CONF_EMAIL): EMAIL,
                    vol.Required(CONF_PASSWORD): PASSWORD,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None):
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input:
            if err := await self._check(
                entry.data[CONF_GSRN], user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
            ):
                errors["base"] = err
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL, default=entry.data.get(CONF_EMAIL, "")): EMAIL,
                    vol.Required(CONF_PASSWORD): PASSWORD,
                }
            ),
            errors=errors,
        )
