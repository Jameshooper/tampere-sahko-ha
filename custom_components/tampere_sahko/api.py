"""Client for the mittaus.omanrg.fi (Tampere Sähkö) measurement API."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from aiohttp import ClientError, ClientSession, ClientTimeout, CookieJar

from .const import API_BASE, AUTH_BASE

_LOGGER = logging.getLogger(__name__)


def new_session(hass, auto_cleanup: bool = True) -> ClientSession:
    """Own session with a real cookie jar (HA's shared session drops cookies).

    With auto_cleanup=False the caller must close() and detach() it.
    """
    from homeassistant.helpers.aiohttp_client import async_create_clientsession

    return async_create_clientsession(hass, cookie_jar=CookieJar(), auto_cleanup=auto_cleanup)


SITE_HEADERS = {
    "Origin": "https://mittaus.omanrg.fi",
    "Referer": "https://mittaus.omanrg.fi/",
    "Accept": "*/*",
    "User-Agent": "Mozilla/5.0 (compatible; HomeAssistant tampere_sahko)",
}


REFRESH_MARGIN = timedelta(minutes=5)
HELSINKI = ZoneInfo("Europe/Helsinki")
# A household connection can't use this much in 15 min; larger values are treated as bad data.
MAX_KWH_PER_INTERVAL = 100.0


def _token_expiry(token: str | None) -> datetime | None:
    """Expiry of a JWT, read from its own payload (no verification, no network)."""
    if not token:
        return None
    try:
        payload = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if "exp" in data:
            return datetime.fromtimestamp(int(data["exp"]), tz=UTC)
        if "valid_until_utc" in data:
            return datetime.fromisoformat(data["valid_until_utc"]).replace(tzinfo=UTC)
    except (AttributeError, IndexError, ValueError, TypeError, KeyError):
        pass
    return None


class AuthError(Exception):
    """Token rejected."""


class InvalidCredentials(AuthError):
    """Email or password rejected: retrying won't help."""


class SessionExpired(Exception):
    """The OmaNRG web session (cookie) is no longer valid."""


class ApiError(Exception):
    """Request failed."""


def _cookie_info(morsel) -> dict[str, Any]:
    """Lifetime attributes of a cookie, never its value."""
    return {
        "expires": morsel["expires"] or None,
        "max_age": morsel["max-age"] or None,
        "httponly": bool(morsel["httponly"]),
    }


class OmaNrgClient:
    def __init__(self, session: ClientSession, gsrn: str, email: str, password: str) -> None:
        self._session, self._gsrn = session, gsrn
        self._email, self._password = email, password
        self._token: str | None = None  # bearer token (lives about a minute)
        self._data_token: str | None = None  # token for the measurement API (about 2 h)
        self._customer_ids: list[str] = []
        self._gsrn_matched = True
        self._csrf: str | None = None
        self._has_session = False
        # For diagnostics: how often the password is used, and the session cookie's lifetime.
        self.password_logins = 0
        self.session_renewals = 0
        self.last_password_login: datetime | None = None
        self.session_cookies: dict[str, dict[str, Any]] = {}

    def _csrf_header(self) -> dict[str, str]:
        """The site rotates the CSRF cookie (e.g. on login): always send the current one."""
        cur = next((c.value for c in self._session.cookie_jar if c.key == "csrf_token"), None)
        return {"x-csrf-token": cur or self._csrf or ""}

    async def _password_login(self) -> None:
        """CSRF cookie, then email + password: starts a web session (HttpOnly cookie)."""
        s = self._session
        t = ClientTimeout(total=30)
        step = "csrf"
        try:
            async with s.get(f"{AUTH_BASE}/api/csrf-token", timeout=t) as r:
                csrf = r.cookies["csrf_token"].value if "csrf_token" in r.cookies else None
                await self._check_status(step, r)
            if not csrf:  # fall back to the session's cookie jar
                csrf = next((c.value for c in s.cookie_jar if c.key == "csrf_token"), None)
            if not csrf:
                _LOGGER.warning("OmaNRG: no csrf_token cookie after GET /api/csrf-token")
                raise ApiError("csrf: no csrf_token cookie in response")
            self._csrf = csrf

            step = "login"
            async with s.post(
                f"{AUTH_BASE}/api/auth/login/credentials-authentication",
                json={"email": self._email, "password": self._password},
                headers=self._csrf_header(), timeout=t,
            ) as r:
                if r.status in (400, 401, 403):
                    _LOGGER.warning("OmaNRG login rejected (HTTP %s)", r.status)
                    raise InvalidCredentials
                await self._check_status(step, r)
                cookies = {
                    name: _cookie_info(m) for name, m in r.cookies.items() if name != "csrf_token"
                }
        except (ClientError, TimeoutError) as err:
            _LOGGER.warning("OmaNRG login failed at step '%s': %s: %s", step, type(err).__name__, err)
            raise ApiError(f"{step}: {type(err).__name__}") from err
        self._has_session = True
        self.password_logins += 1
        self.last_password_login = datetime.now(UTC)
        if cookies:
            self.session_cookies = cookies
        _LOGGER.debug("OmaNRG signed in with password; session cookies: %s", cookies)

    async def _session_bearer(self) -> None:
        """Use the web session to pick the user and get a bearer token.

        Raises SessionExpired if the session cookie is no longer accepted.
        """
        s = self._session
        t = ClientTimeout(total=30)
        step = "customerships"
        try:
            async with s.get(f"{AUTH_BASE}/api/customerships", headers=self._csrf_header(), timeout=t) as r:
                if r.status in (401, 403):
                    raise SessionExpired
                await self._check_status(step, r)
                body = await r.json(content_type=None)
            data = body.get("data") if isinstance(body, dict) else None
            me = data.get("user") if isinstance(data, dict) else None
            user_id = me.get("userId") if isinstance(me, dict) else None
            if not user_id:
                _LOGGER.warning(
                    "OmaNRG /api/customerships had no data.user.userId; keys: %s",
                    sorted(data) if isinstance(data, dict) else type(data).__name__,
                )
                raise ApiError("customerships: no user id")

            for step, path in (("session token", "v2"), ("bearer token", "v2/bearer")):
                async with s.post(
                    f"{AUTH_BASE}/api/auth/access/token/{user_id}/{path}",
                    json={}, headers=self._csrf_header(), timeout=t,
                ) as r:
                    if r.status in (401, 403):
                        raise SessionExpired
                    await self._check_status(step, r)
                    if path.endswith("bearer"):
                        self._token = (await r.json(content_type=None))["data"]["token"]
        except (ClientError, TimeoutError, KeyError, TypeError, ValueError) as err:
            _LOGGER.warning("OmaNRG login failed at step '%s': %s: %s", step, type(err).__name__, err)
            raise ApiError(f"{step}: {type(err).__name__}") from err

    async def _login(self) -> None:
        """Full sign-in: password, then a bearer token from the new session."""
        await self._password_login()
        try:
            await self._session_bearer()
        except SessionExpired as err:
            raise ApiError("session refused right after login") from err

    async def _renew(self) -> None:
        """Get a new data token, from the web session if it is still valid, else with the password."""
        if self._has_session:
            try:
                await self._session_bearer()
                await self._load_customer_data()
            except (SessionExpired, AuthError):
                _LOGGER.debug("OmaNRG web session ended: signing in with the password")
                self._has_session = False
            else:
                self.session_renewals += 1
                _LOGGER.debug("OmaNRG data token renewed from the web session")
                return
        await self._login()
        await self._load_customer_data()

    @staticmethod
    async def _check_status(step: str, resp) -> None:
        if resp.status >= 400:
            try:
                text = (await resp.text())[:200]
            except Exception:  # noqa: BLE001
                text = ""
            _LOGGER.warning("OmaNRG %s failed: HTTP %s", step, resp.status)
            _LOGGER.debug("OmaNRG %s response: %s", step, text)
            raise ApiError(f"{step}: HTTP {resp.status}")

    @property
    def has_token(self) -> bool:
        """Whether a login token is held (for diagnostics; never exposes the token)."""
        return self._token is not None

    async def async_validate(self) -> bool:
        """Log in and read the customer record only (no slow data request).

        Returns True if the GSRN appears in the customer record (or the record
        lists no GSRNs to compare with).
        """
        self._token = self._data_token = None
        await self._login()
        await self._load_customer_data()
        return self._gsrn_matched

    async def async_day(self, day: date, timestep: str = "PT15M") -> list[tuple[datetime, float]]:
        """Return (interval start UTC, kWh) for one day.

        timestep PT15M gives 15 min values; PT1H gives hourly values. The service
        only holds 15 min data from when the smart meter started reporting it, so
        older days come back empty at PT15M but still have hourly values.
        """
        expiry = _token_expiry(self._data_token)
        if expiry and datetime.now(UTC) >= expiry - REFRESH_MARGIN:
            _LOGGER.debug("OmaNRG data token expires at %s: renewing", expiry)
            self._token = self._data_token = None
        for attempt in (1, 2):
            try:
                fresh = not self._data_token
                if fresh:
                    await self._renew()
                return await self._fetch_day(day, timestep, fresh)
            except InvalidCredentials:
                raise  # wrong password: another try now would only count as a failed login
            except AuthError:  # data token refused: renew once
                self._token = self._data_token = None
                if attempt == 2:
                    raise
        raise ApiError("unreachable")

    async def _load_customer_data(self) -> None:
        """Get the measurement-API token and customer ids, as the mittaus page does."""
        try:
            async with self._session.get(
                f"{API_BASE}/customer_data_with_token",
                headers={**SITE_HEADERS, "authorization": f"Bearer {self._token}"},
                timeout=ClientTimeout(total=30),
            ) as resp:
                if resp.status >= 400:
                    text = (await resp.text())[:200]
                    _LOGGER.warning("OmaNRG customer data failed: HTTP %s", resp.status)
                    _LOGGER.debug("OmaNRG customer data response: %s", text)
                    if resp.status in (401, 403):
                        raise AuthError
                    raise ApiError(f"customer data: HTTP {resp.status}")
                body = await resp.json(content_type=None)
        except (ClientError, TimeoutError, ValueError) as err:
            _LOGGER.warning("OmaNRG customer data error: %s: %s", type(err).__name__, err)
            raise ApiError(str(err)) from err
        try:
            self._data_token = body["token"]
            datas = body.get("customer_datas") or []
            # "gsrns" lists the account's current metering points; "meteringpoints" also
            # includes old ones (moved out), which the data endpoint refuses.
            ids = [d["customerid"] for d in datas if self._gsrn in (d.get("gsrns") or [])]
            listed = any(d.get("gsrns") for d in datas)
            self._gsrn_matched = bool(ids) or not listed
            ids = ids or [d["customerid"] for d in datas if d.get("customerid")]
        except (KeyError, TypeError, AttributeError) as err:
            _LOGGER.warning(
                "OmaNRG customer data has an unexpected shape; keys: %s",
                sorted(body) if isinstance(body, dict) else type(body).__name__,
            )
            raise ApiError("customer data: unexpected shape") from err
        if not ids:
            _LOGGER.warning("OmaNRG customer data had no customer ids (GSRN not found?)")
            raise ApiError("customer data: no customer ids")
        self._customer_ids = ids

    async def _fetch_day(
        self, day: date, timestep: str = "PT15M", fresh: bool = False
    ) -> list[tuple[datetime, float]]:
        params = {
            "gsrn": self._gsrn,
            "customer_ids": ",".join(self._customer_ids),
            "year": day.isoformat(),
            "timestep": timestep,
        }
        data: dict[str, Any] = {}
        for attempt in (1, 2):
            started = time.monotonic()
            try:
                async with self._session.get(
                    f"{API_BASE}/meter_reading_yh",
                    params=params,
                    headers={**SITE_HEADERS, "authorization": f"Bearer {self._data_token}"},
                    timeout=ClientTimeout(total=90),
                ) as resp:
                    if resp.status in (502, 503, 504) and attempt < 2:
                        _LOGGER.warning(
                            "OmaNRG data for %s: HTTP %s after %.0fs, retrying (%s/2); "
                            "customer ids sent: %d, GSRN matched: %s",
                            day, resp.status, time.monotonic() - started, attempt,
                            len(self._customer_ids), self._gsrn_matched,
                        )
                        await asyncio.sleep(5 * attempt)
                        continue
                    if resp.status >= 400:
                        text = (await resp.text())[:200]
                        _LOGGER.warning("OmaNRG data request failed: HTTP %s", resp.status)
                        _LOGGER.debug("OmaNRG data response: %s", text)
                        if resp.status in (401, 403):
                            if fresh:
                                # A brand-new token was refused: the login is fine, this
                                # GSRN is not readable (e.g. an old metering point).
                                raise ApiError(f"data: HTTP {resp.status} for this GSRN")
                            raise AuthError
                        raise ApiError(f"data: HTTP {resp.status}")
                    try:
                        data = await resp.json(content_type=None)
                    except ValueError as err:
                        _LOGGER.warning("OmaNRG data for %s is not JSON", day)
                        raise ApiError("data: response is not JSON") from err
                    took = time.monotonic() - started
                    (_LOGGER.warning if took > 20 else _LOGGER.debug)(
                        "OmaNRG data for %s took %.1fs", day, took
                    )
                    break
            except (ClientError, TimeoutError) as err:
                _LOGGER.warning("OmaNRG data request error: %s: %s", type(err).__name__, err)
                if attempt < 2:
                    await asyncio.sleep(5)
                    continue
                raise ApiError(str(err)) from err

        if not isinstance(data, dict) or not isinstance(data.get("months", []), list):
            _LOGGER.warning("OmaNRG data for %s has an unexpected shape", day)
            raise ApiError("data: unexpected shape")
        values: dict[datetime, float] = {}  # by interval start: a repeated interval keeps the last value
        skipped = 0
        for month in data.get("months") or []:
            if not isinstance(month, dict):
                continue
            for item in month.get("hourly_values") or []:
                if not isinstance(item, dict) or item.get("v") is None:
                    continue
                try:
                    ts = datetime.fromisoformat(str(item["t"]).replace("Z", "+00:00"))
                    kwh = float(item["v"]) / 1000
                except (KeyError, TypeError, ValueError):
                    skipped += 1
                    continue
                if ts.tzinfo is None:  # site treats naive values as Europe/Helsinki
                    ts = ts.replace(tzinfo=HELSINKI)
                if not 0 <= kwh <= MAX_KWH_PER_INTERVAL:
                    skipped += 1
                    continue
                values[ts.astimezone(UTC)] = kwh
        if skipped:
            _LOGGER.warning("OmaNRG data for %s: skipped %d invalid values", day, skipped)
        out = sorted(values.items())
        if not out:
            # Shape only (keys and counts), never values, to diagnose empty days.
            _LOGGER.debug(
                "OmaNRG data for %s had no usable values: keys=%s, months=%s",
                day,
                sorted(data) if isinstance(data, dict) else type(data).__name__,
                [
                    (m.get("month"), sorted(m), len(m.get("hourly_values") or []))
                    for m in (data.get("months") or [])
                    if isinstance(m, dict)
                ] if isinstance(data, dict) else None,
            )
        return out
