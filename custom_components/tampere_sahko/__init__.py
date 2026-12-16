"""Tampere Sähkö 15-minute consumption."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import ApiError, AuthError, OmaNrgClient, new_session
from .const import (
    BACKFILL_DAYS,
    CONF_EMAIL,
    CONF_GSRN,
    CONF_PASSWORD,
    DOMAIN,
    SCAN_INTERVAL_MINUTES,
)
from .websocket import async_register_commands

try:  # newer HA requires mean_type (and unit_class)
    from homeassistant.components.recorder.models import StatisticMeanType
except ImportError:  # older HA
    StatisticMeanType = None  # type: ignore[assignment,misc]

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]

type TampereSahkoConfigEntry = ConfigEntry[ConsumptionCoordinator]

Points = list[tuple[datetime, float]]


def _hour(ts: datetime) -> datetime:
    return ts.replace(minute=0, second=0, microsecond=0)


def _local_day_hours(day: date) -> list[datetime]:
    """UTC start of every hour of a local day (23, 24 or 25 of them)."""
    start = dt_util.start_of_local_day(day)
    end = dt_util.start_of_local_day(day + timedelta(days=1))
    out, t = [], dt_util.as_utc(start)
    while t < dt_util.as_utc(end):
        out.append(t)
        t += timedelta(hours=1)
    return out


def build_hours(points: Points, hourly: Points) -> tuple[dict[datetime, float], dict[datetime, float]]:
    """Hourly energy from 15 min points, filled from hourly values where quarters are missing.

    Returns (complete hours, partial hours). Partial hours have 1-3 quarters and no
    hourly value; they count towards today's total but are not imported yet.
    """
    sums: dict[datetime, float] = {}
    counts: dict[datetime, int] = {}
    for ts, kwh in points:
        h = _hour(ts)
        sums[h] = sums.get(h, 0.0) + kwh
        counts[h] = counts.get(h, 0) + 1
    complete = {h: v for h, v in sums.items() if counts[h] >= 4}
    for ts, kwh in hourly:
        h = _hour(ts)
        if h not in complete:
            complete[h] = kwh
    partial = {h: v for h, v in sums.items() if h not in complete}
    return complete, partial


class ConsumptionCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    config_entry: TampereSahkoConfigEntry

    def __init__(self, hass: HomeAssistant, entry: TampereSahkoConfigEntry) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN,
            update_interval=timedelta(minutes=SCAN_INTERVAL_MINUTES),
        )
        self.gsrn: str = entry.data[CONF_GSRN]
        self.client = OmaNrgClient(
            new_session(hass),
            self.gsrn, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD],
        )
        self.statistic_id = f"{DOMAIN}:consumption_{self.gsrn}"

    async def _async_update_data(self) -> dict[str, Any]:
        today = dt_util.now().date()
        points: Points = []
        hourly: Points = []
        failed = 0
        for i in range(0, BACKFILL_DAYS + 1):  # newest day first
            day = today - timedelta(days=i)
            try:
                day_points = await self.client.async_day(day)
                _LOGGER.debug(
                    "Day %s: %d intervals, first=%s last=%s",
                    day, len(day_points),
                    day_points[0][0] if day_points else None,
                    day_points[-1][0] if day_points else None,
                )
                points += day_points
                if day < today and len(day_points) < 4 * len(_local_day_hours(day)):
                    # Past day without full 15 min data (e.g. before the smart meter
                    # reported it, or a meter change): fill the missing hours from
                    # hourly values.
                    day_hours = await self.client.async_day(day, "PT1H")
                    _LOGGER.debug("Day %s: %d hourly values for the missing hours", day, len(day_hours))
                    hourly += day_hours
            except AuthError as err:
                raise ConfigEntryAuthFailed from err
            except ApiError as err:
                failed += 1
                _LOGGER.warning("Could not read %s: %s", day, err)
        if failed == BACKFILL_DAYS + 1:
            raise UpdateFailed("no day could be read")

        points.sort()
        complete, partial = build_hours(points, hourly)
        _LOGGER.debug(
            "Total %d intervals, %d complete hours, %d partial hours; today=%s",
            len(points), len(complete), len(partial), today,
        )
        if complete:
            await self._import_statistics(complete)

        def day_total(day: date) -> float:
            return sum(v for h, v in (complete | partial).items() if dt_util.as_local(h).date() == day)

        yday = today - timedelta(days=1)
        return {
            "points": points,
            "last": points[-1] if points else None,
            "today": day_total(today),
            "yesterday": day_total(yday),
            "yesterday_complete": all(h in complete for h in _local_day_hours(yday)),
        }

    async def _import_statistics(self, hours: dict[datetime, float]) -> None:
        """Write hourly rows for the fetched window, recomputing its running sum.

        Every poll rewrites the window from the sum just before it, so hours that were
        incomplete earlier and values corrected upstream are picked up, and repeated
        imports never double count. Rows already stored in or after the window that
        this poll did not see are kept with their stored value.
        """
        first = min(hours)
        sid = self.statistic_id
        recorder = get_instance(self.hass)

        def rows_between(start: datetime, end: datetime | None) -> list[Any]:
            result = statistics_during_period(
                self.hass, start, end, {sid}, "hour", None, {"state", "sum"}
            )
            return list(result.get(sid, []))

        rows = await recorder.async_add_executor_job(rows_between, first - timedelta(days=2), None)
        start_of = lambda r: dt_util.utc_from_timestamp(r["start"])  # noqa: E731
        before = [r for r in rows if start_of(r) < first]
        if not before:  # nothing close before the window: look further back once
            before = await recorder.async_add_executor_job(
                rows_between, first - timedelta(days=400), first - timedelta(days=2)
            )
        base = (before[-1]["sum"] or 0.0) if before else 0.0
        stored = {start_of(r): r for r in rows if start_of(r) >= first}

        merged = {h: (r["state"] or 0.0) for h, r in stored.items()}
        merged.update(hours)
        stats, running = [], base
        changed = False
        for start in sorted(merged):
            running += merged[start]
            old = stored.get(start)
            if old is None or abs((old["sum"] or 0) - running) > 1e-9 or abs((old["state"] or 0) - merged[start]) > 1e-9:
                changed = True
            stats.append(StatisticData(start=start, state=merged[start], sum=running))
        if changed:
            async_add_external_statistics(self.hass, _metadata_for(self.gsrn, sid), stats)


def _metadata_for(gsrn: str, statistic_id: str) -> StatisticMetaData:
    meta: dict[str, Any] = {
        "has_mean": False, "has_sum": True, "name": f"Tampere Sähkö {gsrn}",
        "source": DOMAIN, "statistic_id": statistic_id,
        "unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
    }
    if StatisticMeanType is not None:
        meta["mean_type"] = StatisticMeanType.NONE
        meta["unit_class"] = "energy"
    return StatisticMetaData(**meta)  # type: ignore[typeddict-item]


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    async_register_commands(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TampereSahkoConfigEntry) -> bool:
    coordinator = ConsumptionCoordinator(hass, entry)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # The data endpoint can be slow: never hold up setup, Home Assistant cancels it.
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), f"{DOMAIN} first refresh"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TampereSahkoConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
