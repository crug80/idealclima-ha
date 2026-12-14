"""Tests for the Ideal Clima climate platform."""

import asyncio
from datetime import timedelta
import gc
from unittest.mock import MagicMock, patch
import warnings

from freezegun.api import FrozenDateTimeFactory
from idealclima_modbus import FanSpeed
from modbus_connection import (
    IllegalDataAddressError,
    IllegalDataValueError,
    IllegalFunctionError,
    ModbusConnectionError,
    ModbusError,
    ModbusTimeoutError,
    ServerDeviceBusyError,
)
from modbus_connection.mock import MockModbusConnection
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from custom_components.idealclima.climate import FAN_SUPER_SILENCE
from custom_components.idealclima.const import SCAN_INTERVAL
from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_FAN_MODE,
    ATTR_FAN_MODES,
    ATTR_HVAC_MODE,
    ATTR_HVAC_MODES,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    ATTR_TARGET_TEMP_STEP,
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_OFF,
    SERVICE_SET_FAN_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    HVACMode,
)
from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from . import MOCK_UNIT_ID, seed_ikaro

SKUDO_ENTITY_ID = "climate.radiantore_skudo_dc_inverter_21"
IKARO_ENTITY_ID = "climate.comfosplit_ikaro_hw_21"


async def test_skudo_climate_initial_state(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test initial state and attributes of a SKUDO DC Inverter climate entity."""
    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 22.5
    assert state.attributes[ATTR_TEMPERATURE] == 20.5
    assert state.attributes[ATTR_MIN_TEMP] == 18.0
    assert state.attributes[ATTR_MAX_TEMP] == 30.0
    assert state.attributes[ATTR_TARGET_TEMP_STEP] == 0.5
    assert state.attributes[ATTR_FAN_MODE] == FAN_LOW
    assert state.attributes[ATTR_FAN_MODES] == [
        FAN_SUPER_SILENCE,
        FAN_LOW,
        FAN_MEDIUM,
        FAN_HIGH,
        FAN_AUTO,
    ]
    assert state.attributes[ATTR_HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.AUTO,
        HVACMode.COOL,
        HVACMode.DRY,
        HVACMode.FAN_ONLY,
        HVACMode.HEAT,
    ]


async def test_ikaro_climate_initial_state(
    hass: HomeAssistant, init_ikaro_integration: MockConfigEntry
) -> None:
    """Test initial state and attributes of an IKARO HW climate entity."""
    state = hass.states.get(IKARO_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 23.5
    assert state.attributes[ATTR_TEMPERATURE] == 21.0
    assert state.attributes[ATTR_MIN_TEMP] == 18.0
    assert state.attributes[ATTR_MAX_TEMP] == 30.0
    assert state.attributes[ATTR_FAN_MODE] == FAN_MEDIUM
    assert state.attributes[ATTR_HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.COOL,
        HVACMode.DRY,
        HVACMode.FAN_ONLY,
        HVACMode.HEAT,
    ]


@pytest.mark.parametrize(
    ("hvac_mode", "expected_mode_reg", "expected_target_temp"),
    [
        pytest.param(HVACMode.COOL, 1, 25.5, id="cool"),
        pytest.param(HVACMode.DRY, 2, None, id="dry"),
        pytest.param(HVACMode.FAN_ONLY, 3, None, id="fan_only"),
        pytest.param(HVACMode.HEAT, 4, 20.5, id="heat"),
        pytest.param(HVACMode.AUTO, 0, 20.0, id="auto_heat"),
    ],
)
async def test_skudo_set_hvac_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    hvac_mode: HVACMode,
    expected_mode_reg: int,
    expected_target_temp: float | None,
) -> None:
    """Test changing HVAC modes on SKUDO DC Inverter."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_HVAC_MODE: hvac_mode},
        blocking=True,
    )

    assert unit.holding[28302] == expected_mode_reg
    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.state == hvac_mode
    assert state.attributes.get(ATTR_TEMPERATURE) == expected_target_temp


async def test_skudo_auto_mode_cool_running_regime(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test SKUDO in AUTO mode uses auto_cool setpoint when running_mode is COOL."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.input[46807] = 0
    await init_integration.runtime_data.async_refresh()
    await hass.async_block_till_done()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.AUTO},
        blocking=True,
    )

    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.AUTO
    assert state.attributes[ATTR_TEMPERATURE] == 26.0

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_TEMPERATURE: 24.5},
        blocking=True,
    )

    assert unit.holding[28312] == 245
    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_TEMPERATURE] == 24.5


async def test_skudo_auto_unknown_running_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test SKUDO in AUTO with unknown 46807 reports None and rejects writes."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.input[46807] = 0xFFFF
    await init_integration.runtime_data.async_refresh()
    await hass.async_block_till_done()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.AUTO},
        blocking=True,
    )

    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.AUTO
    assert state.attributes.get(ATTR_TEMPERATURE) is None

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_TEMPERATURE: 23.0},
            blocking=True,
        )

    assert unit.holding[28312] == 260
    assert unit.holding[28313] == 200


