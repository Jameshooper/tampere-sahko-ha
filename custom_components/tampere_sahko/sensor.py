"""Sensor: latest 15 minute consumption."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfEnergy
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from datetime import timedelta

from homeassistant.const import UnitOfTime
from homeassistant.util import dt as dt_util

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    c = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([Last15Min(c), TodayTotal(c), YesterdayTotal(c), LatestDataTime(c), DataDelay(c)])


class Last15Min(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _attr_name = "Consumption (last 15 min)"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    # Each value is the energy of one 15 min interval, so it "resets" at the start of every interval.
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.gsrn}_last_15min"

    @property
    def native_value(self):
        last = (self.coordinator.data or {}).get("last")
        return round(last[1], 4) if last else None

    @property
    def last_reset(self):
        last = (self.coordinator.data or {}).get("last")
        return last[0] if last else None

    @property
    def extra_state_attributes(self):
        last = (self.coordinator.data or {}).get("last")
        return {"interval_start": last[0].isoformat()} if last else {}


class _Base(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _key = ""

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.gsrn}_{self._key}"

    @property
    def _data(self):
        return self.coordinator.data or {}

    @property
    def _end(self):
        last = self._data.get("last")
        return last[0] + timedelta(minutes=15) if last else None


class TodayTotal(_Base):
    _key = "today"
    _attr_name = "Consumption today"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL

    @property
    def native_value(self):
        return round(self._data["today"], 3) if "today" in self._data else None

    @property
    def last_reset(self):
        return dt_util.start_of_local_day()


class YesterdayTotal(_Base):
    _key = "yesterday"
    _attr_name = "Consumption yesterday"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL

    @property
    def native_value(self):
        if not self._data.get("yesterday_complete"):
            return None
        return round(self._data["yesterday"], 3)

    @property
    def last_reset(self):
        return dt_util.start_of_local_day() - timedelta(days=1)


class LatestDataTime(_Base):
    _key = "latest_data"
    _attr_name = "Latest data time"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self):
        return self._end


class DataDelay(_Base):
    """Minutes between now and the end of the newest interval, updated on each poll."""

    _key = "data_delay"
    _attr_name = "Data delay"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self):
        end = self._end
        return max(0, round((dt_util.utcnow() - end).total_seconds() / 60)) if end else None
