"""Tampere Sähkö 15-minute consumption."""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData

try:  # newer HA requires mean_type (and unit_class)
    from homeassistant.components.recorder.models import StatisticMeanType
except ImportError:  # older HA
    StatisticMeanType = None
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import ApiError, AuthError, OmaNrgClient, new_session
from .const import BACKFILL_DAYS, CONF_EMAIL, CONF_GSRN, CONF_PASSWORD, DOMAIN, SCAN_INTERVAL_MINUTES

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]


class ConsumptionCoordinator(DataUpdateCoordinator):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass, _LOGGER, name=DOMAIN,
            update_interval=timedelta(minutes=SCAN_INTERVAL_MINUTES),
        )
        self.gsrn = entry.data[CONF_GSRN]
        self.client = OmaNrgClient(
            new_session(hass),
            self.gsrn, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD],
        )
        self.statistic_id = f"{DOMAIN}:consumption_{self.gsrn}"

    async def _async_update_data(self):
        today = dt_util.now().date()
        points, hourly, failed = [], [], 0
        for i in range(0, BACKFILL_DAYS + 1):  # newest day first
            day = today - timedelta(days=i)
            try:
                day_points = await self.client.async_day(day)
                if not day_points and day < today:
                    # No 15 min data for that day (e.g. before the smart meter started
                    # reporting it): hourly values still fill the Energy dashboard.
                    day_hours = await self.client.async_day(day, "PT1H")
                    _LOGGER.debug("Day %s: no 15 min data, %d hourly values", day, len(day_hours))
                    hourly += day_hours
                points += day_points
                _LOGGER.debug(
                    "Day %s: %d intervals, first=%s last=%s",
                    day, len(day_points),
                    day_points[0][0] if day_points else None,
                    day_points[-1][0] if day_points else None,
                )
            except AuthError as err:
                raise ConfigEntryAuthFailed from err
            except ApiError as err:
                failed += 1
                _LOGGER.warning("Could not read %s: %s", day, err)
        if failed == BACKFILL_DAYS + 1:
            raise UpdateFailed("no day could be read")
        points = sorted(set(points))
        hourly = sorted(set(hourly))
        _LOGGER.debug("Total %d intervals, %d hourly; today=%s", len(points), len(hourly), today)
        if points or hourly:
            await self._import_statistics(points, hourly)
        both = points + hourly
        today_kwh = sum(v for t, v in both if dt_util.as_local(t).date() == today)
        yday = today - timedelta(days=1)
        yday_kwh = sum(v for t, v in both if dt_util.as_local(t).date() == yday)
        return {
            "last": points[-1] if points else None,
            "today": today_kwh,
            "yesterday": yday_kwh,
            "yesterday_complete": any(dt_util.as_local(t).date() == yday for t, _ in both),
        }

    def _metadata(self) -> StatisticMetaData:
        return _metadata_for(self.gsrn, self.statistic_id)

    async def _import_statistics(self, points, hourly=()) -> None:
        """Import 15 min usage; statistics are hourly buckets, so keep a running sum."""
        last = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, self.statistic_id, True, {"sum"}
        )
        base_sum, base_start = 0.0, None
        if last.get(self.statistic_id):
            row = last[self.statistic_id][0]
            base_sum = row["sum"] or 0.0
            base_start = dt_util.utc_from_timestamp(row["start"])
        # Hourly statistic rows (HA's minimum bucket); sensor keeps the 15 min value.
        hours: dict = {}
        counts: dict = {}
        for ts, kwh in points:
            h = ts.replace(minute=0, second=0, microsecond=0)
            hours[h] = hours.get(h, 0.0) + kwh
            counts[h] = counts.get(h, 0) + 1
        for ts, kwh in hourly:  # whole-hour values from days without 15 min data
            h = ts.replace(minute=0, second=0, microsecond=0)
            if h not in hours:
                hours[h], counts[h] = kwh, 4
        stats, running = [], base_sum
        for start in sorted(hours):
            if counts[start] < 4:  # hour not complete yet: import it on a later refresh
                continue
            if base_start and start <= base_start:
                continue
            running += hours[start]
            stats.append(StatisticData(start=start, state=hours[start], sum=running))
        if stats:
            async_add_external_statistics(
                self.hass,
                self._metadata(),
                stats,
            )


def _metadata_for(gsrn: str, statistic_id: str) -> StatisticMetaData:
    meta = StatisticMetaData(
        has_mean=False, has_sum=True, name=f"Tampere Sähkö {gsrn}",
        source=DOMAIN, statistic_id=statistic_id,
        unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    )
    if StatisticMeanType is not None:
        meta["mean_type"] = StatisticMeanType.NONE
        meta["unit_class"] = "energy"
    return meta


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator = ConsumptionCoordinator(hass, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # The data endpoint can take minutes: never hold up setup, Home Assistant cancels it.
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), f"{DOMAIN} first refresh"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)
    return ok
