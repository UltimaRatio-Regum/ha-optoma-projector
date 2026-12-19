"""Power switch (polled)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SETTING_POWER
from .coordinator import OptomaConfigEntry
from .entity import OptomaEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OptomaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the power switch."""
    async_add_entities([OptomaPowerSwitch(entry.runtime_data, "power")])


class OptomaPowerSwitch(OptomaEntity, SwitchEntity):
    """Projector power. State comes from polling ~XX124."""

    _attr_device_class = SwitchDeviceClass.SWITCH

    @property
    def is_on(self) -> bool | None:
        """Polled power state."""
        return self.coordinator.data.power

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Power on."""
        await self.coordinator.async_write_label(SETTING_POWER, "On")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Power off (the projector cools down before standby)."""
        await self.coordinator.async_write_label(SETTING_POWER, "Off")

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()
