"""Remote entity: Home Assistant's standard way to send key presses.

Use remote.send_command in scripts and automations, e.g.
    action: remote.send_command
    target: {entity_id: remote.optoma_projector}
    data: {command: [Menu, Down, Enter], delay_secs: 0.5}
Key names (and aliases) come from the Remote setting in optoma-commands.json
and match case-insensitively, ignoring punctuation: "volume-up" == "VolumeUp".
The remote-key select's options list every key.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

from homeassistant.components.remote import (
    ATTR_DELAY_SECS,
    ATTR_NUM_REPEATS,
    DEFAULT_DELAY_SECS,
    RemoteEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SETTING_POWER
from .coordinator import OptomaConfigEntry
from .entity import OptomaEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OptomaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the remote."""
    async_add_entities([OptomaRemote(entry.runtime_data, "remote")])


class OptomaRemote(OptomaEntity, RemoteEntity):
    """Sends simulated remote-control keys (~XX140 n).

    Hidden by default: it exists for remote.send_command in scripts, and its
    built-in on/off toggle (every remote entity has one) duplicates the Power
    switch on dashboards. Still fully usable in scripts while hidden.
    """

    _attr_entity_registry_visible_default = False

    @property
    def is_on(self) -> bool | None:
        """Mirrors projector power."""
        return self.coordinator.data.power

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Power on."""
        await self.coordinator.async_write_label(SETTING_POWER, "On")

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Power off."""
        await self.coordinator.async_write_label(SETTING_POWER, "Off")

    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        """Send keys in order, num_repeats times, delay_secs apart."""
        repeats = kwargs.get(ATTR_NUM_REPEATS, 1)
        delay = kwargs.get(ATTR_DELAY_SECS, DEFAULT_DELAY_SECS)
        first = True
        for _ in range(repeats):
            for key in command:
                if not first:
                    await asyncio.sleep(delay)
                first = False
                await self.coordinator.async_send_key(key)
