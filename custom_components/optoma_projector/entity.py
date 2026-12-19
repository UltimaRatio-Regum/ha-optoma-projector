"""Base entity for the Optoma projector."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import OptomaCoordinator


def device_info(coordinator: OptomaCoordinator) -> DeviceInfo:
    """Device registry info shared by all entities."""
    entry = coordinator.config_entry
    static = coordinator.static
    # Build the arguments first: DeviceInfo became a dataclass in HA 2026.12
    # and item assignment on it is deprecated.
    kwargs: dict = {
        "identifiers": {(DOMAIN, entry.unique_id or entry.entry_id)},
        "manufacturer": "Optoma",
        "model": static.model,
        "serial_number": static.serial,
        "name": entry.title,
        "configuration_url": f"http://{coordinator.client.host}/",
    }
    if static.mac:
        kwargs["connections"] = {(dr.CONNECTION_NETWORK_MAC, static.mac.lower())}
    if static.info and static.info.firmware:
        kwargs["sw_version"] = static.info.firmware
    return DeviceInfo(**kwargs)


class OptomaEntity(CoordinatorEntity[OptomaCoordinator]):
    """Entity tied to one projector's coordinator."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: OptomaCoordinator, key: str) -> None:
        """Set unique id and device."""
        super().__init__(coordinator)
        base = coordinator.config_entry.unique_id or coordinator.config_entry.entry_id
        self._attr_unique_id = f"{base}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = device_info(coordinator)