async def test_skudo_contextual_switch_to_auto_uses_refreshed_running_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test set_temperature switching to AUTO reads 46807 and turns on last."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID},
        blocking=True,
    )
    # Initial cached running_mode is HEAT (1); hardware flipped 46807 to COOL (0)
    unit.input[46807] = 0
    writes: list[tuple[int, list[int] | list[bool]]] = []
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {
                ATTR_ENTITY_ID: SKUDO_ENTITY_ID,
                ATTR_HVAC_MODE: HVACMode.AUTO,
                ATTR_TEMPERATURE: 24.5,
            },
            blocking=True,
        )
    finally:
        unsub()

    assert writes == [
        (28302, [0]),
        (28312, [245]),
        (28301, [1]),
    ]
    assert unit.holding[28301] == 1
    assert unit.holding[28302] == 0
    assert unit.holding[28312] == 245
    assert unit.holding[28313] == 200


async def test_skudo_auto_set_temperature_reads_fresh_running_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test temperature-only command in AUTO reads fresh 46807 before writing."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.AUTO},
        blocking=True,
    )
    # Cached running_mode is HEAT (1); hardware switches to COOL (0) between polls
    unit.input[46807] = 0

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_TEMPERATURE: 24.5},
        blocking=True,
    )

    assert unit.holding[28312] == 245
    assert unit.holding[28313] == 200


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ModbusTimeoutError("timeout"), id="timeout_exception"),
        pytest.param(ModbusError("read error"), id="incomplete_report"),
    ],
)
async def test_skudo_auto_set_temperature_aborts_when_running_mode_read_fails(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    error: ModbusError,
) -> None:
    """Test AUTO setpoint write aborts if fresh 46807 read fails."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.AUTO},
        blocking=True,
    )
    unit.input[46807] = 0
    unit.fail_read(46807, error, register_type="input")

    with pytest.raises(HomeAssistantError) as err_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_TEMPERATURE: 24.5},
            blocking=True,
        )

    assert isinstance(err_info.value.__cause__, ModbusError)
    assert unit.holding[28312] == 260
    assert unit.holding[28313] == 200


async def test_skudo_contextual_switch_to_auto_aborts_when_readings_refresh_fails(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test switching from OFF to AUTO aborts without powering on if 46807 fails."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID},
        blocking=True,
    )
    unit.fail_read(46807, ModbusTimeoutError("timeout"), register_type="input")

    with pytest.raises(HomeAssistantError) as err_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {
                ATTR_ENTITY_ID: SKUDO_ENTITY_ID,
                ATTR_HVAC_MODE: HVACMode.AUTO,
                ATTR_TEMPERATURE: 24.5,
            },
            blocking=True,
        )

    assert isinstance(err_info.value.__cause__, ModbusError)
    assert err_info.value.translation_key == "write_failed"
    assert err_info.value.translation_placeholders == {
        "error": "ModbusTimeoutError: timeout"
    }
    assert unit.holding[28301] == 0
    assert unit.holding[28302] == 4
    assert unit.holding[28312] == 260
    assert unit.holding[28313] == 200


async def test_skudo_invalid_temp_bounds_fallback_to_defaults(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test SKUDO min/max temp registers accept 10-35 °C and fall back outside."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.holding[28309] = 100
    unit.holding[28308] = 350

    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_MIN_TEMP] == 10.0
    assert state.attributes[ATTR_MAX_TEMP] == 35.0

    # Out-of-range (< 10.0 / > 35.0) falls back to 18.0 / 30.0.
    unit.holding[28309] = 95
    unit.holding[28308] = 355

    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_MIN_TEMP] == 18.0
    assert state.attributes[ATTR_MAX_TEMP] == 30.0

    # Inverted bounds (min >= max) fall back to 18.0 / 30.0.
    unit.holding[28309] = 280
    unit.holding[28308] = 200

    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_MIN_TEMP] == 18.0
    assert state.attributes[ATTR_MAX_TEMP] == 30.0


async def test_skudo_set_hvac_mode_off_and_back_on(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test turning SKUDO off via HVACMode.OFF and back on via HVACMode.COOL."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.OFF},
        blocking=True,
    )

    assert unit.holding[28301] == 0
    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF
    assert state.attributes.get(ATTR_TEMPERATURE) is None

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.COOL},
        blocking=True,
    )

    assert unit.holding[28301] == 1
    assert unit.holding[28302] == 1
    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.COOL


async def test_ikaro_turn_off_stops_fan_and_turn_on_restores_fan(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test IKARO HW stops fan on turn_off and restores last fan speed on turn_on."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    assert unit.holding[28303] == 3

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )

    assert unit.holding[28301] == 0
    assert unit.holding[28303] == 0
    state = hass.states.get(IKARO_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_FAN_MODE] == FAN_OFF

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )

    assert unit.holding[28301] == 1
    assert unit.holding[28303] == 3
    state = hass.states.get(IKARO_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_FAN_MODE] == FAN_MEDIUM


async def test_ikaro_set_hvac_mode_from_off(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test setting an active HVACMode on IKARO when off restores fan."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.OFF},
        blocking=True,
    )
    assert unit.holding[28301] == 0
    assert unit.holding[28303] == 0

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.COOL},
        blocking=True,
    )
    assert unit.holding[28301] == 1
    assert unit.holding[28302] == 1
    assert unit.holding[28303] == 3


@pytest.mark.parametrize(
    ("fan_mode", "expected_reg"),
    [
        pytest.param(FAN_SUPER_SILENCE, 1, id="super_silence"),
        pytest.param(FAN_LOW, 2, id="low"),
        pytest.param(FAN_MEDIUM, 3, id="medium"),
        pytest.param(FAN_HIGH, 4, id="high"),
        pytest.param(FAN_AUTO, 6, id="auto"),
    ],
)
async def test_set_fan_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    fan_mode: str,
    expected_reg: int,
) -> None:
    """Test setting each supported fan mode."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_FAN_MODE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_FAN_MODE: fan_mode},
        blocking=True,
    )

    assert unit.holding[28303] == expected_reg
    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_FAN_MODE] == fan_mode


