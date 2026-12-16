"""Read-only WebSocket command: the quarter-hours the last poll fetched."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import CONF_GSRN, DOMAIN

MAX_DAYS = 40
_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


@websocket_api.websocket_command(
    {
        vol.Required("type"): "tampere_sahko/intervals",
        vol.Required("start"): str,
        vol.Required("end"): str,
        vol.Optional("gsrn"): str,
    }
)
@websocket_api.async_response
async def ws_intervals(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return the fetched 15 minute consumption with start in [start, end)."""
    start = dt_util.parse_datetime(msg["start"])
    end = dt_util.parse_datetime(msg["end"])
    if start is None or end is None or end < start or end - start > timedelta(days=MAX_DAYS):
        connection.send_error(
            msg["id"],
            websocket_api.ERR_INVALID_FORMAT,
            f"start and end must be timestamps at most {MAX_DAYS} days apart",
        )
        return
    entries = [e for e in hass.config_entries.async_entries(DOMAIN) if hasattr(e, "runtime_data")]
    if "gsrn" in msg:
        entries = [e for e in entries if e.data.get(CONF_GSRN) == msg["gsrn"]]
        if not entries:
            connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "no such metering point")
            return
    if not entries:
        connection.send_result(msg["id"], {"intervals": [], "latest_end": None})
        return
    data = entries[0].runtime_data.data or {}
    start, end = dt_util.as_utc(start), dt_util.as_utc(end)
    rows = [
        [ts.astimezone(dt_util.UTC).strftime(_FORMAT), round(kwh, 5)]
        for ts, kwh in data.get("points", [])
        if start <= ts < end
    ]
    last = data.get("last")
    connection.send_result(
        msg["id"],
        {
            "intervals": rows,
            "latest_end": (last[0] + timedelta(minutes=15)).astimezone(dt_util.UTC).strftime(_FORMAT)
            if last
            else None,
        },
    )


def async_register_commands(hass: HomeAssistant) -> None:
    """Register the command once."""
    flag = f"{DOMAIN}_websocket"
    if not hass.data.get(flag):
        websocket_api.async_register_command(hass, ws_intervals)
        hass.data[flag] = True
