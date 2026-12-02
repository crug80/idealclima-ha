"""Tests for the Ideal Clima integration setup and unload."""

from datetime import timedelta
import logging
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from idealclima_modbus import DEFAULT_TIMEOUT
from modbus_connection import (
    ModbusConnectionError,
    ModbusError,
    ModbusSerialParams,
    ModbusTcpParams,
    ModbusTimeoutError,
)
from modbus_connection.mock import MockModbusConnection
from modbus_connection.model import UpdateReport
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.idealclima.const import (
    CONF_BAUDRATE,
    DOMAIN,
    MESSAGE_SPACING,
    MODBUS_RETRIES,
    SCAN_INTERVAL,
)
from custom_components.idealclima.coordinator import (
    IdealclimaDataUpdateCoordinator,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PORT, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from . import (
    MOCK_DEVICE,
    MOCK_HOST,
    MOCK_SERIAL_ENTRY_DATA,
    MOCK_TCP_ENTRY_DATA,
    MOCK_UNIT_ID,
)


async def test_setup_and_unload_entry(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test a config entry sets up and unloads with runtime_data populated."""
    assert init_integration.state is ConfigEntryState.LOADED
    assert isinstance(init_integration.runtime_data, IdealclimaDataUpdateCoordinator)
    assert mock_connection.for_unit(MOCK_UNIT_ID).message_spacing == MESSAGE_SPACING
    assert mock_connection.for_unit(MOCK_UNIT_ID).required_timeout == DEFAULT_TIMEOUT

    await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert not hass.config_entries.async_loaded_entries(DOMAIN)
    assert mock_connection.for_unit(MOCK_UNIT_ID).message_spacing == 0
    assert mock_connection.for_unit(MOCK_UNIT_ID).required_timeout is None


@pytest.mark.parametrize(
    ("data", "expected_params"),
    [
        pytest.param(
            {**MOCK_TCP_ENTRY_DATA, CONF_PORT: 1502},
            ModbusTcpParams(host=MOCK_HOST, port=1502),
            id="tcp",
        ),
        pytest.param(
            {**MOCK_SERIAL_ENTRY_DATA, CONF_BAUDRATE: 19200},
            ModbusSerialParams(device=MOCK_DEVICE, baudrate=19200),
            id="serial",
        ),
    ],
)
async def test_setup_connects_over_configured_link(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    data: dict[str, Any],
    expected_params: ModbusSerialParams | ModbusTcpParams,
) -> None:
    """Test setup opens the link the entry is configured for."""
    entry = MockConfigEntry(domain=DOMAIN, data=data)
    entry.add_to_hass(hass)

    with patch(
        "custom_components.idealclima.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: mock_connection.for_unit(
            unit_id
        ),
    ) as mock_get_unit:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_get_unit.assert_called_once_with(hass, entry, expected_params, MOCK_UNIT_ID)


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ModbusTimeoutError("timeout"), id="timeout"),
        pytest.param(ModbusConnectionError("disconnected"), id="connection"),
        pytest.param(ModbusError("bus error"), id="modbus_error"),
    ],
)
@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_retry_on_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MockModbusConnection,
    error: Exception,
) -> None:
    """Test setup enters SETUP_RETRY when the initial refresh fails."""
    mock_config_entry.add_to_hass(hass)
    mock_connection.for_unit(MOCK_UNIT_ID).fail_requests(error)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_retry_on_incomplete_report(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test setup enters SETUP_RETRY when a holding register read fails."""
    mock_config_entry.add_to_hass(hass)
    mock_connection.for_unit(MOCK_UNIT_ID).fail_read(28301, ModbusError("busy"))

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    ("error", "expected_key", "expected_detail"),
    [
        pytest.param(
            ModbusError("direct error"),
            "modbus_error",
            "ModbusError: direct error",
            id="modbus_error_with_message",
        ),
        pytest.param(
            ModbusError(),
            "modbus_error",
            "ModbusError",
            id="modbus_error_without_message",
        ),
        pytest.param(
            ModbusTimeoutError("timed out"),
            "device_unreachable",
            "ModbusTimeoutError: timed out",
            id="timeout",
        ),
    ],
)
async def test_coordinator_direct_modbus_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: ModbusError,
    expected_key: str,
    expected_detail: str,
) -> None:
    """Test direct ModbusError raised by async_update includes error details."""
    coordinator = init_integration.runtime_data
    entity_id = "climate.radiantore_skudo_dc_inverter_21"

    with (
        caplog.at_level(logging.ERROR),
        patch.object(coordinator.device, "async_update", side_effect=error),
    ):
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_UNAVAILABLE
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_key == expected_key
    assert coordinator.last_exception.translation_placeholders == {
        "error": expected_detail
    }
    assert expected_detail in caplog.text


