"""Tests for the Ideal Clima number platform."""

import asyncio
from unittest.mock import patch

from modbus_connection import ModbusError
from modbus_connection.mock import MockModbusConnection
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from . import MOCK_UNIT_ID


@pytest.mark.parametrize(
    ("entity_id", "register", "initial_state", "new_value", "expected_raw"),
    [
        pytest.param(
            "number.radiantore_skudo_dc_inverter_21_auto_off_timer",
            28306,
            "0.0",
            4,
            4,
            id="timer_off_hours",
        ),
        pytest.param(
            "number.radiantore_skudo_dc_inverter_21_auto_on_timer",
            28307,
            "0.0",
            6,
            6,
            id="timer_on_hours",
        ),
        pytest.param(
            "number.radiantore_skudo_dc_inverter_21_maximum_target_temperature",
            28308,
            "30.0",
            28.5,
            285,
            id="max_target_temp",
        ),
        pytest.param(
            "number.radiantore_skudo_dc_inverter_21_minimum_target_temperature",
            28309,
            "18.0",
            19.5,
            195,
            id="min_target_temp",
        ),
        pytest.param(
            "number.radiantore_skudo_dc_inverter_21_anti_draft_threshold_temperature",
            28314,
            "25.0",
            27.0,
            270,
            id="anti_draft_threshold",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_skudo_numbers_read_and_write(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    entity_id: str,
    register: int,
    initial_state: str,
    new_value: float,
    expected_raw: int,
) -> None:
    """Test initial value and set_value for every SKUDO number entity."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == initial_state

    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: new_value},
        blocking=True,
    )

    assert unit.holding[register] == expected_raw
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == str(float(new_value))


async def test_number_none_and_write_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test number entity handles None value and ModbusError on write."""
    entity_id = "number.radiantore_skudo_dc_inverter_21_auto_off_timer"
    mock_connection.for_unit(MOCK_UNIT_ID).fail_write(28306, ModbusError("busy"))

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            SERVICE_SET_VALUE,
            {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: 2},
            blocking=True,
        )

    coordinator = init_integration.runtime_data
    coordinator.device.settings._values.clear()
    coordinator.async_update_listeners()
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("entity_id", "register", "invalid_value", "unchanged_raw"),
    [
        pytest.param(
            "number.radiantore_skudo_dc_inverter_21_minimum_target_temperature",
            28309,
            30.0,
            180,
            id="min_at_or_above_max",
        ),
        pytest.param(
            "number.radiantore_skudo_dc_inverter_21_minimum_target_temperature",
            28309,
            29.99,
            180,
            id="min_rounds_to_max",
        ),
        pytest.param(
            "number.radiantore_skudo_dc_inverter_21_maximum_target_temperature",
            28308,
            18.0,
            300,
            id="max_at_or_below_min",
        ),
        pytest.param(
            "number.radiantore_skudo_dc_inverter_21_maximum_target_temperature",
            28308,
            18.2,
            300,
            id="max_rounds_to_min",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_skudo_temperature_limits_reject_crossing(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    entity_id: str,
    register: int,
    invalid_value: float,
    unchanged_raw: int,
) -> None:
    """Test setting min >= max or max <= min raises ServiceValidationError."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            SERVICE_SET_VALUE,
            {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: invalid_value},
            blocking=True,
        )

    assert unit.holding[register] == unchanged_raw


@pytest.mark.usefixtures("init_integration")
async def test_skudo_number_normalizes_value_to_native_step(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
) -> None:
    """Test set_value rounds to native_step before writing to Modbus."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {
            ATTR_ENTITY_ID: (
                "number.radiantore_skudo_dc_inverter_21_minimum_target_temperature"
            ),
            ATTR_VALUE: 29.3,
        },
        blocking=True,
    )
    assert unit.holding[28309] == 295

    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {
            ATTR_ENTITY_ID: "number.radiantore_skudo_dc_inverter_21_auto_off_timer",
            ATTR_VALUE: 3.6,
        },
        blocking=True,
    )
    assert unit.holding[28306] == 4


async def test_skudo_temperature_limits_validate_under_command_lock(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test concurrent limit writes validate against the updated opposite limit."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    coordinator = init_integration.runtime_data
    first_write_started = asyncio.Event()
    release_first_write = asyncio.Event()
    original_set_min = coordinator.device.async_set_min_target_temp

    async def _slow_set_min(temperature: float) -> None:
        first_write_started.set()
        await release_first_write.wait()
        await original_set_min(temperature)

    with patch.object(coordinator.device, "async_set_min_target_temp", _slow_set_min):
        min_task = asyncio.create_task(
            hass.services.async_call(
                NUMBER_DOMAIN,
                SERVICE_SET_VALUE,
                {
                    ATTR_ENTITY_ID: (
                        "number.radiantore_skudo_dc_inverter_21_"
                        "minimum_target_temperature"
                    ),
                    ATTR_VALUE: 25.0,
                },
                blocking=True,
            )
        )
        await first_write_started.wait()
        max_task = asyncio.create_task(
            hass.services.async_call(
                NUMBER_DOMAIN,
                SERVICE_SET_VALUE,
                {
                    ATTR_ENTITY_ID: (
                        "number.radiantore_skudo_dc_inverter_21_"
                        "maximum_target_temperature"
                    ),
                    ATTR_VALUE: 24.0,
                },
                blocking=True,
            )
        )
        await asyncio.sleep(0)
        release_first_write.set()
        await min_task
        with pytest.raises(ServiceValidationError):
            await max_task

    assert unit.holding[28309] == 250
    assert unit.holding[28308] == 300


@pytest.mark.usefixtures("init_integration")
async def test_skudo_temperature_limits_accept_10_to_35_range(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
) -> None:
    """Test SKUDO min/max target temp numbers accept the full 10.0-35.0 °C range."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    min_entity = "number.radiantore_skudo_dc_inverter_21_minimum_target_temperature"
    max_entity = "number.radiantore_skudo_dc_inverter_21_maximum_target_temperature"

    for entity_id in (min_entity, max_entity):
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.attributes["min"] == 10.0
        assert state.attributes["max"] == 35.0

    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: min_entity, ATTR_VALUE: 10.0},
        blocking=True,
    )
    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: max_entity, ATTR_VALUE: 35.0},
        blocking=True,
    )

    assert unit.holding[28309] == 100
    assert unit.holding[28308] == 350


@pytest.mark.usefixtures("init_ikaro_integration")
async def test_ikaro_has_no_numbers(hass: HomeAssistant) -> None:
    """Test IKARO HW does not create any number entities."""
    assert hass.states.async_entity_ids(NUMBER_DOMAIN) == []
