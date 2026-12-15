"""Client for the mittaus.omanrg.fi (Tampere Sähkö) measurement API."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

import logging

from aiohttp import ClientError, ClientSession, ClientTimeout, CookieJar

from .const import API_BASE, AUTH_BASE


_LOGGER = logging.getLogger(__name__)


def new_session(hass) -> ClientSession:
    """Own session with a real cookie jar (HA's shared session drops cookies)."""
    from homeassistant.helpers.aiohttp_client import async_create_clientsession

    return async_create_clientsession(hass, cookie_jar=CookieJar())


class AuthError(Exception):
    """Token rejected."""


class ApiError(Exception):
    """Request failed."""


class OmaNrgClient:
    def __init__(self, session: ClientSession, gsrn: str, email: str, password: str) -> None:
        self._session, self._gsrn = session, gsrn
        self._email, self._password = email, password
        self._token: str | None = None

    async def _login(self) -> None:
        """Log in with email + password and fetch a Bearer token for the measurement API.

        Flow read from the OmaNRG login page: CSRF cookie -> credentials login ->
        pick user -> exchange session for a Bearer token.
        """
        s = self._session
        step = "csrf"
        try:
            async with s.get(f"{AUTH_BASE}/api/csrf-token", timeout=ClientTimeout(total=30)) as r:
                csrf = r.cookies["csrf_token"].value if "csrf_token" in r.cookies else None
                self._check_status(step, r.status)
            if not csrf:  # fall back to the session's cookie jar
                csrf = next((c.value for c in s.cookie_jar if c.key == "csrf_token"), None)
            if not csrf:
                raise ApiError("csrf: no csrf_token cookie in response")
            h = {"x-csrf-token": csrf}
            t = ClientTimeout(total=30)

            step = "login"
            async with s.post(
                f"{AUTH_BASE}/api/auth/login/credentials-authentication",
                json={"email": self._email, "password": self._password},
                headers=h, timeout=t,
            ) as r:
                if r.status in (400, 401, 403):
                    _LOGGER.warning("OmaNRG login rejected (HTTP %s)", r.status)
                    raise AuthError
                self._check_status(step, r.status)

            step = "user"
            _LOGGER.debug("cookies after login: %s", sorted(c.key for c in s.cookie_jar))
            async with s.get(f"{AUTH_BASE}/api/auth/user", headers=h, timeout=t) as r:
                if r.status == 401:
                    _LOGGER.warning(
                        "OmaNRG /api/auth/user is 401 after a successful login; cookies held: %s",
                        sorted(c.key for c in s.cookie_jar),
                    )
                self._check_status(step, r.status)
                body = await r.json(content_type=None)
            user = body.get("data") if isinstance(body, dict) else None
            user_id = user.get("id") if isinstance(user, dict) else None
            if not user_id:
                _LOGGER.warning(
                    "OmaNRG /api/auth/user had no user id; keys: %s",
                    sorted(user) if isinstance(user, dict) else type(user).__name__,
                )
                raise ApiError("user: no id")

            step = "session token"
            async with s.post(f"{AUTH_BASE}/api/auth/access/token/{user_id}/v2", json={}, headers=h, timeout=t) as r:
                self._check_status(step, r.status)

            step = "bearer token"
            async with s.post(f"{AUTH_BASE}/api/auth/access/token/{user_id}/v2/bearer", json={}, headers=h, timeout=t) as r:
                self._check_status(step, r.status)
                self._token = (await r.json(content_type=None))["data"]["token"]
        except (ClientError, TimeoutError, KeyError, TypeError, ValueError) as err:
            _LOGGER.warning("OmaNRG login failed at step '%s': %s: %s", step, type(err).__name__, err)
            raise ApiError(f"{step}: {type(err).__name__}") from err

    @staticmethod
    def _check_status(step: str, status: int) -> None:
        if status >= 400:
            _LOGGER.warning("OmaNRG %s failed: HTTP %s", step, status)
            raise ApiError(f"{step}: HTTP {status}")

    async def async_day(self, day: date) -> list[tuple[datetime, float]]:
        """Return (interval start UTC, kWh) for one day at 15 min resolution."""
        if not self._token:
            await self._login()
        try:
            return await self._fetch_day(day)
        except AuthError:  # token expired: log in again once
            await self._login()
            return await self._fetch_day(day)

    async def _fetch_day(self, day: date) -> list[tuple[datetime, float]]:
        params = {
            "gsrn": self._gsrn,
            "customer_ids": "",
            "year": day.isoformat(),
            "timestep": "PT15M",
        }
        try:
            async with self._session.get(
                f"{API_BASE}/meter_reading_yh",
                params=params,
                headers={"authorization": f"Bearer {self._token}"},
                timeout=ClientTimeout(total=60),
            ) as resp:
                if resp.status in (401, 403):
                    raise AuthError
                if resp.status != 200:
                    raise ApiError(f"HTTP {resp.status}")
                data: dict[str, Any] = await resp.json(content_type=None)
        except (ClientError, TimeoutError) as err:
            raise ApiError(str(err)) from err

        out: list[tuple[datetime, float]] = []
        for month in data.get("months", []):
            for item in month.get("hourly_values") or []:
                if item.get("v") is None:
                    continue
                ts = datetime.fromisoformat(item["t"].replace("Z", "+00:00"))
                if ts.tzinfo is None:  # site treats naive values as Europe/Helsinki
                    from zoneinfo import ZoneInfo

                    ts = ts.replace(tzinfo=ZoneInfo("Europe/Helsinki"))
                out.append((ts.astimezone(timezone.utc), float(item["v"]) / 1000))
        out.sort()
        return out
