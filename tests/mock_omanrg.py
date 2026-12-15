"""Mock of api.asiakas.omanrg.fi + public.mittaus.omanrg.fi (dummy data only).

Implements the request flow the integration uses, with switches to inject failures.
"""
from __future__ import annotations

import base64
import json
import secrets
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from aiohttp import web

HEL = ZoneInfo("Europe/Helsinki")
DUMMY_EMAIL = "tester@example.invalid"
DUMMY_PASSWORD = "dummy-Passw0rd!"
DUMMY_GSRN = "643000000000000001"
OTHER_GSRN = "643000000000000002"
USER_ID = "user-123"
CUSTOMER_ID = "C-1"


def jwt(exp: float) -> str:
    def b64(d: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{b64({'alg': 'none'})}.{b64({'exp': int(exp), 'n': secrets.token_hex(4)})}.sig"


def day_intervals(day: date, step_min: int, value_wh=lambda i, t: 100 + i) -> list[dict]:
    """Intervals of one local day, in UTC with Z, as the service returns them."""
    start = datetime(day.year, day.month, day.day, tzinfo=HEL).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), HEL).astimezone(timezone.utc)
    out, t, i = [], start, 0
    while t < end:
        out.append({"t": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "v": value_wh(i, t)})
        t += timedelta(minutes=step_min)
        i += 1
    return out


@dataclass
class MockState:
    password: str = DUMMY_PASSWORD
    gsrns: list[str] = field(default_factory=lambda: [DUMMY_GSRN])
    old_gsrns: list[str] = field(default_factory=list)  # listed in meteringpoints only, like moved-out addresses
    # (gsrn, "YYYY-MM-DD", "PT15M"|"PT1H") -> list of {"t","v"} or a raw web.Response factory
    data: dict = field(default_factory=dict)
    fail: dict = field(default_factory=dict)  # path -> list of statuses to return first (popped)
    raw: dict = field(default_factory=dict)  # path -> body text to return with 200
    token_ttl: float = 3600
    data_token_ttl: float = 3600
    redirect_data_to: str | None = None
    calls: Counter = field(default_factory=Counter)
    seen_auth_headers: list = field(default_factory=list)
    issued: set = field(default_factory=set)
    sessions: set = field(default_factory=set)  # valid web-session cookie values
    session_max_age: int = 86400
    data_tokens: set = field(default_factory=set)


def make_app(state: MockState) -> web.Application:
    def injected(request: web.Request):
        state.calls[request.path] += 1
        queue = state.fail.get(request.path)
        if queue:
            status = queue.pop(0)
            return web.Response(status=status, text=f"<html>error {status}</html>", content_type="text/html")
        if request.path in state.raw:
            return web.Response(text=state.raw[request.path], content_type="text/html")
        return None

    def csrf_ok(request: web.Request) -> bool:
        return request.headers.get("x-csrf-token") == request.cookies.get("csrf_token")

    async def csrf(request):
        if r := injected(request):
            return r
        resp = web.json_response({"ok": True})
        resp.set_cookie("csrf_token", secrets.token_hex(8))
        return resp

    async def login(request):
        if r := injected(request):
            return r
        if not csrf_ok(request):
            return web.json_response({"error": "csrf"}, status=403)
        body = await request.json()
        if body.get("email") != DUMMY_EMAIL or body.get("password") != state.password:
            return web.json_response({"error": "invalid"}, status=401)
        resp = web.json_response({"ok": True})
        sess = "sess-" + secrets.token_hex(8)
        state.sessions.add(sess)
        resp.set_cookie("applications_token", sess, max_age=state.session_max_age, httponly=True)
        resp.set_cookie("csrf_token", secrets.token_hex(8))  # rotate like the real site
        return resp

    async def customerships(request):
        if r := injected(request):
            return r
        if request.cookies.get("applications_token") not in state.sessions:
            return web.json_response({"message": "unauth"}, status=401)
        return web.json_response({"data": {"user": {"userId": USER_ID, "customerData": [{}]}}})

    async def v2(request):
        if r := injected(request):
            return r
        if not csrf_ok(request) or request.match_info["uid"] != USER_ID:
            return web.json_response({"error": "x"}, status=403)
        return web.json_response({"data": {"message": "ok"}})

    async def bearer(request):
        if r := injected(request):
            return r
        if not csrf_ok(request):
            return web.json_response({"error": "x"}, status=403)
        tok = jwt(time.time() + state.token_ttl)
        state.issued.add(tok)
        return web.json_response({"data": {"token": tok}})

    def bearer_of(request) -> str:
        h = request.headers.get("authorization", "")
        state.seen_auth_headers.append((request.host, h))
        return h.removeprefix("Bearer ")

    async def customer_data(request):
        if r := injected(request):
            return r
        if bearer_of(request) not in state.issued:
            return web.json_response({"message": "unauth"}, status=401)
        tok = jwt(time.time() + state.data_token_ttl)
        state.data_tokens.add(tok)
        return web.json_response({
            "token": tok,
            "customer_datas": [{
                "customerid": CUSTOMER_ID, "gsrns": state.gsrns,
                "gsrns_old": state.old_gsrns,
                "meteringpoints": [{"gsrn": g} for g in state.gsrns + state.old_gsrns],
            }],
        })

    async def meter(request):
        if r := injected(request):
            return r
        if state.redirect_data_to:
            raise web.HTTPFound(state.redirect_data_to + request.path_qs)
        tok = bearer_of(request)
        if tok not in state.data_tokens:
            return web.json_response({"message": "unauth"}, status=401)
        q = request.query
        if q.get("gsrn") not in state.gsrns or q.get("customer_ids") != CUSTOMER_ID:
            return web.json_response({"message": "forbidden"}, status=401)
        key = (q["gsrn"], q["year"], q["timestep"])
        values = state.data.get(key, [])
        months = [{"hourly_values": [], "hourly_values_community": []} for _ in range(12)]
        if q["year"].count("-") == 2:
            months[int(q["year"][5:7]) - 1]["hourly_values"] = values
        return web.json_response({q["timestep"]: "x", "months": months, "year": int(q["year"][:4])})

    app = web.Application()
    app.router.add_get("/api/csrf-token", csrf)
    app.router.add_post("/api/auth/login/credentials-authentication", login)
    app.router.add_get("/api/customerships", customerships)
    app.router.add_post("/api/auth/access/token/{uid}/v2", v2)
    app.router.add_post("/api/auth/access/token/{uid}/v2/bearer", bearer)
    app.router.add_get("/api/gen/customer_data_with_token", customer_data)
    app.router.add_get("/api/gen/meter_reading_yh", meter)
    return app


def catch_all_app(state: MockState) -> web.Application:
    """A second origin that records any Authorization header sent to it."""
    async def any_(request):
        state.seen_auth_headers.append((request.host, request.headers.get("authorization", "")))
        return web.json_response({"months": []})
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", any_)
    return app
