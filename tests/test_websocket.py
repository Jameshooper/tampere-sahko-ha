"""The read-only 15 minute command the Koti page uses."""
from __future__ import annotations

from datetime import timedelta

from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.tampere_sahko.const import DOMAIN

from .conftest import make_entry, setup_entry
from .mock_omanrg import DUMMY_GSRN
from .test_coordinator import standard_data, today


def _ask(start, end, **extra):
    return {
        "type": "tampere_sahko/intervals",
        "start": start.isoformat(),
        "end": end.isoformat(),
        **extra,
    }


async def test_intervals_returns_points_in_range(hass, hass_ws_client, mock_service):
    standard_data(mock_service)
    await setup_entry(hass, make_entry())
    day = dt_util.as_utc(dt_util.start_of_local_day(today() - timedelta(days=1)))
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(_ask(day, day + timedelta(days=2)))
    reply = await client.receive_json()

    assert reply["success"]
    rows = reply["result"]["intervals"]
    assert len(rows) == 96 + 40
    assert rows[0] == [day.strftime("%Y-%m-%dT%H:%M:%SZ"), 0.1]
    assert rows == sorted(rows)
    last_start = dt_util.parse_datetime(rows[-1][0])
    assert reply["result"]["latest_end"] == (last_start + timedelta(minutes=15)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


async def test_intervals_range_over_40_days_is_rejected(hass, hass_ws_client):
    assert await async_setup_component(hass, DOMAIN, {})
    start = dt_util.utcnow()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(_ask(start, start + timedelta(days=41)))
    reply = await client.receive_json()

    assert not reply["success"]
    assert reply["error"]["code"] == "invalid_format"


async def test_intervals_unknown_gsrn_is_not_found(hass, hass_ws_client, mock_service):
    standard_data(mock_service)
    await setup_entry(hass, make_entry())
    start = dt_util.utcnow()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(_ask(start - timedelta(days=1), start, gsrn="nope"))
    reply = await client.receive_json()

    assert not reply["success"]
    assert reply["error"]["code"] == "not_found"


async def test_intervals_without_entries_is_empty_with_null_latest_end(hass, hass_ws_client):
    assert await async_setup_component(hass, DOMAIN, {})
    start = dt_util.utcnow()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(_ask(start - timedelta(days=1), start))
    reply = await client.receive_json()

    assert reply["success"]
    assert reply["result"] == {"intervals": [], "latest_end": None}
