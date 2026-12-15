"""Sensor: latest 15 minute consumption."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfEnergy
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([Last15Min(hass.data[DOMAIN][entry.entry_id])])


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
