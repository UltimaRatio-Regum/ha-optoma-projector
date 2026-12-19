"""Sensors: lamp hours (polled hourly), info string, model and serial."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import OptomaConfigEntry, OptomaCoordinator
from .entity import OptomaEntity, device_info
from .protocol import OptomaError


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OptomaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            OptomaLampHoursSensor(coordinator, "lamp_hours"),
            OptomaInfoSensor(coordinator),
            OptomaStaticSensor(coordinator, "model_name", coordinator.static.model),
            OptomaStaticSensor(coordinator, "serial_number", coordinator.static.serial),
        ]
    )


class OptomaLampHoursSensor(OptomaEntity, SensorEntity):
    """Total light-source hours; the coordinator reads it at most once an hour."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> int | None:
        """Hours from the last hourly read."""
        return self.coordinator.data.lamp_hours


class _OptomaUnpolledSensor(SensorEntity):
    """Not polled and not tied to the coordinator's availability."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: OptomaCoordinator, key: str) -> None:
        self.coordinator = coordinator
        base = coordinator.config_entry.unique_id or coordinator.config_entry.entry_id
        self._attr_unique_id = f"{base}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = device_info(coordinator)


class OptomaInfoSensor(_OptomaUnpolledSensor):
    """~XX150 1 info string, decoded into attributes.

    Read at setup only; refresh on demand with homeassistant.update_entity.
    """

    def __init__(self, coordinator: OptomaCoordinator) -> None:
        """Init."""
        super().__init__(coordinator, "info")

    @property
    def native_value(self) -> str | None:
        """Raw info string."""
        info = self.coordinator.static.info
        return info.raw if info else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Decoded fields: power, hours, source, firmware, display mode."""
        info = self.coordinator.static.info
        if info is None:
            return None
        coordinator = self.coordinator
        return {
            "power": {True: "On", False: "Off"}.get(info.power),
            "lamp_hours": info.hours,
            "source": coordinator.source.label_for_read(info.source_code)
            or info.source_code,
            "firmware": info.firmware,
            "display_mode": coordinator.mode.label_for_read(info.mode_code)
            or info.mode_code,
        }

    async def async_update(self) -> None:
        """Called by homeassistant.update_entity."""
        try:
            await self.coordinator.async_read_info()
        except OptomaError as err:
            raise HomeAssistantError(f"Could not read info: {err}") from err


class OptomaStaticSensor(_OptomaUnpolledSensor):
    """Model name / serial number, read once at setup."""

    def __init__(self, coordinator: OptomaCoordinator, key: str, value: str | None) -> None:
        """Init."""
        super().__init__(coordinator, key)
        self._attr_native_value = value
