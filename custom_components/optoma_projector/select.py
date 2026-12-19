"""Selects: main source and display mode (polled), and a remote-key picker."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import REMOTE_ERROR_OPTION, SETTING_MODE, SETTING_SOURCE
from .coordinator import OptomaConfigEntry, OptomaCoordinator
from .entity import OptomaEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OptomaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the selects."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            OptomaEnumSelect(coordinator, "main_source", SETTING_SOURCE, "source"),
            OptomaEnumSelect(coordinator, "display_mode", SETTING_MODE, "mode"),
            OptomaRemoteKeySelect(coordinator, "remote_key"),
        ]
    )


class OptomaEnumSelect(OptomaEntity, SelectEntity):
    """A writable enum setting whose value is polled.

    Options are the labels the command library can write. If the projector
    reports a value that can only be read (e.g. a mode chosen from the menu
    that the library has no write code for), it is added to the options so
    the state still shows it; choosing it raises an error.
    """

    def __init__(
        self,
        coordinator: OptomaCoordinator,
        key: str,
        setting_name: str,
        state_attr: str,
    ) -> None:
        """Init."""
        super().__init__(coordinator, key)
        self._setting_name = setting_name
        self._state_attr = state_attr
        self._settable = coordinator.library[setting_name].settable_labels

    @property
    def current_option(self) -> str | None:
        """Polled value; None (unknown) while the projector is off."""
        return getattr(self.coordinator.data, self._state_attr)

    @property
    def options(self) -> list[str]:
        """Writable labels, plus the current one if it is read-only."""
        current = self.current_option
        if current is not None and current not in self._settable:
            return [*self._settable, current]
        return self._settable

    async def async_select_option(self, option: str) -> None:
        """Write the value; the coordinator refreshes afterwards."""
        if not self.coordinator.data.power:
            raise HomeAssistantError("The projector is off")
        await self.coordinator.async_write_label(self._setting_name, option)


class OptomaRemoteKeySelect(OptomaEntity, SelectEntity):
    """Pick a remote key to send it.

    The state is blank (unknown) after a successful key press, or "ERROR"
    if the projector rejected it or could not be reached.
    """

    _attr_current_option = None

    def __init__(self, coordinator: OptomaCoordinator, key: str) -> None:
        """Init."""
        super().__init__(coordinator, key)
        self._keys = coordinator.remote.settable_labels
        self._attr_options = [*self._keys, REMOTE_ERROR_OPTION]

    @property
    def available(self) -> bool:
        """Usable whenever the projector answers, on or off."""
        return self.coordinator.last_update_success

    async def async_select_option(self, option: str) -> None:
        """Send the key, then reset the state."""
        if option == REMOTE_ERROR_OPTION:
            return  # not a key; just the error marker
        try:
            await self.coordinator.async_send_key(option)
        except HomeAssistantError:
            self._attr_current_option = REMOTE_ERROR_OPTION
            self.async_write_ha_state()
            raise
        self._attr_current_option = None
        self.async_write_ha_state()
