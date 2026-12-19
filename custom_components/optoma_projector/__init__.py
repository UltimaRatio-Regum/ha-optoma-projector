"""Optoma projector control over Telnet (RS-232-over-LAN)."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import time

from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady

from .const import CONF_MAC, CONF_PROJECTOR_ID, DEFAULT_PORT, DEFAULT_PROJECTOR_ID, DOMAIN
from .coordinator import OptomaConfigEntry, OptomaCoordinator
from .discovery import AmxListener, FoundProjector
from .protocol import CommandLibrary, OptomaClient, OptomaError

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.REMOTE, Platform.SELECT, Platform.SENSOR, Platform.SWITCH]

# A discovery flow for the same unconfigured or ignored projector at most hourly.
REDISCOVER_SECONDS = 3600


@dataclass
class _DomainData:
    library: CommandLibrary | None = None
    listener: AmxListener | None = None
    users: int = 0
    last_flow: dict[str, float] = field(default_factory=dict)


def _domain_data(hass: HomeAssistant) -> _DomainData:
    return hass.data.setdefault(DOMAIN, _DomainData())


async def async_setup_entry(hass: HomeAssistant, entry: OptomaConfigEntry) -> bool:
    """Set up one projector."""
    data = _domain_data(hass)
    if data.library is None:
        data.library = await hass.async_add_executor_job(CommandLibrary.load)

    client = OptomaClient(
        entry.data[CONF_HOST],
        entry.data.get(CONF_PORT, DEFAULT_PORT),
        entry.data.get(CONF_PROJECTOR_ID, DEFAULT_PROJECTOR_ID),
    )
    coordinator = OptomaCoordinator(hass, entry, client, data.library)
    try:
        await coordinator.async_read_static()
    except OptomaError as err:
        raise ConfigEntryNotReady(str(err)) from err
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    data.users += 1
    if data.listener is None:
        await _async_start_amx(hass, data)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: OptomaConfigEntry) -> bool:
    """Unload a projector; stop the AMX listener with the last one."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        data = _domain_data(hass)
        data.users -= 1
        if data.users <= 0 and data.listener is not None:
            data.listener.stop()
            data.listener = None
    return unloaded


async def _async_options_updated(hass: HomeAssistant, entry: OptomaConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def _async_start_amx(hass: HomeAssistant, data: _DomainData) -> None:
    """Background AMX listener: follow IP changes, offer new projectors."""

    @callback
    def on_beacon(found: FoundProjector) -> None:
        if not found.mac:
            return
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.unique_id != found.mac:
                continue
            if entry.source != "ignore" and entry.data.get(CONF_HOST) != found.host:
                # The update listener reloads a loaded entry; one that is
                # retrying setup picks the new host up on its next attempt.
                _LOGGER.info("Optoma %s moved to %s; updating", found.mac, found.host)
                hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_HOST: found.host}
                )
            return
        now = time.monotonic()
        if now - data.last_flow.get(found.mac, -REDISCOVER_SECONDS) < REDISCOVER_SECONDS:
            return
        data.last_flow[found.mac] = now
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_INTEGRATION_DISCOVERY},
                data={
                    CONF_HOST: found.host,
                    CONF_MAC: found.mac,
                    CONF_PROJECTOR_ID: found.projector_id,
                    "model": found.model,
                },
            )
        )

    listener = AmxListener(on_beacon)
    try:
        await listener.start()
    except OSError as err:
        _LOGGER.warning("AMX discovery unavailable: %s", err)
        return
    data.listener = listener