@pytest.mark.parametrize(
    ("initial_mode_reg", "temperature", "expected_reg"),
    [
        pytest.param(1, 24.0, 28310, id="cool"),
        pytest.param(4, 21.5, 28311, id="heat"),
        pytest.param(0, 19.5, 28313, id="auto_heat"),
    ],
)
async def test_skudo_set_temperature_in_current_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
    initial_mode_reg: int,
    temperature: float,
    expected_reg: int,
) -> None:
    """Test setting target temperature writes the register matching the active mode."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.holding[28302] = initial_mode_reg
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_TEMPERATURE: temperature},
        blocking=True,
    )

    assert unit.holding[expected_reg] == int(temperature * 10)
    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_TEMPERATURE] == temperature


async def test_set_temperature_with_hvac_mode_from_off(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test set_temperature with hvac_mode while off turns on, sets mode and temp."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID},
        blocking=True,
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: SKUDO_ENTITY_ID,
            ATTR_HVAC_MODE: HVACMode.COOL,
            ATTR_TEMPERATURE: 24.5,
        },
        blocking=True,
    )

    assert unit.holding[28301] == 1
    assert unit.holding[28302] == 1
    assert unit.holding[28310] == 245


async def test_ikaro_set_temperature_with_hvac_mode_and_off(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test set_temperature with hvac_mode on IKARO HW (active mode and OFF)."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: IKARO_ENTITY_ID,
            ATTR_HVAC_MODE: HVACMode.COOL,
            ATTR_TEMPERATURE: 24.0,
        },
        blocking=True,
    )
    assert unit.holding[28302] == 1
    assert unit.holding[28310] == 240

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: IKARO_ENTITY_ID,
            ATTR_HVAC_MODE: HVACMode.OFF,
            ATTR_TEMPERATURE: 22.0,
        },
        blocking=True,
    )
    assert unit.holding[28301] == 0


async def test_set_temperature_rejects_unsupported_hvac_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test set_temperature rejects hvac_mode not supported by the entity."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    writes: list[int] = []
    unsub = unit.on_write(lambda event: writes.append(event.address))
    try:
        with pytest.raises(ServiceValidationError) as ikaro_err:
            await hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_SET_TEMPERATURE,
                {
                    ATTR_ENTITY_ID: IKARO_ENTITY_ID,
                    ATTR_HVAC_MODE: HVACMode.AUTO,
                    ATTR_TEMPERATURE: 22.0,
                },
                blocking=True,
            )
        assert ikaro_err.value.translation_key == "unsupported_hvac_mode"

        with pytest.raises(ServiceValidationError) as skudo_err:
            await hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_SET_TEMPERATURE,
                {
                    ATTR_ENTITY_ID: SKUDO_ENTITY_ID,
                    ATTR_HVAC_MODE: HVACMode.HEAT_COOL,
                    ATTR_TEMPERATURE: 22.0,
                },
                blocking=True,
            )
        assert skudo_err.value.translation_key == "unsupported_hvac_mode"
    finally:
        unsub()

    assert writes == []


@pytest.mark.parametrize(
    ("entity_id", "hvac_mode"),
    [
        pytest.param(SKUDO_ENTITY_ID, HVACMode.OFF, id="skudo_off"),
        pytest.param(SKUDO_ENTITY_ID, HVACMode.DRY, id="skudo_dry"),
        pytest.param(SKUDO_ENTITY_ID, HVACMode.FAN_ONLY, id="skudo_fan_only"),
        pytest.param(IKARO_ENTITY_ID, HVACMode.OFF, id="ikaro_off"),
        pytest.param(IKARO_ENTITY_ID, HVACMode.DRY, id="ikaro_dry"),
        pytest.param(IKARO_ENTITY_ID, HVACMode.FAN_ONLY, id="ikaro_fan_only"),
    ],
)
async def test_set_temperature_rejects_modes_without_setpoint(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    entity_id: str,
    hvac_mode: HVACMode,
) -> None:
    """Test temperature-only call raises ServiceValidationError in OFF/DRY/FAN_ONLY."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: entity_id, ATTR_HVAC_MODE: hvac_mode},
        blocking=True,
    )
    assert (state := hass.states.get(entity_id)) is not None
    assert state.attributes.get(ATTR_TEMPERATURE) is None

    writes: list[int] = []
    unsub = unit.on_write(lambda event: writes.append(event.address))
    try:
        with pytest.raises(ServiceValidationError) as err_info:
            await hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_SET_TEMPERATURE,
                {ATTR_ENTITY_ID: entity_id, ATTR_TEMPERATURE: 22.5},
                blocking=True,
            )
    finally:
        unsub()

    assert err_info.value.translation_key == "cannot_set_temperature_in_mode"
    assert writes == []


