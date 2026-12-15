#!/usr/bin/env python3
"""Run the integration's client against the live service and report gaps.

Usage (needs only `pip install aiohttp`):
    TS_GSRN=... TS_EMAIL=... TS_PASSWORD=... python tools/diagnose.py [days_back]

Credentials come from environment variables and are never printed.
Compare the printed interval counts and totals with the mittaus web page.
"""
import asyncio
import importlib
import json
import logging
import os
import sys
import time
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from aiohttp import ClientSession, CookieJar

# Load custom_components/tampere_sahko/api.py without importing Home Assistant.
root = Path(__file__).resolve().parent.parent / "custom_components"
pkg = types.ModuleType("tampere_sahko")
pkg.__path__ = [str(root / "tampere_sahko")]
sys.modules["tampere_sahko"] = pkg
api = importlib.import_module("tampere_sahko.api")

HEL = ZoneInfo("Europe/Helsinki")


async def main(days_back: int) -> None:
    logging.basicConfig(level=logging.DEBUG, format="%(levelname)s %(message)s")
    logging.getLogger("asyncio").setLevel(logging.WARNING)
    gsrn, email, pw = (os.environ.get(k) for k in ("TS_GSRN", "TS_EMAIL", "TS_PASSWORD"))
    if not (gsrn and email and pw):
        sys.exit("Set TS_GSRN, TS_EMAIL and TS_PASSWORD")
    async with ClientSession(cookie_jar=CookieJar()) as s:
        c = api.OmaNrgClient(s, gsrn, email, pw)
        t0 = time.monotonic()
        ok = await c.async_validate()
        print(f"\nLOGIN OK in {time.monotonic()-t0:.1f}s, GSRN matched: {ok}, "
              f"customer ids: {len(c._customer_ids)}")
        exp = api._token_expiry(c._data_token)
        print(f"data token expires: {exp}")
        today = datetime.now(HEL).date()
        for i in range(days_back + 1):
            day = today - timedelta(days=i)
            t0 = time.monotonic()
            try:
                pts = await c.async_day(day)
            except Exception as err:  # noqa: BLE001
                print(f"\n{day}: FAILED after {time.monotonic()-t0:.0f}s: {type(err).__name__} {err}")
                continue
            took = time.monotonic() - t0
            local = [t.astimezone(HEL) for t, _ in pts]
            have = {t for t in local}
            start = datetime(day.year, day.month, day.day, tzinfo=HEL)
            end = start + timedelta(days=1)
            # expected 15 min slots in local time (handles 23/25 h days via UTC steps)
            exp_slots, cur = [], start.astimezone(timezone.utc)
            while cur.astimezone(HEL) < end:
                exp_slots.append(cur.astimezone(HEL))
                cur += timedelta(minutes=15)
            missing = [t for t in exp_slots if t not in have]
            total = sum(v for _, v in pts)
            print(f"\n{day}: {len(pts)} intervals in {took:.0f}s, total {total:.3f} kWh, "
                  f"first {local[0].time() if local else '-'}, last {local[-1].time() if local else '-'}")
            if missing:
                # Collapse into ranges so it is readable.
                rng, prev = [], None
                for m in missing:
                    if prev and m - prev == timedelta(minutes=15):
                        rng[-1][1] = m
                    else:
                        rng.append([m, m])
                    prev = m
                shown = ", ".join(f"{a:%H:%M}-{b:%H:%M}" if a != b else f"{a:%H:%M}" for a, b in rng)
                print(f"  missing {len(missing)} slots: {shown}")
            # Hours HA would skip (<4 intervals), and hourly sums.
            hours: dict = {}
            for t in local:
                h = t.replace(minute=0)
                hours[h] = hours.get(h, 0) + 1
            short = sorted(f"{h:%H}:00({n})" for h, n in hours.items() if n < 4)
            if short:
                print(f"  hours with <4 intervals (HA will not import these): {', '.join(short)}")


asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 3))
