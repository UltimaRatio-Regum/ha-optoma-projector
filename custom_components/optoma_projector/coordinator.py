"""Polling coordinator for the Optoma projector."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LAMP_HOURS_INTERVAL,
    SETTING_HOURS,
    SETTING_INFO,
    SETTING_MODE,
    SETTING_POWER,
    SETTING_REMOTE,
    SETTING_SOURCE,
)
from .protocol import (
    CommandLibrary,
    InfoString,
    OptomaClient,
    OptomaCommandError,
    OptomaError,
    Request,
    to_int,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class OptomaState:
    """Polled values. Source and mode are None while the projector is off."""

    power: bool | None = None
    source: str | None = None
    mode: str | None = None
    lamp_hours: int | None = None
    lamp_hours_read_at: datetime | None = None


@dataclass
class OptomaStatic:
    """Read once at setup (and on demand for the info string)."""

    model: str | None = None
    serial: str | None = None
    mac: str | None = None
    info: InfoString | None = None
    extra: dict[str, str] = field(default_factory=dict)


type OptomaConfigEntry = ConfigEntry[OptomaCoordinator]


class OptomaCoordinator(DataUpdateCoordinator[OptomaState]):
    """Polls power, source and display mode; lamp hours at most hourly."""

    config_entry: OptomaConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: OptomaConfigEntry,
        client: OptomaClient,
        library: CommandLibrary,
    ) -> None:
        """Set up the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {client.host}",
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
        )
        self.client = client
        self.library = library
        self.static = OptomaStatic()
        self.power = library[SETTING_POWER]
        self.source = library[SETTING_SOURCE]
        self.mode = library[SETTING_MODE]
        self.hours = library[SETTING_HOURS]
        self.info = library[SETTING_INFO]
        self.remote = library[SETTING_REMOTE]

    async def _async_update_data(self) -> OptomaState:
        previous = self.data or OptomaState()
        now = dt_util.utcnow()
        want_hours = (
            previous.lamp_hours_read_at is None
            or now - previous.lamp_hours_read_at >= LAMP_HOURS_INTERVAL
        )
        requests = [
            Request(self.power.get_cmd, self.power.get_param),
            Request(self.source.get_cmd, self.source.get_param),
            Request(self.mode.get_cmd, self.mode.get_param),
        ]
        if want_hours:
            requests.append(Request(self.hours.get_cmd, self.hours.item_param("Total")))
        try:
            results = await self.client.run(requests)
        except OptomaError as err:
            raise UpdateFailed(str(err)) from err

        power_raw, source_raw, mode_raw = results[:3]
        state = OptomaState(
            lamp_hours=previous.lamp_hours,
            lamp_hours_read_at=previous.lamp_hours_read_at,
        )
        if isinstance(power_raw, str):
            state.power = self.power.label_for_read(power_raw) == "On"
        if state.power:
            if isinstance(source_raw, str):
                state.source = self.source.label_for_read(source_raw)
            if isinstance(mode_raw, str):
                state.mode = self.mode.label_for_read(mode_raw)
        if want_hours and isinstance(results[3], str):
            state.lamp_hours = to_int(results[3])
            state.lamp_hours_read_at = now
        return state

    async def async_read_static(self) -> None:
        """Model, serial, MAC and the info string; raises OptomaError if offline."""
        model, serial, mac, info = await self.client.run(
            [
                Request("151", 1),
                Request("353", 1),
                Request("555", 1),
                Request(self.info.get_cmd, self.info.item_param("InfoString")),
            ]
        )
        model_setting = self.library["ModelName"]
        if isinstance(model, str):
            self.static.model = model_setting.label_for_read(model) or model
        if isinstance(serial, str):
            self.static.serial = serial.strip()
        if isinstance(mac, str):
            self.static.mac = mac.strip()
        if isinstance(info, str):
            self.static.info = InfoString.parse(info)

    async def async_read_info(self) -> InfoString:
        """Re-read the info string (used by the Info sensor's manual refresh)."""
        raw = await self.client.read(
            self.info.get_cmd, self.info.item_param("InfoString")
        )
        self.static.info = InfoString.parse(raw)
        return self.static.info

    async def async_write_label(self, setting_name: str, label: str) -> None:
        """Write an enum setting by label, then refresh."""
        setting = self.library[setting_name]
        code = setting.set_code(label)
        if code is None or setting.set_cmd is None:
            raise HomeAssistantError(f"{setting.name} '{label}' can't be set")
        try:
            await self.client.write(setting.set_cmd, code)
        except OptomaCommandError as err:
            raise HomeAssistantError(
                f"Projector rejected {setting.name} = {label}"
            ) from err
        except OptomaError as err:
            raise HomeAssistantError(str(err)) from err
        # The projector accepted it (P): show it now rather than after the
        # debounced refresh, which then confirms the real state.
        if self.data is not None:
            state = replace(self.data)
            if setting is self.power:
                state.power = label == "On"
                if not state.power:
                    state.source = state.mode = None
            elif setting is self.source:
                state.source = label
            elif setting is self.mode:
                state.mode = label
            self.async_set_updated_data(state)
        await self.async_request_refresh()

    async def async_send_key(self, key: str) -> None:
        """Simulate a remote-control key press; raises HomeAssistantError."""
        code = self.remote.set_code(key)
        if code is None:
            raise HomeAssistantError(f"Unknown remote key '{key}'")
        try:
            await self.client.write(self.remote.set_cmd, code)
        except OptomaCommandError as err:
            raise HomeAssistantError(f"Projector rejected remote key {key}") from err
        except OptomaError as err:
            raise HomeAssistantError(str(err)) from err
