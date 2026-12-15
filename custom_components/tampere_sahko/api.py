"""Client for the mittaus.omanrg.fi (Tampere Sähkö) measurement API."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from aiohttp import ClientError, ClientSession

from .const import API_BASE, AUTH_BASE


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
        try:
            async with s.get(f"{AUTH_BASE}/api/csrf-token", timeout=30):
                pass
            csrf = next(
                (c.value for c in s.cookie_jar if c.key == "csrf_token"), None
            )
            if not csrf:
                raise ApiError("no CSRF cookie")
            h = {"x-csrf-token": csrf}
            async with s.post(
                f"{AUTH_BASE}/api/auth/login/credentials-authentication",
                json={"email": self._email, "password": self._password},
                headers=h, timeout=30,
            ) as r:
                if r.status in (400, 401, 403):
                    raise AuthError
                if r.status >= 400:
                    raise ApiError(f"login HTTP {r.status}")
            async with s.get(f"{AUTH_BASE}/api/auth/login/available-user-types", headers=h, timeout=30) as r:
                types = (await r.json(content_type=None)).get("data") or []
            if not types:
                raise ApiError("no user types")
            user_id = types[0]["userId"]
            async with s.post(f"{AUTH_BASE}/api/auth/login/user-type", json={"userId": user_id}, headers=h, timeout=30):
                pass
            async with s.post(f"{AUTH_BASE}/api/auth/access/token/{user_id}/v2", json={}, headers=h, timeout=30):
                pass
            async with s.post(f"{AUTH_BASE}/api/auth/access/token/{user_id}/v2/bearer", json={}, headers=h, timeout=30) as r:
                if r.status != 200:
                    raise ApiError(f"token HTTP {r.status}")
                self._token = (await r.json(content_type=None))["data"]["token"]
        except (ClientError, TimeoutError, KeyError) as err:
            raise ApiError(str(err)) from err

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
                timeout=60,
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
