"""Sensors: latest 15 minute consumption, daily totals and data freshness."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import ConsumptionCoordinator, TampereSahkoConfigEntry
from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TampereSahkoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    c = entry.runtime_data
    async_add_entities([Last15Min(c), TodayTotal(c), YesterdayTotal(c), LatestDataTime(c), DataDelay(c)])


class _Base(CoordinatorEntity[ConsumptionCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _key = ""

    def __init__(self, coordinator: ConsumptionCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.gsrn}_{self._key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.gsrn)},
            name="Tampere Sähkö",
            manufacturer="Tampereen Sähköverkko",
            model="Metering point",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def _data(self) -> dict[str, Any]:
        return self.coordinator.data or {}

    @property
    def _last(self) -> tuple[datetime, float] | None:
        return self._data.get("last")

    @property
    def _end(self) -> datetime | None:
        last = self._last
        return last[0] + timedelta(minutes=15) if last else None


class Last15Min(_Base):
    _key = "last_15min"
    _attr_translation_key = "last_15min"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    # Each value is the energy of one 15 min interval, so it "resets" at the start of every interval.
    _attr_state_class = SensorStateClass.TOTAL

    @property
    def native_value(self) -> float | None:
        last = self._last
        return round(last[1], 4) if last else None

    @property
    def last_reset(self) -> datetime | None:
        last = self._last
        return last[0] if last else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        last = self._last
        return {"interval_start": last[0].isoformat()} if last else {}


class TodayTotal(_Base):
    _key = "today"
    _attr_translation_key = "today"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL

    @property
    def native_value(self) -> float | None:
        return round(self._data["today"], 3) if "today" in self._data else None

    @property
    def last_reset(self) -> datetime:
        return dt_util.start_of_local_day()


class YesterdayTotal(_Base):
    _key = "yesterday"
    _attr_translation_key = "yesterday"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL

    @property
    def native_value(self) -> float | None:
        return round(self._data["yesterday"], 3) if "yesterday" in self._data else None

    @property
    def last_reset(self) -> datetime:
        return dt_util.start_of_local_day() - timedelta(days=1)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        # The service lags several hours: early in the day yesterday is still incomplete.
        return {"complete": bool(self._data.get("yesterday_complete"))}


class LatestDataTime(_Base):
    _key = "latest_data"
    _attr_translation_key = "latest_data"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        return self._end


class DataDelay(_Base):
    """Minutes between now and the end of the newest interval, updated on each poll."""

    _key = "data_delay"
    _attr_translation_key = "data_delay"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> int | None:
        end = self._end
        return max(0, round((dt_util.utcnow() - end).total_seconds() / 60)) if end else None