async def test_set_temperature_with_dry_hvac_mode_changes_mode_only(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test set_temperature with hvac_mode=DRY switches mode without writing 28310."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID},
        blocking=True,
    )
    writes: list[tuple[int, list[int] | list[bool]]] = []
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {
                ATTR_ENTITY_ID: SKUDO_ENTITY_ID,
                ATTR_HVAC_MODE: HVACMode.DRY,
                ATTR_TEMPERATURE: 23.0,
            },
            blocking=True,
        )
    finally:
        unsub()

    assert writes == [
        (28302, [2]),
        (28301, [1]),
    ]
    assert unit.holding[28310] == 255


async def test_ikaro_set_temperature_writes_setpoint_before_power_on(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test turning IKARO on via set_temperature works even if register was 0."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.holding[28311] = 0
    await init_ikaro_integration.runtime_data.async_refresh()
    await hass.async_block_till_done()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )

    writes: list[tuple[int, list[int] | list[bool]]] = []
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {
                ATTR_ENTITY_ID: IKARO_ENTITY_ID,
                ATTR_HVAC_MODE: HVACMode.HEAT,
                ATTR_TEMPERATURE: 26.0,
            },
            blocking=True,
        )
    finally:
        unsub()

    assert writes == [
        (28302, [4]),
        (28311, [260]),
        (28301, [1]),
        (28303, [3]),
    ]


@pytest.mark.parametrize(
    ("hvac_mode", "target_reg", "target_raw"),
    [
        pytest.param(HVACMode.HEAT, 28311, 0, id="heat_zero"),
        pytest.param(HVACMode.HEAT, 28311, 150, id="heat_below_min"),
        pytest.param(HVACMode.COOL, 28310, 0, id="cool_zero"),
        pytest.param(HVACMode.COOL, 28310, 350, id="cool_above_max"),
        pytest.param(HVACMode.HEAT, 28311, None, id="heat_none"),
    ],
)
async def test_ikaro_set_hvac_mode_requires_valid_target_when_off(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    hvac_mode: HVACMode,
    target_reg: int,
    target_raw: int | None,
) -> None:
    """Test set_hvac_mode from off rejects invalid target without writing."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    coordinator = init_ikaro_integration.runtime_data
    if target_raw is not None:
        unit.holding[target_reg] = target_raw
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )
    if target_raw is None:
        coordinator.device.settings._values.pop("target_temp_heat", None)
        coordinator.async_update_listeners()
        await hass.async_block_till_done()

    writes: list[tuple[int, list[int] | list[bool]]] = []
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        with pytest.raises(ServiceValidationError) as err_info:
            await hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_SET_HVAC_MODE,
                {ATTR_ENTITY_ID: IKARO_ENTITY_ID, ATTR_HVAC_MODE: hvac_mode},
                blocking=True,
            )
    finally:
        unsub()

    assert err_info.value.translation_key == "missing_target_temperature"
    assert err_info.value.translation_placeholders == {
        "hvac_mode": hvac_mode.value,
        "min_temp": "18.0",
        "max_temp": "30.0",
    }
    assert writes == []


async def test_ikaro_turn_on_requires_valid_target_and_allows_fan_only(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test turn_on rejects missing setpoint in HEAT/COOL, allows FAN_ONLY."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.holding[28311] = 0
    await init_ikaro_integration.runtime_data.async_refresh()
    await hass.async_block_till_done()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )

    writes: list[tuple[int, list[int] | list[bool]]] = []
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        with pytest.raises(ServiceValidationError) as err_info:
            await hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_TURN_ON,
                {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
                blocking=True,
            )
    finally:
        unsub()

    assert err_info.value.translation_key == "missing_target_temperature"
    assert writes == []

    # Calling async_set_temperature with hvac_mode only and no temperature also rejects.
    entity_comp = hass.data["entity_components"][CLIMATE_DOMAIN]
    ikaro_entity = entity_comp.get_entity(IKARO_ENTITY_ID)
    assert ikaro_entity is not None
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        with pytest.raises(ServiceValidationError) as temp_err_info:
            await ikaro_entity.async_set_temperature(hvac_mode=HVACMode.HEAT)
    finally:
        unsub()

    assert temp_err_info.value.translation_key == "missing_target_temperature"
    assert writes == []

    # FAN_ONLY does not require a target temperature to power on.
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.FAN_ONLY},
            blocking=True,
        )
    finally:
        unsub()

    assert writes == [
        (28302, [3]),
        (28301, [1]),
        (28303, [3]),
    ]


async def test_write_error_raises_home_assistant_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test a ModbusError during a write translates to HomeAssistantError."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.fail_write(28303, ModbusError("write failed"))

    with pytest.raises(HomeAssistantError) as err_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_FAN_MODE,
            {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_FAN_MODE: FAN_HIGH},
            blocking=True,
        )

    assert err_info.value.translation_key == "write_failed"
    assert err_info.value.translation_placeholders == {
        "error": "ModbusError: write failed"
    }


async def test_write_retries_transient_timeout(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test a transient ModbusTimeoutError during a write recovers on retry."""
    coordinator = init_integration.runtime_data
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    original_set_fan = coordinator.device.async_set_fan_speed
    attempts = 0

    async def flaky_set_fan(speed: FanSpeed) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ModbusTimeoutError("transient timeout")
        await original_set_fan(speed)

    with patch.object(
        coordinator.device, "async_set_fan_speed", side_effect=flaky_set_fan
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_FAN_MODE,
            {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_FAN_MODE: FAN_HIGH},
            blocking=True,
        )

    assert attempts == 2
    assert unit.holding[28303] == 4


