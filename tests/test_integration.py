"""Config flow and entity tests against the fake projector."""

from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.optoma_projector.const import DOMAIN
from custom_components.optoma_projector.discovery import (
    FoundProjector,
    beacon_projector_id,
    parse_amx_beacon,
)

BEACON = (
    b"AMXB<-SDKClass=VideoProjector><-UUID=00:60:E9:12:34:56><-Make=Optoma>"
    b"<-Model=OptomaUHD><-Revision=1.0.0>\r\x00\x00\x00"
)
MAC = "00:60:e9:12:34:56"


def test_parse_beacon():
    fields = parse_amx_beacon(BEACON)
    assert fields["Make"] == "Optoma"
    assert fields["UUID"] == "00:60:E9:12:34:56"
    assert fields["Model"] == "OptomaUHD"
    assert beacon_projector_id(fields) is None
    assert beacon_projector_id({"ProjectorID": "7"}) == "07"
    assert parse_amx_beacon(b"hello") is None


async def test_manual_flow(hass: HomeAssistant, projector) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "manual"})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "192.0.2.10", "port": 23, "projector_id": "0"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Optoma 4KUHD"
    assert result["result"].unique_id == MAC
    assert result["data"]["projector_id"] == "00"
    await hass.async_block_till_done()


async def test_discover_flow_uses_amx(hass: HomeAssistant, projector) -> None:
    found = [FoundProjector("192.0.2.10", MAC, "OptomaUHD", "amx")]
    with (
        patch("custom_components.optoma_projector.config_flow.amx_discover", AsyncMock(return_value=found)),
        patch("custom_components.optoma_projector.config_flow.telnet_scan", AsyncMock()) as scan,
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "discover"})
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
    scan.assert_not_called()  # AMX found it, so no telnet scan
    assert result["step_id"] == "pick"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": "192.0.2.10"})
    assert result["step_id"] == "configure"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"projector_id": "0", "port": 23})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def test_discover_falls_back_to_scan(hass: HomeAssistant, projector) -> None:
    found = [FoundProjector("192.0.2.10", MAC, None, "telnet")]
    with (
        patch("custom_components.optoma_projector.config_flow.amx_discover", AsyncMock(return_value=[])),
        patch("custom_components.optoma_projector.config_flow.telnet_scan", AsyncMock(return_value=found)) as scan,
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "discover"})
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
    scan.assert_called_once()
    assert result["step_id"] == "pick"


async def test_integration_discovery_updates_host(hass: HomeAssistant, projector) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, data={"host": "192.0.2.99", "port": 23, "projector_id": "00", "mac": MAC})
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_INTEGRATION_DISCOVERY},
        data={"host": "192.0.2.10", "mac": MAC, "projector_id": None, "model": "OptomaUHD"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert entry.data["host"] == "192.0.2.10"


@pytest.fixture
async def setup_entry(hass: HomeAssistant, projector):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, title="Optoma 4KUHD",
        data={"host": "192.0.2.10", "port": 23, "projector_id": "00", "mac": MAC},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.optoma_projector.AmxListener.start", AsyncMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_entities(hass: HomeAssistant, setup_entry, projector) -> None:
    ent = er.async_get(hass)
    ids = sorted(e.entity_id for e in er.async_entries_for_config_entry(ent, setup_entry.entry_id))
    print(ids)
    assert hass.states.get("switch.optoma_4kuhd_power").state == "on"
    assert hass.states.get("sensor.optoma_4kuhd_lamp_hours").state == "14930"
    assert hass.states.get("select.optoma_4kuhd_input_source").state == "HDMI2"
    assert hass.states.get("select.optoma_4kuhd_display_mode").state == "Movie"
    assert hass.states.get("sensor.optoma_4kuhd_model_name").state == "4KUHD"
    assert hass.states.get("sensor.optoma_4kuhd_serial_number").state == "Q0A0000AAAAAA0000"
    info = hass.states.get("sensor.optoma_4kuhd_info")
    assert info.state == "11493008C00403"
    assert info.attributes["source"] == "HDMI2"
    assert info.attributes["display_mode"] == "Movie"
    assert info.attributes["firmware"] == "C004"
    assert hass.states.get("remote.optoma_4kuhd_remote").state == "on"
    assert ent.async_get("remote.optoma_4kuhd_remote").hidden_by is er.RegistryEntryHider.INTEGRATION
    assert hass.states.get("select.optoma_4kuhd_remote_key").state == "unknown"


async def test_set_source_and_mode(hass: HomeAssistant, setup_entry, projector) -> None:
    await hass.services.async_call("select", "select_option", {"entity_id": "select.optoma_4kuhd_input_source", "option": "HDMI1"}, blocking=True)
    await hass.async_block_till_done()
    assert ("12", "1") in projector.sent
    assert hass.states.get("select.optoma_4kuhd_input_source").state == "HDMI1"
    await hass.services.async_call("select", "select_option", {"entity_id": "select.optoma_4kuhd_display_mode", "option": "Bright"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("select.optoma_4kuhd_display_mode").state == "Bright"


async def test_remote_key_select(hass: HomeAssistant, setup_entry, projector) -> None:
    await hass.services.async_call("select", "select_option", {"entity_id": "select.optoma_4kuhd_remote_key", "option": "Menu"}, blocking=True)
    assert ("140", "20") in projector.sent
    assert hass.states.get("select.optoma_4kuhd_remote_key").state == "unknown"
    projector.reject_keys.add("20")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("select", "select_option", {"entity_id": "select.optoma_4kuhd_remote_key", "option": "Menu"}, blocking=True)
    assert hass.states.get("select.optoma_4kuhd_remote_key").state == "ERROR"


async def test_remote_send_command(hass: HomeAssistant, setup_entry, projector) -> None:
    await hass.services.async_call("remote", "send_command", {"entity_id": "remote.optoma_4kuhd_remote", "command": ["Menu", "down", "Enter"], "delay_secs": 0}, blocking=True)
    keys = [p for c, p in projector.sent if c == "140"]
    assert keys == ["20", "14", "12"]


async def test_power_off_clears_source(hass: HomeAssistant, setup_entry, projector) -> None:
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.optoma_4kuhd_power"}, blocking=True)
    await hass.async_block_till_done()
    assert ("00", "0") in projector.sent
    assert hass.states.get("switch.optoma_4kuhd_power").state == "off"
    assert hass.states.get("select.optoma_4kuhd_input_source").state == "unknown"


async def test_lamp_hours_polled_hourly(hass: HomeAssistant, setup_entry, projector) -> None:
    coordinator = setup_entry.runtime_data
    projector.sent.clear()
    await coordinator.async_refresh()
    assert ("108", "1") not in projector.sent  # read less than an hour ago
