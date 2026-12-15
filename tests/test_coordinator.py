"""Coordinator, API client, sensors and statistics against the mock service."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

import pytest
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import ConfigEntryState, SOURCE_REAUTH
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from custom_components.tampere_sahko.api import OmaNrgClient, new_session

from .conftest import make_entry, setup_entry
from .mock_omanrg import (
    DUMMY_EMAIL, DUMMY_GSRN, DUMMY_PASSWORD, HEL, OTHER_GSRN, day_intervals,
)

STAT = f"tampere_sahko:consumption_{DUMMY_GSRN}"
LOGIN = "/api/auth/login/credentials-authentication"
METER = "/api/gen/meter_reading_yh"


def eid(hass, key, gsrn=DUMMY_GSRN):
    return er.async_get(hass).async_get_entity_id("sensor", "tampere_sahko", f"{gsrn}_{key}")


def today():
    return dt_util.now().date()


def put(state, day, values, step="PT15M", gsrn=DUMMY_GSRN):
    state.data[(gsrn, day.isoformat(), step)] = values


async def stats(hass, stat=STAT):
    await async_wait_recording_done(hass)
    start = dt_util.utcnow() - timedelta(days=400)
    rows = await hass.async_add_executor_job(
        statistics_during_period, hass, start, None, {stat}, "hour", None, {"sum", "state"}
    )
    return rows.get(stat, [])


def kwh(values):
    return sum(v["v"] for v in values if v.get("v") is not None) / 1000


def standard_data(state, n_today=40):
    t, y = today(), today() - timedelta(days=1)
    td = day_intervals(t, 15)[:n_today]
    yd = day_intervals(y, 15)
    put(state, t, td)
    put(state, y, yd)
    return td, yd


# ---------- happy path ----------

async def test_full_refresh_sensors_and_statistics(hass, mock_service):
    td, yd = standard_data(mock_service)
    coord = await setup_entry(hass, make_entry())
    assert coord.last_update_success
    last = hass.states.get(eid(hass, "last_15min"))
    assert last is not None, [s.entity_id for s in hass.states.async_all("sensor")]
    assert float(last.state) == pytest.approx(td[-1]["v"] / 1000)
    assert last.attributes["unit_of_measurement"] == "kWh"
    assert last.attributes["device_class"] == "energy"
    assert last.attributes["state_class"] == "total"
    assert last.attributes["interval_start"] == datetime.fromisoformat(td[-1]["t"].replace("Z", "+00:00")).isoformat()
    today_s = hass.states.get(eid(hass, "today"))
    yday_s = hass.states.get(eid(hass, "yesterday"))
    assert float(today_s.state) == pytest.approx(round(kwh(td), 3))
    assert float(yday_s.state) == pytest.approx(round(kwh(yd), 3))

    rows = await stats(hass)
    assert len(rows) == 24 + len(td) // 4
    assert rows[-1]["sum"] == pytest.approx(kwh(td) + kwh(yd))
    for r in rows:  # every hour = sum of its four quarters
        start = dt_util.utc_from_timestamp(r["start"])
        quarters = [v["v"] for v in yd + td if start <= datetime.fromisoformat(v["t"].replace("Z", "+00:00")) < start + timedelta(hours=1)]
        assert len(quarters) == 4 and r["state"] == pytest.approx(sum(quarters) / 1000)


async def test_entities_unique_ids_and_device(hass, mock_service):
    standard_data(mock_service)
    entry = make_entry()
    await setup_entry(hass, entry)
    ents = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert len(ents) == 5 and all(e.unique_id.startswith(DUMMY_GSRN) for e in ents)
    assert len({e.device_id for e in ents}) == 1 and ents[0].device_id
    assert eid(hass, "today") == "sensor.tampere_sahko_consumption_today"


async def test_refresh_is_idempotent(hass, mock_service):
    td, yd = standard_data(mock_service)
    coord = await setup_entry(hass, make_entry())
    before = await stats(hass)
    for _ in range(3):
        await coord.async_refresh()
    after = await stats(hass)
    assert [(r["start"], r["sum"]) for r in after] == [(r["start"], r["sum"]) for r in before]
    assert mock_service.calls[LOGIN] == 1  # token reused


async def test_new_hours_append_to_running_sum(hass, mock_service):
    td, yd = standard_data(mock_service, n_today=8)
    coord = await setup_entry(hass, make_entry())
    put(mock_service, today(), day_intervals(today(), 15)[:16])
    await coord.async_refresh()
    rows = await stats(hass)
    full = day_intervals(today(), 15)[:16]
    assert len(rows) == 24 + 4
    assert rows[-1]["sum"] == pytest.approx(kwh(yd) + kwh(full))


# ---------- hourly fallback ----------

async def test_hourly_fallback_for_yesterday(hass, mock_service):
    t, y = today(), today() - timedelta(days=1)
    td = day_intervals(t, 15)[:12]
    yh = day_intervals(y, 60, lambda i, _: 1000 + i)
    put(mock_service, t, td)
    put(mock_service, y, yh, "PT1H")
    await setup_entry(hass, make_entry())
    rows = await stats(hass)
    assert len(rows) == 24 + 3
    assert rows[-1]["sum"] == pytest.approx(kwh(yh) + kwh(td))
    yday_s = hass.states.get(eid(hass, "yesterday"))
    assert float(yday_s.state) == pytest.approx(round(kwh(yh), 3))


async def test_partial_15min_yesterday_filled_from_hourly(hass, mock_service):
    """Yesterday has 15 min data for part of the day only: hourly values fill the rest."""
    t, y = today(), today() - timedelta(days=1)
    put(mock_service, t, day_intervals(t, 15)[:8])
    put(mock_service, y, day_intervals(y, 15)[40:])  # meter switched mid-day
    put(mock_service, y, day_intervals(y, 60), "PT1H")
    await setup_entry(hass, make_entry())
    rows = await stats(hass)
    assert len(rows) == 24 + 2
    yday = hass.states.get(eid(hass, "yesterday"))
    assert yday.attributes["complete"] is True


# ---------- statistics edge cases ----------

async def test_incomplete_hour_imported_once_complete(hass, mock_service):
    t, y = today(), today() - timedelta(days=1)
    yd = day_intervals(y, 15)
    put(mock_service, y, yd)
    td = day_intervals(t, 15)[:24]
    missing = td.pop(9)  # hour 2 has only 3 quarters
    put(mock_service, t, td)
    coord = await setup_entry(hass, make_entry())
    first = await stats(hass)
    assert len(first) == 24 + 5  # hour 2 skipped, hours 3..5 imported
    td.insert(9, missing)  # upstream fills the gap later
    put(mock_service, t, td)
    await coord.async_refresh()
    rows = await stats(hass)
    starts = {dt_util.utc_from_timestamp(r["start"]) for r in rows}
    gap = datetime.fromisoformat(missing["t"].replace("Z", "+00:00")).replace(minute=0)
    assert gap in starts
    assert rows[-1]["sum"] == pytest.approx(kwh(yd) + kwh(td))
    sums = [r["sum"] for r in rows]
    assert sums == sorted(sums)  # running sum stays monotonic


async def test_upstream_correction_is_applied(hass, mock_service):
    td, yd = standard_data(mock_service)
    coord = await setup_entry(hass, make_entry())
    await async_wait_recording_done(hass)
    corrected = [dict(v, v=v["v"] * 2) for v in yd]
    put(mock_service, today() - timedelta(days=1), corrected)
    await coord.async_refresh()
    rows = await stats(hass)
    assert rows[-1]["sum"] == pytest.approx(kwh(td) + kwh(corrected))
    assert len(rows) == 34


async def test_back_to_back_refresh_stays_consistent(hass, mock_service):
    td, yd = standard_data(mock_service)
    coord = await setup_entry(hass, make_entry())
    for _ in range(3):
        await coord.async_refresh()  # no wait for the recorder in between
    rows = await stats(hass)
    assert len(rows) == 34
    assert rows[-1]["sum"] == pytest.approx(kwh(td) + kwh(yd))


async def test_window_rewrite_keeps_older_history(hass, mock_service):
    """Rows before the fetched window keep their sums; the window continues from them."""
    td, yd = standard_data(mock_service)
    coord = await setup_entry(hass, make_entry())
    await async_wait_recording_done(hass)
    # Next day: what was "yesterday" drops out of the window.
    old_rows = await stats(hass)
    y = today() - timedelta(days=1)
    first_window_hour = min(dt_util.utc_from_timestamp(r["start"]) for r in old_rows if dt_util.as_local(dt_util.utc_from_timestamp(r["start"])).date() == today())
    from custom_components.tampere_sahko import build_hours
    complete, _ = build_hours([(datetime.fromisoformat(v["t"].replace("Z", "+00:00")), v["v"] / 1000) for v in td], [])
    await coord._import_statistics(complete)
    rows = await stats(hass)
    assert len(rows) == 34
    assert rows[-1]["sum"] == pytest.approx(kwh(td) + kwh(yd))
    assert dt_util.utc_from_timestamp(rows[24]["start"]) == first_window_hour


async def test_duplicate_and_out_of_order_intervals(hass, mock_service):
    t, y = today(), today() - timedelta(days=1)
    td = day_intervals(t, 15)[:8]
    dup_same = td + [dict(td[0])]
    dup_diff = dup_same + [dict(td[1], v=999)]
    put(mock_service, t, list(reversed(dup_diff)))
    yd = day_intervals(y, 15)
    put(mock_service, y, yd)
    await setup_entry(hass, make_entry())
    rows = await stats(hass)
    # duplicates collapse to one value per interval (the last one sent)
    h0 = [r for r in rows if dt_util.utc_from_timestamp(r["start"]) == datetime.fromisoformat(td[0]["t"].replace("Z", "+00:00"))][0]
    assert h0["state"] == pytest.approx(sum(v["v"] for v in td[:4]) / 1000)
    assert len(rows) == 24 + 2


async def test_null_negative_and_huge_values(hass, mock_service, caplog):
    t, y = today(), today() - timedelta(days=1)
    td = day_intervals(t, 15)[:8]
    td[0]["v"] = None
    td[1]["v"] = -5000
    td[5]["v"] = 10**9
    put(mock_service, t, td)
    put(mock_service, y, day_intervals(y, 15))
    await setup_entry(hass, make_entry())
    rows = await stats(hass)
    # null, negative and absurd values are skipped: hours 0 and 1 stay incomplete
    assert len(rows) == 24
    assert "skipped 2 invalid values" in caplog.text


# ---------- DST (Europe/Helsinki) ----------

@pytest.mark.parametrize("day,hours", [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25), (date(2026, 1, 31), 24), (date(2026, 2, 1), 24)])
async def test_dst_days_parse_and_bucket(hass, mock_service, day, hours):
    vals = day_intervals(day, 15, lambda i, _: 10 + i)
    put(mock_service, day, vals)
    client = OmaNrgClient(new_session(hass), DUMMY_GSRN, DUMMY_EMAIL, DUMMY_PASSWORD)
    pts = await client.async_day(day)
    assert len(pts) == hours * 4
    assert {dt_util.as_local(t).date() for t, _ in pts} == {day}
    assert sum(v for _, v in pts) == pytest.approx(kwh(vals))
    buckets = {t.replace(minute=0) for t, _ in pts}
    assert len(buckets) == hours


async def test_naive_timestamps_in_repeated_autumn_hour_collide(hass, mock_service):
    """If the service ever sent naive local times, the repeated 03:xx hour would collide."""
    day = date(2026, 10, 25)
    vals = day_intervals(day, 15, lambda i, _: 10 + i)
    naive = [{"t": dt_util.as_local(datetime.fromisoformat(v["t"].replace("Z", "+00:00"))).strftime("%Y-%m-%dT%H:%M:%S"), "v": v["v"]} for v in vals]
    put(mock_service, day, naive)
    client = OmaNrgClient(new_session(hass), DUMMY_GSRN, DUMMY_EMAIL, DUMMY_PASSWORD)
    pts = await client.async_day(day)
    assert len({t for t, _ in pts}) == 96  # 100 values, only 96 distinct instants


# ---------- auth ----------

async def test_expiring_data_token_renews_from_session(hass, mock_service):
    standard_data(mock_service)
    mock_service.data_token_ttl = 60  # under the 5 min refresh margin
    coord = await setup_entry(hass, make_entry())
    await coord.async_refresh()
    assert mock_service.calls[LOGIN] == 1  # the password is used once
    assert coord.client.session_renewals == 3  # every other data token came from the session
    assert coord.client.password_logins == 1


async def test_stale_data_token_relogs_once(hass, mock_service):
    standard_data(mock_service)
    coord = await setup_entry(hass, make_entry())
    mock_service.data_tokens.clear()
    mock_service.issued.clear()
    await coord.async_refresh()
    assert coord.last_update_success
    assert mock_service.calls[LOGIN] == 1  # renewed from the web session, no password
    assert coord.client.session_renewals == 1
    assert not hass.config_entries.flow.async_progress_by_handler("tampere_sahko")


async def test_expired_session_falls_back_to_password(hass, mock_service):
    standard_data(mock_service)
    coord = await setup_entry(hass, make_entry())
    mock_service.data_tokens.clear()
    mock_service.sessions.clear()  # web session ended on the server
    await coord.async_refresh()
    assert coord.last_update_success
    assert mock_service.calls[LOGIN] == 2
    assert coord.client.password_logins == 2 and coord.client.session_renewals == 0


async def test_session_cookie_lifetime_recorded_without_value(hass, mock_service):
    standard_data(mock_service)
    mock_service.session_max_age = 1209600  # 14 days
    entry = make_entry()
    coord = await setup_entry(hass, entry)
    info = coord.client.session_cookies["applications_token"]
    assert info == {"expires": None, "max_age": "1209600", "httponly": True}
    from custom_components.tampere_sahko.diagnostics import async_get_config_entry_diagnostics
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["session_cookies"] == coord.client.session_cookies
    assert diag["password_logins"] == 1
    assert not any(v in repr(diag) for v in mock_service.sessions)


async def test_password_changed_starts_reauth_and_stops_polling(hass, mock_service):
    standard_data(mock_service)
    entry = make_entry()
    coord = await setup_entry(hass, entry)
    mock_service.password = "changed"
    mock_service.data_tokens.clear()
    mock_service.issued.clear()
    mock_service.sessions.clear()
    logins = mock_service.calls[LOGIN]
    await coord.async_refresh()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler("tampere_sahko")
    assert any(f["context"]["source"] == SOURCE_REAUTH for f in flows)
    assert mock_service.calls[LOGIN] - logins == 1
    assert coord._unsub_refresh is None  # HA stops polling after an auth failure
    # a rejected password is not retried within the same poll
    coord.client._token = coord.client._data_token = None
    logins = mock_service.calls[LOGIN]
    await coord.async_refresh()
    assert mock_service.calls[LOGIN] - logins == 1


async def test_fresh_token_refused_is_not_reauth(hass, mock_service):
    standard_data(mock_service)
    mock_service.fail[METER] = [401] * 10
    coord = await setup_entry(hass, make_entry())
    assert not coord.last_update_success
    assert not hass.config_entries.flow.async_progress_by_handler("tampere_sahko")


async def test_gateway_error_retried(hass, mock_service):
    standard_data(mock_service)
    mock_service.fail[METER] = [503]
    coord = await setup_entry(hass, make_entry())
    assert coord.last_update_success and mock_service.calls[METER] == 3


async def test_one_day_failing_keeps_the_other(hass, mock_service):
    td, yd = standard_data(mock_service)
    mock_service.fail[METER] = [503, 503]  # today fails twice, yesterday works
    coord = await setup_entry(hass, make_entry())
    assert coord.last_update_success
    assert len(await stats(hass)) == 24


@pytest.mark.parametrize("body", ["<html>maintenance</html>", '{"months": [{"hourly_values": [{"v": 1}]}]}', '{"months": "x"}', "[]"])
async def test_malformed_data_responses(hass, mock_service, body, caplog):
    standard_data(mock_service)
    mock_service.raw[METER] = body
    coord = await setup_entry(hass, make_entry())
    st = hass.states.get(eid(hass, "today"))
    unexpected = "Unexpected error fetching" in caplog.text
    assert not unexpected  # handled as ApiError, no traceback
    if "hourly_values" in body:  # entry without "t": skipped, day simply has no data
        assert coord.last_update_success and "skipped 1 invalid values" in caplog.text
    else:
        assert not coord.last_update_success
        assert st.state == STATE_UNAVAILABLE


# ---------- lifecycle ----------

async def test_unload_closes_session(hass, mock_service):
    standard_data(mock_service)
    entry = make_entry()
    coord = await setup_entry(hass, entry)
    session = coord.client._session
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert session.closed  # HA closes sessions created during entry setup


async def test_reload_many_times(hass, mock_service):
    standard_data(mock_service)
    entry = make_entry()
    await setup_entry(hass, entry)
    for _ in range(5):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    rows = await stats(hass)
    assert len(rows) == 24 + 10  # no duplicates after reloads
    assert mock_service.calls[LOGIN] == 6  # one login per load


async def test_two_entries(hass, mock_service):
    mock_service.gsrns = [DUMMY_GSRN, OTHER_GSRN]
    for g in (DUMMY_GSRN, OTHER_GSRN):
        put(mock_service, today(), day_intervals(today(), 15)[:8], gsrn=g)
        put(mock_service, today() - timedelta(days=1), day_intervals(today() - timedelta(days=1), 15), gsrn=g)
    await setup_entry(hass, make_entry(DUMMY_GSRN))
    await setup_entry(hass, make_entry(OTHER_GSRN))
    assert len(await stats(hass)) == 26
    assert len(await stats(hass, f"tampere_sahko:consumption_{OTHER_GSRN}")) == 26


async def test_long_run_no_growth(hass, mock_service):
    import gc

    import aiohttp
    standard_data(mock_service)
    coord = await setup_entry(hass, make_entry())
    for _ in range(200):
        await coord.async_refresh()
    gc.collect()
    sessions = [o for o in gc.get_objects() if isinstance(o, aiohttp.ClientSession) and not o.closed]
    assert mock_service.calls[LOGIN] == 1
    assert len(sessions) <= 2  # the entry's own + harness


# ---------- security ----------

async def test_no_secrets_in_logs(hass, mock_service, caplog):
    caplog.set_level(logging.DEBUG, logger="custom_components.tampere_sahko")
    standard_data(mock_service)
    coord = await setup_entry(hass, make_entry())
    mock_service.fail[METER] = [500, 401, 503, 503]
    mock_service.fail["/api/customerships"] = [500]
    mock_service.data_tokens.clear()
    await coord.async_refresh()
    mock_service.password = "x"
    mock_service.issued.clear()
    await coord.async_refresh()
    text = caplog.text
    tokens = mock_service.issued | mock_service.data_tokens
    assert DUMMY_PASSWORD not in text
    assert DUMMY_EMAIL not in text
    assert not any(t in text for t in tokens)
    for line in text.splitlines():
        if DUMMY_GSRN in line:
            print("\nGSRN LOG LINE:", line[:200])


async def test_redirect_does_not_leak_bearer(hass, mock_service, other_origin):
    standard_data(mock_service)
    mock_service.redirect_data_to = other_origin
    await setup_entry(hass, make_entry())
    other = [h for host, h in mock_service.seen_auth_headers if host == other_origin.removeprefix("http://")]
    assert other, "redirect was not followed"
    print(f"\nAuthorization sent to other origin: {other}")
    assert all(not h for h in other), "bearer token forwarded to another origin"


async def test_diagnostics_redacted(hass, mock_service):
    from custom_components.tampere_sahko.diagnostics import async_get_config_entry_diagnostics
    standard_data(mock_service)
    entry = make_entry()
    await setup_entry(hass, entry)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = repr(diag)
    for secret in (DUMMY_PASSWORD, DUMMY_EMAIL, DUMMY_GSRN, *mock_service.issued, *mock_service.data_tokens):
        assert secret not in text
    assert diag["last_update_success"] is True and diag["has_login_token"] is True


async def test_old_metering_point_not_matched(hass, mock_service):
    mock_service.old_gsrns = [OTHER_GSRN]
    client = OmaNrgClient(new_session(hass), OTHER_GSRN, DUMMY_EMAIL, DUMMY_PASSWORD)
    assert await client.async_validate() is False