async def test_write_raises_after_exhausting_transient_retries(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test persistent ModbusTimeoutError raises HomeAssistantError after retries."""
    coordinator = init_integration.runtime_data

    with (
        patch.object(
            coordinator.device,
            "async_set_fan_speed",
            side_effect=ModbusTimeoutError("persistent timeout"),
        ) as mock_write,
        pytest.raises(HomeAssistantError) as err_info,
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_FAN_MODE,
            {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_FAN_MODE: FAN_HIGH},
            blocking=True,
        )

    assert mock_write.call_count == 4
    assert err_info.value.translation_key == "write_failed"


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ModbusConnectionError("disconnected"), id="connection"),
        pytest.param(IllegalFunctionError(), id="illegal_function"),
        pytest.param(IllegalDataAddressError(), id="illegal_address"),
        pytest.param(IllegalDataValueError(), id="illegal_value"),
    ],
)
async def test_write_no_retry_on_non_transient_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    error: ModbusError,
) -> None:
    """Test connection and explicit Modbus rejections fail without retrying."""
    coordinator = init_integration.runtime_data

    with (
        patch.object(
            coordinator.device,
            "async_set_fan_speed",
            side_effect=error,
        ) as mock_write,
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_FAN_MODE,
            {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_FAN_MODE: FAN_HIGH},
            blocking=True,
        )

    assert mock_write.call_count == 1


async def test_write_retries_transient_busy_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test transient ServerDeviceBusyError retries and succeeds."""
    coordinator = init_integration.runtime_data
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    original_set_fan = coordinator.device.async_set_fan_speed
    attempts = 0

    async def busy_once(speed: FanSpeed) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ServerDeviceBusyError()
        await original_set_fan(speed)

    with patch.object(coordinator.device, "async_set_fan_speed", side_effect=busy_once):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_FAN_MODE,
            {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_FAN_MODE: FAN_HIGH},
            blocking=True,
        )

    assert attempts == 2
    assert unit.holding[28303] == 4


async def test_ikaro_turn_off_retries_on_transient_fan_timeout(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test IKARO turn_off recovers when the second write (28303) times out once."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    original_write = unit.write_registers
    written: list[tuple[int, list[int]]] = []
    fan_attempts = 0

    async def timeout_fan_once(address: int, values: list[int]) -> None:
        nonlocal fan_attempts
        written.append((address, list(values)))
        if address == 28303:
            fan_attempts += 1
            if fan_attempts == 1:
                raise ModbusTimeoutError("fan timeout")
        await original_write(address, values)

    with patch.object(unit, "write_registers", side_effect=timeout_fan_once):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
            blocking=True,
        )

    assert written == [(28301, [0]), (28303, [0]), (28301, [0]), (28303, [0])]
    assert unit.holding[28301] == 0
    assert unit.holding[28303] == 0
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_FAN_MODE] == FAN_OFF


async def test_ikaro_turn_on_retries_on_transient_fan_timeout(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test IKARO turn_on recovers when the second write (28303) times out once."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )

    original_write = unit.write_registers
    written: list[tuple[int, list[int]]] = []
    fan_attempts = 0

    async def timeout_fan_once(address: int, values: list[int]) -> None:
        nonlocal fan_attempts
        written.append((address, list(values)))
        if address == 28303:
            fan_attempts += 1
            if fan_attempts == 1:
                raise ModbusTimeoutError("fan timeout")
        await original_write(address, values)

    with patch.object(unit, "write_registers", side_effect=timeout_fan_once):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
            blocking=True,
        )

    assert written == [(28301, [1]), (28303, [3]), (28303, [3])]
    assert unit.holding[28301] == 1
    assert unit.holding[28303] == 3
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_FAN_MODE] == FAN_MEDIUM


async def test_ikaro_single_register_turn_on_retries_on_timeout(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test IKARO turn_on with active fan speed (1 write) still retries on timeout."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.holding[28301] = 0
    unit.holding[28303] = 2
    coordinator = init_ikaro_integration.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    original_write = unit.write_registers
    attempts = 0

    async def timeout_once(address: int, values: list[int]) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ModbusTimeoutError("power timeout")
        await original_write(address, values)

    with patch.object(unit, "write_registers", side_effect=timeout_once):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
            blocking=True,
        )

    assert attempts == 2
    assert unit.holding[28301] == 1


