"""Config flow: AMX discovery, telnet scan fallback, manual entry, DHCP."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import (
    AMX_DISCOVERY_TIMEOUT,
    CONF_MAC,
    CONF_PROJECTOR_ID,
    CONF_SCAN_INTERVAL,
    DEFAULT_PORT,
    DEFAULT_PROJECTOR_ID,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
)
from .discovery import FoundProjector, amx_discover, format_mac, telnet_scan
from .protocol import CommandLibrary, OptomaClient, OptomaError, Request

_LOGGER = logging.getLogger(__name__)

MANUAL = "manual"


class CannotConnect(Exception):
    """Telnet unreachable."""


class NotOptoma(Exception):
    """Telnet answered, but not like an Optoma projector."""


async def _read_projector_id(host: str, port: int) -> str:
    """The projector's configured ID (~00558 1; 00 addresses every projector)."""
    try:
        raw = await OptomaClient(host, port, "00").read("558", 1)
    except OptomaError:
        return DEFAULT_PROJECTOR_ID
    digits = raw.strip()
    return f"{int(digits):02d}" if digits.isdigit() else DEFAULT_PROJECTOR_ID


async def _validate(
    library: CommandLibrary, host: str, port: int, projector_id: str
) -> dict[str, str]:
    """Talk to the projector with the chosen ID; return mac, model, serial."""
    client = OptomaClient(host, port, projector_id)
    try:
        model, mac, serial = await client.run(
            [Request("151", 1), Request("555", 1), Request("353", 1)]
        )
    except OptomaError as err:
        raise CannotConnect from err
    if isinstance(model, Exception):
        raise NotOptoma
    return {
        CONF_MAC: format_mac(mac) if isinstance(mac, str) else "",
        "model": library["ModelName"].label_for_read(model) or model,
        "serial": serial.strip() if isinstance(serial, str) else "",
    }


def _projector_id_schema(default: str) -> vol.Schema:
    return vol.Schema(
        {
            # A dropdown rather than a number: HA draws a bounded int as a
            # slider whose value only shows on hover.
            vol.Required(CONF_PROJECTOR_ID, default=str(int(default))): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[str(n) for n in range(100)],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=65535)
            ),
        }
    )


class OptomaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add an Optoma projector."""

    VERSION = 1

    def __init__(self) -> None:
        """Init."""
        self._discovery_task: asyncio.Task[list[FoundProjector]] | None = None
        self._found: list[FoundProjector] = []
        self._host: str | None = None
        self._model_hint: str | None = None
        self._projector_id_hint: str | None = None
        self._library: CommandLibrary | None = None

    async def _async_library(self) -> CommandLibrary:
        if self._library is None:
            self._library = await self.hass.async_add_executor_job(CommandLibrary.load)
        return self._library

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Options: polling interval."""
        return OptomaOptionsFlow()

    # ------------------------------------------------------------- user ---

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Search the network or enter an address."""
        return self.async_show_menu(step_id="user", menu_options=["discover", MANUAL])

    async def async_step_discover(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Listen for AMX beacons; if none arrive, scan for telnet ports."""
        if self._discovery_task is None:
            self._discovery_task = self.hass.async_create_task(self._async_discover())
        if not self._discovery_task.done():
            return self.async_show_progress(
                step_id="discover",
                progress_action="discovering",
                progress_task=self._discovery_task,
                description_placeholders={"seconds": str(AMX_DISCOVERY_TIMEOUT)},
            )
        try:
            self._found = self._discovery_task.result()
        except Exception:
            _LOGGER.exception("Discovery failed")
            self._found = []
        self._discovery_task = None
        return self.async_show_progress_done(next_step_id="pick")

    async def _async_discover(self) -> list[FoundProjector]:
        found = await amx_discover(AMX_DISCOVERY_TIMEOUT)
        if not found:
            _LOGGER.debug("No AMX beacon; scanning for telnet")
            found = await telnet_scan(self.hass)
        configured = self._async_current_ids(include_ignore=False)
        return [p for p in found if not p.mac or p.mac not in configured]

    async def async_step_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose one of the projectors found."""
        if user_input and CONF_HOST in user_input:
            if user_input[CONF_HOST] == MANUAL:
                return await self.async_step_manual()
            self._host = user_input[CONF_HOST]
            chosen = next(p for p in self._found if p.host == self._host)
            self._model_hint = chosen.model
            self._projector_id_hint = chosen.projector_id
            return await self.async_step_configure()

        if not self._found:
            return await self.async_step_manual(errors={"base": "none_found"})
        options = [
            selector.SelectOptionDict(
                value=p.host,
                label=f"{p.model or 'Optoma'} at {p.host}"
                + (f" ({p.mac})" if p.mac else "")
                + (" via AMX" if p.source == "amx" else " via telnet scan"),
            )
            for p in self._found
        ]
        options.append(selector.SelectOptionDict(value=MANUAL, label="Enter an address"))
        return self.async_show_form(
            step_id="pick",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.LIST
                        )
                    )
                }
            ),
        )

    async def async_step_manual(
        self,
        user_input: dict[str, Any] | None = None,
        errors: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        """Address, port and projector ID typed in."""
        errors = dict(errors or {})
        if user_input is not None:
            self._host = user_input[CONF_HOST].strip()
            result = await self._async_try_create(
                user_input[CONF_PORT], user_input[CONF_PROJECTOR_ID], errors
            )
            if result is not None:
                return result
        schema = vol.Schema({vol.Required(CONF_HOST, default=self._host or ""): str}).extend(
            _projector_id_schema(DEFAULT_PROJECTOR_ID).schema
        )
        return self.async_show_form(step_id="manual", data_schema=schema, errors=errors)

    async def async_step_configure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the projector ID (pre-read from the projector) and port."""
        assert self._host is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            result = await self._async_try_create(
                user_input[CONF_PORT], user_input[CONF_PROJECTOR_ID], errors
            )
            if result is not None:
                return result
        # Prefer an ID announced in the AMX beacon; otherwise ask the projector.
        default_id = self._projector_id_hint or await _read_projector_id(
            self._host, DEFAULT_PORT
        )
        self.context["title_placeholders"] = {"name": self._model_hint or self._host}
        return self.async_show_form(
            step_id="configure",
            data_schema=_projector_id_schema(default_id),
            description_placeholders={"host": self._host},
            errors=errors,
        )

    async def _async_try_create(
        self, port: int, projector_id: int, errors: dict[str, str]
    ) -> ConfigFlowResult | None:
        assert self._host is not None
        pid = f"{int(projector_id):02d}"
        try:
            info = await _validate(await self._async_library(), self._host, port, pid)
        except CannotConnect:
            errors["base"] = "cannot_connect"
            return None
        except NotOptoma:
            errors["base"] = "not_optoma"
            return None
        if info[CONF_MAC]:
            await self.async_set_unique_id(info[CONF_MAC])
            self._abort_if_unique_id_configured(
                updates={CONF_HOST: self._host, CONF_PORT: port, CONF_PROJECTOR_ID: pid}
            )
        return self.async_create_entry(
            title=f"Optoma {info['model']}",
            data={
                CONF_HOST: self._host,
                CONF_PORT: port,
                CONF_PROJECTOR_ID: pid,
                CONF_MAC: info[CONF_MAC],
            },
        )

    # --------------------------------------------------------- discovery ---

    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> ConfigFlowResult:
        """A beacon from the background AMX listener."""
        await self.async_set_unique_id(discovery_info[CONF_MAC])
        self._abort_if_unique_id_configured(
            updates={CONF_HOST: discovery_info[CONF_HOST]}
        )
        self._host = discovery_info[CONF_HOST]
        self._model_hint = discovery_info.get("model")
        self._projector_id_hint = discovery_info.get(CONF_PROJECTOR_ID)
        return await self.async_step_configure()

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """DHCP request from a MAC in Optoma's range; confirm it speaks Optoma."""
        mac = format_mac(discovery_info.macaddress)
        await self.async_set_unique_id(mac)
        self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.ip})
        try:
            await _validate(
                await self._async_library(),
                discovery_info.ip,
                DEFAULT_PORT,
                DEFAULT_PROJECTOR_ID,
            )
        except (CannotConnect, NotOptoma):
            return self.async_abort(reason="not_optoma")
        self._host = discovery_info.ip
        return await self.async_step_configure()


class OptomaOptionsFlow(OptionsFlow):
    """Polling interval."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the form."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SCAN_INTERVAL, default=current): vol.All(
                        vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL, max=3600)
                    )
                }
            ),
        )