async def test_coordinator_incomplete_report_error_details(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an incomplete update report exposes failed components and errors."""
    coordinator = init_integration.runtime_data
    mock_connection.for_unit(MOCK_UNIT_ID).fail_read(
        28301, ModbusError("settings read failed")
    )

    with caplog.at_level(logging.ERROR):
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    expected_detail = "settings (ModbusError: settings read failed)"
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_key == "modbus_error"
    assert coordinator.last_exception.translation_placeholders == {
        "error": expected_detail
    }
    assert expected_detail in caplog.text


async def test_coordinator_retries_transient_errors_and_incomplete_reports(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test transient timeout retries full poll, then retries only failed settings."""
    coordinator = init_integration.runtime_data
    entity_id = "climate.radiantore_skudo_dc_inverter_21"
    incomplete = UpdateReport(
        updated={"readings"},
        failed={"settings": ModbusTimeoutError("settings timeout")},
    )
    settings_ok = UpdateReport(updated={"settings"})

    with (
        patch.object(
            coordinator.device,
            "async_update",
            side_effect=[ModbusTimeoutError("first timeout"), incomplete],
        ) as mock_update,
        patch.object(
            coordinator.device,
            "async_update_settings",
            return_value=settings_ok,
        ) as mock_settings,
        patch.object(
            coordinator.device,
            "async_update_readings",
        ) as mock_readings,
    ):
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_update.call_count == 2
    assert mock_settings.call_count == 1
    assert mock_readings.call_count == 0
    assert coordinator.last_update_success is True
    assert coordinator.last_update_report is not None
    assert coordinator.last_update_report.complete is True
    assert coordinator.last_update_report.updated == {"readings", "settings"}
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state != STATE_UNAVAILABLE


async def test_coordinator_targeted_retry_readings_only(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test partial failure on readings retries only async_update_readings."""
    coordinator = init_integration.runtime_data
    incomplete = UpdateReport(
        updated={"settings"},
        failed={"readings": ModbusError("illegal address")},
    )
    readings_ok = UpdateReport(updated={"readings"})

    with (
        patch.object(
            coordinator.device,
            "async_update",
            return_value=incomplete,
        ) as mock_update,
        patch.object(
            coordinator.device,
            "async_update_readings",
            return_value=readings_ok,
        ) as mock_readings,
        patch.object(
            coordinator.device,
            "async_update_settings",
        ) as mock_settings,
    ):
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_update.call_count == 1
    assert mock_readings.call_count == 1
    assert mock_settings.call_count == 0
    assert coordinator.last_update_success is True
    assert coordinator.last_update_report is not None
    assert coordinator.last_update_report.updated == {"readings", "settings"}


async def test_coordinator_targeted_retry_exhausted_preserves_updated(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test exhausted targeted retries preserve already-updated components."""
    coordinator = init_integration.runtime_data
    incomplete = UpdateReport(
        updated={"readings"},
        failed={"settings": ModbusTimeoutError("initial settings timeout")},
    )

    with (
        patch.object(
            coordinator.device,
            "async_update",
            return_value=incomplete,
        ) as mock_update,
        patch.object(
            coordinator.device,
            "async_update_settings",
            side_effect=ModbusTimeoutError("settings still down"),
        ) as mock_settings,
    ):
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_update.call_count == 1
    assert mock_settings.call_count == MODBUS_RETRIES
    assert coordinator.last_update_success is False
    assert coordinator.last_update_report is not None
    assert coordinator.last_update_report.updated == {"readings"}
    assert list(coordinator.last_update_report.failed) == ["settings"]
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_key == "modbus_error"
    assert coordinator.last_exception.translation_placeholders == {
        "error": "settings (ModbusTimeoutError: settings still down)"
    }


async def test_coordinator_no_retry_on_connection_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test ModbusConnectionError fails immediately without retrying."""
    coordinator = init_integration.runtime_data

    with patch.object(
        coordinator.device,
        "async_update",
        side_effect=ModbusConnectionError("disconnected"),
    ) as mock_update:
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_update.call_count == 1
    assert coordinator.last_update_success is False


async def test_coordinator_skips_retries_when_already_offline(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test retries run when transitioning offline, then skip while offline."""
    coordinator = init_integration.runtime_data

    with patch.object(
        coordinator.device,
        "async_update",
        side_effect=ModbusTimeoutError("timeout"),
    ) as mock_update:
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert mock_update.call_count == MODBUS_RETRIES + 1
        assert coordinator.last_update_success is False

        mock_update.reset_mock()
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert mock_update.call_count == 1
        assert coordinator.last_update_success is False