async def test_compound_write_first_error_no_unawaited_warning(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test failing the first write in a compound call emits no RuntimeWarning."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )
    unit.fail_write(28302, ModbusError("mode write failed"))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        with pytest.raises(HomeAssistantError) as err_info:
            await hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_SET_TEMPERATURE,
                {
                    ATTR_ENTITY_ID: IKARO_ENTITY_ID,
                    ATTR_HVAC_MODE: HVACMode.HEAT,
                    ATTR_TEMPERATURE: 26.0,
                },
                blocking=True,
            )
        gc.collect()

    assert isinstance(err_info.value.__cause__, ModbusError)
    assert not [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert unit.holding[28311] == 210
    assert unit.holding[28301] == 0


async def test_compound_write_partial_error_refreshes_state(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test a failure after partial writes refreshes coordinator state and re-raises."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )
    unit.fail_write(28301, ModbusError("power write failed"))

    with pytest.raises(HomeAssistantError) as err_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {
                ATTR_ENTITY_ID: IKARO_ENTITY_ID,
                ATTR_HVAC_MODE: HVACMode.HEAT,
                ATTR_TEMPERATURE: 26.0,
            },
            blocking=True,
        )

    assert isinstance(err_info.value.__cause__, ModbusError)
    coordinator = init_ikaro_integration.runtime_data
    assert coordinator.device.settings.target_temp_heat == 26.0


async def test_ikaro_single_call_partial_power_error_refreshes_state(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test a partial write inside async_set_power refreshes state on error."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.fail_write(28303, ModbusError("fan write failed"))

    with pytest.raises(HomeAssistantError) as err_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
            blocking=True,
        )

    assert isinstance(err_info.value.__cause__, ModbusError)
    assert err_info.value.translation_key == "write_failed"
    assert err_info.value.translation_placeholders == {
        "error": "ModbusError: fan write failed"
    }
    assert unit.holding[28301] == 0
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.OFF

    # Simulate unit off with fan OFF; turn_on writes 28301=1 then fails on 28303
    unit.holding[28303] = 0
    coordinator = init_ikaro_integration.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError) as err_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
            blocking=True,
        )

    assert isinstance(err_info.value.__cause__, ModbusError)
    assert unit.holding[28301] == 1
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.HEAT


async def test_device_command_lock_serializes_across_platforms(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test per-device command_lock prevents cross-platform write interleaving."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: SKUDO_ENTITY_ID},
        blocking=True,
    )

    coordinator = init_integration.runtime_data
    first_write_started = asyncio.Event()
    release_first_write = asyncio.Event()
    original_set_mode = coordinator.device.async_set_mode

    async def _slow_set_mode(mode: object) -> None:
        first_write_started.set()
        await release_first_write.wait()
        await original_set_mode(mode)

    writes: list[int] = []
    unsub = unit.on_write(lambda event: writes.append(event.address))
    try:
        with patch.object(coordinator.device, "async_set_mode", _slow_set_mode):
            climate_task = asyncio.create_task(
                hass.services.async_call(
                    CLIMATE_DOMAIN,
                    SERVICE_SET_TEMPERATURE,
                    {
                        ATTR_ENTITY_ID: SKUDO_ENTITY_ID,
                        ATTR_HVAC_MODE: HVACMode.COOL,
                        ATTR_TEMPERATURE: 24.5,
                    },
                    blocking=True,
                )
            )
            await first_write_started.wait()
            switch_task = asyncio.create_task(
                hass.services.async_call(
                    SWITCH_DOMAIN,
                    SERVICE_TURN_ON,
                    {
                        ATTR_ENTITY_ID: (
                            "switch.radiantore_skudo_dc_inverter_21_sleep_mode"
                        )
                    },
                    blocking=True,
                )
            )
            await asyncio.sleep(0)
            release_first_write.set()
            await asyncio.gather(climate_task, switch_task)
    finally:
        unsub()

    assert writes == [28302, 28310, 28301, 28305]


async def test_set_temperature_revalidates_bounds_under_command_lock(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test set_temperature re-checks live bounds after waiting on command_lock."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    coordinator = init_integration.runtime_data
    max_write_started = asyncio.Event()
    release_max_write = asyncio.Event()
    original_set_max = coordinator.device.async_set_max_target_temp

    async def _slow_set_max(value: float) -> None:
        max_write_started.set()
        await release_max_write.wait()
        await original_set_max(value)

    with patch.object(coordinator.device, "async_set_max_target_temp", _slow_set_max):
        max_task = asyncio.create_task(
            hass.services.async_call(
                NUMBER_DOMAIN,
                SERVICE_SET_VALUE,
                {
                    ATTR_ENTITY_ID: (
                        "number.radiantore_skudo_dc_inverter_21_maximum_target_temperature"
                    ),
                    ATTR_VALUE: 24.0,
                },
                blocking=True,
            )
        )
        await max_write_started.wait()
        # Core validates 29.0 against the still-30.0 max_temp, then waits on lock
        climate_task = asyncio.create_task(
            hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_SET_TEMPERATURE,
                {ATTR_ENTITY_ID: SKUDO_ENTITY_ID, ATTR_TEMPERATURE: 29.0},
                blocking=True,
            )
        )
        await asyncio.sleep(0)
        release_max_write.set()
        await max_task
        with pytest.raises(ServiceValidationError) as err_info:
            await climate_task

    assert err_info.value.translation_key == "temperature_out_of_range"
    assert unit.holding[28308] == 240
    assert unit.holding[28311] == 205


async def test_none_settings_handling(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    init_ikaro_integration: MockConfigEntry,
) -> None:
    """Test properties return None/defaults cleanly if settings fields are None."""
    skudo_coord = init_integration.runtime_data
    skudo_settings = skudo_coord.device.settings
    skudo_settings._values.clear()
    skudo_coord.async_update_listeners()
    await hass.async_block_till_done()

    state = hass.states.get(SKUDO_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_MIN_TEMP] == 18.0
    assert state.attributes[ATTR_MAX_TEMP] == 30.0

    # Power True but mode None on both SKUDO and IKARO
    skudo_settings._values["power"] = True
    skudo_coord.async_update_listeners()

    ikaro_coord = init_ikaro_integration.runtime_data
    ikaro_settings = ikaro_coord.device.settings
    ikaro_settings._values.clear()
    ikaro_settings._values["power"] = True
    ikaro_coord.async_update_listeners()
    await hass.async_block_till_done()

    assert (skudo_state := hass.states.get(SKUDO_ENTITY_ID)) is not None
    assert skudo_state.state == STATE_UNKNOWN
    assert (ikaro_state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert ikaro_state.state == STATE_UNKNOWN


async def test_climate_optimistic_state_reconciles_on_next_poll(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test climate writes update optimistically without polling and reconcile later."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)

    # Advance near the end of the current poll interval to verify writes reset it.
    freezer.tick(timedelta(seconds=SCAN_INTERVAL - 2))

    with patch.object(
        unit, "read_holding_registers", wraps=unit.read_holding_registers
    ) as mock_read:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
            blocking=True,
        )
        assert mock_read.call_count == 0

    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_FAN_MODE] == FAN_OFF

    # Simulate hardware rejecting/ignoring the off command; poll timer was reset,
    # so 5s later the optimistic state still holds.
    unit.holding[28301] = 1
    unit.holding[28303] = 3
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.OFF

    # Once the reset SCAN_INTERVAL elapses, the real poll reconciles to hardware.
    freezer.tick(timedelta(seconds=SCAN_INTERVAL - 5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_FAN_MODE] == FAN_MEDIUM


async def test_climate_optimistic_merges_consecutive_writes(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test consecutive commands before a poll merge optimistic state cleanly."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)

    # Turn off, then immediately switch to COOL and change temperature before any poll.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_FAN_MODE] == FAN_OFF

    writes: list[tuple[int, list[int] | list[bool]]] = []
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.COOL},
            blocking=True,
        )
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID, ATTR_TEMPERATURE: 24.5},
            blocking=True,
        )
    finally:
        unsub()

    assert writes == [
        (28302, [1]),
        (28301, [1]),
        (28303, [3]),
        (28310, [245]),
    ]
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.COOL
    assert state.attributes[ATTR_FAN_MODE] == FAN_MEDIUM
    assert state.attributes[ATTR_TEMPERATURE] == 24.5


async def test_climate_optimistic_cleared_on_poll_failure(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test optimistic overrides clear when a subsequent poll fails."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.OFF

    # Device keeps 28301=1 on hardware and times out on the next poll.
    unit.holding[28301] = 1
    unit.fail_read(46801, ModbusTimeoutError("timeout"), register_type="input")
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == "unavailable"


async def test_climate_optimistic_survives_stale_inflight_poll(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll started before a write does not clear the new optimistic state."""
    coordinator = init_ikaro_integration.runtime_data
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    poll_started = asyncio.Event()
    release_poll = asyncio.Event()
    original_read = unit.read_holding_registers
    intercept_once = True

    async def stale_inflight_read(address: int, count: int) -> list[int]:
        nonlocal intercept_once
        if address == 28301 and intercept_once:
            intercept_once = False
            poll_started.set()
            await release_poll.wait()
            # Return pre-off stale registers even though turn_off already wrote 0
            return [1, 4, 3]
        return await original_read(address, count)

    unit.input[46801] = 215
    with patch.object(unit, "read_holding_registers", side_effect=stale_inflight_read):
        poll_task = asyncio.create_task(coordinator.async_refresh())
        await poll_started.wait()

        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
            blocking=True,
        )
        assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
        assert state.state == HVACMode.OFF
        assert state.attributes[ATTR_FAN_MODE] == FAN_OFF

        release_poll.set()
        await poll_task
        await hass.async_block_till_done()

    # The stale poll updated ambient temp, but kept the optimistic OFF state.
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_FAN_MODE] == FAN_OFF
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 21.5

    # The next real poll started after the write reconciles with hardware truth.
    unit.holding[28301] = 1
    unit.holding[28303] = 3
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_FAN_MODE] == FAN_MEDIUM


async def test_ikaro_last_fan_speed_persists_across_reload(
    hass: HomeAssistant,
    init_ikaro_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test IKARO restores the last active fan speed after turn_off and reload."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_FAN_MODE,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID, ATTR_FAN_MODE: FAN_LOW},
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
        blocking=True,
    )
    assert unit.holding[28303] == 0

    await hass.config_entries.async_reload(init_ikaro_integration.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(IKARO_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_FAN_MODE] == FAN_OFF

    writes: list[tuple[int, list[int] | list[bool]]] = []
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
            blocking=True,
        )
    finally:
        unsub()

    assert writes == [(28301, [1]), (28303, [2])]
    state = hass.states.get(IKARO_ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_FAN_MODE] == FAN_LOW


async def test_ikaro_restores_fan_speed_from_extra_data_when_off_at_startup(
    hass: HomeAssistant,
    mock_ikaro_config_entry: MockConfigEntry,
    mock_connection: MockModbusConnection,
    mock_get_unit: MagicMock,
) -> None:
    """Test IKARO restores fan speed from RestoreEntity extra data on cold start."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.input.clear()
    unit.holding.clear()
    seed_ikaro(unit)
    unit.holding[28301] = 0
    unit.holding[28303] = 0

    mock_restore_cache_with_extra_data(
        hass,
        [(State(IKARO_ENTITY_ID, HVACMode.OFF), {"last_fan_speed": "HIGH"})],
    )
    mock_ikaro_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_ikaro_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    writes: list[tuple[int, list[int] | list[bool]]] = []
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
            blocking=True,
        )
    finally:
        unsub()

    assert writes == [(28301, [1]), (28303, [4])]
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.attributes[ATTR_FAN_MODE] == FAN_HIGH


@pytest.mark.parametrize(
    "stored_extra",
    [
        pytest.param(None, id="no_stored_data"),
        pytest.param({"last_fan_speed": 123}, id="non_string"),
        pytest.param({"last_fan_speed": "BOGUS"}, id="unknown_name"),
        pytest.param({"last_fan_speed": "OFF"}, id="off_speed"),
    ],
)
async def test_ikaro_requires_fan_mode_when_unknown_at_startup(
    hass: HomeAssistant,
    mock_ikaro_config_entry: MockConfigEntry,
    mock_connection: MockModbusConnection,
    mock_get_unit: MagicMock,
    stored_extra: dict[str, object] | None,
) -> None:
    """Test turning on IKARO with unknown fan speed raises without Modbus writes."""
    unit = mock_connection.for_unit(MOCK_UNIT_ID)
    unit.input.clear()
    unit.holding.clear()
    seed_ikaro(unit)
    unit.holding[28301] = 0
    unit.holding[28303] = 0

    if stored_extra is not None:
        mock_restore_cache_with_extra_data(
            hass,
            [(State(IKARO_ENTITY_ID, HVACMode.OFF), stored_extra)],
        )
    mock_ikaro_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_ikaro_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    writes: list[tuple[int, list[int] | list[bool]]] = []
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        for service, data in (
            (SERVICE_TURN_ON, {ATTR_ENTITY_ID: IKARO_ENTITY_ID}),
            (
                SERVICE_SET_HVAC_MODE,
                {ATTR_ENTITY_ID: IKARO_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.HEAT},
            ),
            (
                SERVICE_SET_TEMPERATURE,
                {
                    ATTR_ENTITY_ID: IKARO_ENTITY_ID,
                    ATTR_HVAC_MODE: HVACMode.HEAT,
                    ATTR_TEMPERATURE: 25.0,
                },
            ),
        ):
            with pytest.raises(ServiceValidationError) as err_info:
                await hass.services.async_call(
                    CLIMATE_DOMAIN,
                    service,
                    data,
                    blocking=True,
                )
            assert err_info.value.translation_key == "missing_fan_mode"
            assert writes == []
    finally:
        unsub()

    # Selecting a fan mode first populates 28303 and allows turning on cleanly.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_FAN_MODE,
        {ATTR_ENTITY_ID: IKARO_ENTITY_ID, ATTR_FAN_MODE: FAN_LOW},
        blocking=True,
    )
    writes.clear()
    unsub = unit.on_write(lambda event: writes.append((event.address, event.values)))
    try:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: IKARO_ENTITY_ID},
            blocking=True,
        )
    finally:
        unsub()

    assert writes == [(28301, [1])]
    assert (state := hass.states.get(IKARO_ENTITY_ID)) is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_FAN_MODE] == FAN_LOW


async def test_skudo_extra_restore_state_data_is_none(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test SKUDO does not store IKARO-specific extra restore state data."""
    entity_comp = hass.data["entity_components"][CLIMATE_DOMAIN]
    skudo_entity = entity_comp.get_entity(SKUDO_ENTITY_ID)
    assert skudo_entity is not None
    assert skudo_entity.extra_restore_state_data is None
