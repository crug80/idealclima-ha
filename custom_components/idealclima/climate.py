"""Climate platform for the Ideal Clima integration."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any, override

from idealclima_modbus import (
    FanSpeed,
    IkaroHW,
    IkaroMode,
    SkudoDCInverter,
    SkudoMode,
    SkudoRunningMode,
)
from modbus_connection import ModbusError

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_OFF,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_HALVES, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .const import (
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    DOMAIN,
    MAX_LIMIT_TEMP,
    MIN_LIMIT_TEMP,
)
from .coordinator import IdealclimaConfigEntry, IdealclimaDataUpdateCoordinator
from .entity import IdealclimaEntity
from .helpers import (
    async_poll_with_retries,
    format_failed_report,
    format_modbus_error,
)

PARALLEL_UPDATES = 1

FAN_SUPER_SILENCE = "super_silence"

FAN_SPEED_TO_HA: dict[FanSpeed, str] = {
    FanSpeed.SUPER_SILENCE: FAN_SUPER_SILENCE,
    FanSpeed.LOW: FAN_LOW,
    FanSpeed.MEDIUM: FAN_MEDIUM,
    FanSpeed.HIGH: FAN_HIGH,
    FanSpeed.AUTO: FAN_AUTO,
}
HA_TO_FAN_SPEED: dict[str, FanSpeed] = {
    value: key for key, value in FAN_SPEED_TO_HA.items()
}

IKARO_MODE_TO_HA: dict[IkaroMode, HVACMode] = {
    IkaroMode.OFF: HVACMode.OFF,
    IkaroMode.COOL: HVACMode.COOL,
    IkaroMode.DRY: HVACMode.DRY,
    IkaroMode.FAN_ONLY: HVACMode.FAN_ONLY,
    IkaroMode.HEAT: HVACMode.HEAT,
}
HA_TO_IKARO_MODE: dict[HVACMode, IkaroMode] = {
    HVACMode.COOL: IkaroMode.COOL,
    HVACMode.DRY: IkaroMode.DRY,
    HVACMode.FAN_ONLY: IkaroMode.FAN_ONLY,
    HVACMode.HEAT: IkaroMode.HEAT,
}

SKUDO_MODE_TO_HA: dict[SkudoMode, HVACMode] = {
    SkudoMode.AUTO: HVACMode.AUTO,
    SkudoMode.COOL: HVACMode.COOL,
    SkudoMode.DRY: HVACMode.DRY,
    SkudoMode.FAN_ONLY: HVACMode.FAN_ONLY,
    SkudoMode.HEAT: HVACMode.HEAT,
}
HA_TO_SKUDO_MODE: dict[HVACMode, SkudoMode] = {
    HVACMode.AUTO: SkudoMode.AUTO,
    HVACMode.COOL: SkudoMode.COOL,
    HVACMode.DRY: SkudoMode.DRY,
    HVACMode.FAN_ONLY: SkudoMode.FAN_ONLY,
    HVACMode.HEAT: SkudoMode.HEAT,
}


@dataclass(slots=True)
class _OptimisticClimateState:
    """Optimistic climate values applied after acknowledged Modbus writes."""

    power: bool | None = None
    mode: IkaroMode | SkudoMode | None = None
    fan_speed: FanSpeed | None = None
    target_temp_cool: float | None = None
    target_temp_heat: float | None = None
    target_temp_auto_cool: float | None = None
    target_temp_auto_heat: float | None = None


@dataclass(frozen=True, slots=True)
class _IkaroExtraStoredData(ExtraStoredData):
    """Extra stored data persisting IKARO's last active fan speed."""

    last_fan_speed: FanSpeed

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation of the stored data."""
        return {"last_fan_speed": self.last_fan_speed.name}

    @classmethod
    def from_dict(cls, restored: Mapping[str, Any]) -> _IkaroExtraStoredData | None:
        """Initialize stored data from a restored dictionary."""
        raw = restored.get("last_fan_speed")
        if not isinstance(raw, str):
            return None
        speed = FanSpeed.__members__.get(raw)
        if speed is None or speed is FanSpeed.OFF:
            return None
        return cls(last_fan_speed=speed)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IdealclimaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Ideal Clima climate entity from a config entry."""
    async_add_entities([IdealclimaClimateEntity(entry.runtime_data)])


class IdealclimaClimateEntity(IdealclimaEntity, ClimateEntity, RestoreEntity):
    """Representation of an Ideal Clima fan coil unit."""

    _attr_name = None
    _attr_translation_key = "idealclima"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = PRECISION_HALVES
    _attr_target_temperature_step = PRECISION_HALVES
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: IdealclimaDataUpdateCoordinator) -> None:
        """Initialize the climate entity."""
        super().__init__(coordinator)
        self._optimistic: _OptimisticClimateState | None = None
        self._optimistic_poll_count = coordinator.poll_count
        self._ikaro_last_fan_speed: FanSpeed | None = (
            speed
            if isinstance(self.device, IkaroHW)
            and (speed := self.device.settings.fan_speed) is not None
            and speed is not FanSpeed.OFF
            else None
        )
        self._attr_fan_modes = list(HA_TO_FAN_SPEED)
        if isinstance(self.device, IkaroHW):
            self._attr_hvac_modes = [
                HVACMode.OFF,
                HVACMode.COOL,
                HVACMode.DRY,
                HVACMode.FAN_ONLY,
                HVACMode.HEAT,
            ]
        else:
            self._attr_hvac_modes = [
                HVACMode.OFF,
                HVACMode.AUTO,
                HVACMode.COOL,
                HVACMode.DRY,
                HVACMode.FAN_ONLY,
                HVACMode.HEAT,
            ]

    @property
    @override
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """Return IKARO last active fan speed for state restoration."""
        if not isinstance(self.device, IkaroHW) or self._ikaro_last_fan_speed is None:
            return None
        return _IkaroExtraStoredData(last_fan_speed=self._ikaro_last_fan_speed)

    @override
    async def async_added_to_hass(self) -> None:
        """Restore IKARO's last active fan speed when added to Home Assistant."""
        await super().async_added_to_hass()
        if (
            isinstance(self.device, IkaroHW)
            and self._ikaro_last_fan_speed is None
            and (last_extra := await self.async_get_last_extra_data()) is not None
            and (restored := _IkaroExtraStoredData.from_dict(last_extra.as_dict()))
            is not None
        ):
            self._ikaro_last_fan_speed = restored.last_fan_speed

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Clear optimistic overrides on fresh polls and track active IKARO fan."""
        if (
            not self.coordinator.last_update_success
            or self.coordinator.poll_count != self._optimistic_poll_count
        ):
            self._optimistic = None
        if (
            isinstance(self.device, IkaroHW)
            and (speed := self._effective_fan_speed()) is not None
            and speed is not FanSpeed.OFF
        ):
            self._ikaro_last_fan_speed = speed
        super()._handle_coordinator_update()

    def _effective_power(self) -> bool | None:
        """Return the optimistic or polled power state."""
        if self._optimistic is not None and self._optimistic.power is not None:
            return self._optimistic.power
        return self.device.settings.power

    def _effective_mode(self) -> IkaroMode | SkudoMode | None:
        """Return the optimistic or polled device operating mode."""
        if self._optimistic is not None and self._optimistic.mode is not None:
            return self._optimistic.mode
        return self.device.settings.mode

    def _effective_fan_speed(self) -> FanSpeed | None:
        """Return the optimistic or polled fan speed."""
        if self._optimistic is not None and self._optimistic.fan_speed is not None:
            return self._optimistic.fan_speed
        return self.device.settings.fan_speed

    def _effective_target_temp_cool(self) -> float | None:
        """Return the optimistic or polled cooling target temperature."""
        if (
            self._optimistic is not None
            and self._optimistic.target_temp_cool is not None
        ):
            return self._optimistic.target_temp_cool
        return self.device.settings.target_temp_cool

    def _effective_target_temp_heat(self) -> float | None:
        """Return the optimistic or polled heating target temperature."""
        if (
            self._optimistic is not None
            and self._optimistic.target_temp_heat is not None
        ):
            return self._optimistic.target_temp_heat
        return self.device.settings.target_temp_heat

    def _apply_optimistic(self, update: _OptimisticClimateState) -> None:
        """Merge acknowledged writes into optimistic state and reset poll timer."""
        state = self._optimistic or _OptimisticClimateState()
        if update.power is not None:
            state.power = update.power
        if update.mode is not None:
            state.mode = update.mode
        if update.fan_speed is not None:
            state.fan_speed = update.fan_speed
            if (
                isinstance(self.device, IkaroHW)
                and update.fan_speed is not FanSpeed.OFF
            ):
                self._ikaro_last_fan_speed = update.fan_speed
        if update.target_temp_cool is not None:
            state.target_temp_cool = update.target_temp_cool
        if update.target_temp_heat is not None:
            state.target_temp_heat = update.target_temp_heat
        if update.target_temp_auto_cool is not None:
            state.target_temp_auto_cool = update.target_temp_auto_cool
        if update.target_temp_auto_heat is not None:
            state.target_temp_auto_heat = update.target_temp_auto_heat
        self._optimistic = state
        self._optimistic_poll_count = self.coordinator.poll_count
        self.coordinator.async_commit_optimistic()

    async def _async_execute_optimistic_locked(
        self,
        *calls: Callable[[], Awaitable[None]],
        optimistic: _OptimisticClimateState,
    ) -> None:
        """Execute writes under command_lock and commit optimistic state on ACK."""
        await self._async_execute_locked(*calls, refresh=False)
        self._apply_optimistic(optimistic)

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current ambient temperature."""
        return self.device.readings.ambient_temperature

    def _skudo_temp_bounds(self) -> tuple[float, float]:
        """Return validated (min, max) target temperature bounds for SKUDO."""
        if not isinstance(self.device, SkudoDCInverter):
            return (DEFAULT_MIN_TEMP, DEFAULT_MAX_TEMP)
        low = self.device.settings.min_target_temp
        high = self.device.settings.max_target_temp
        min_temp = (
            low
            if low is not None and MIN_LIMIT_TEMP <= low <= MAX_LIMIT_TEMP
            else DEFAULT_MIN_TEMP
        )
        max_temp = (
            high
            if high is not None and MIN_LIMIT_TEMP <= high <= MAX_LIMIT_TEMP
            else DEFAULT_MAX_TEMP
        )
        if min_temp >= max_temp:
            return (DEFAULT_MIN_TEMP, DEFAULT_MAX_TEMP)
        return (min_temp, max_temp)

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum target temperature."""
        return self._skudo_temp_bounds()[0]

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum target temperature."""
        return self._skudo_temp_bounds()[1]

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return the current HVAC operation mode."""
        power = self._effective_power()
        if power is None:
            return None
        if not power:
            return HVACMode.OFF
        mode = self._effective_mode()
        if isinstance(self.device, IkaroHW):
            if not isinstance(mode, IkaroMode):
                return None
            return IKARO_MODE_TO_HA[mode]
        if not isinstance(mode, SkudoMode):
            return None
        return SKUDO_MODE_TO_HA[mode]

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the current fan mode."""
        speed = self._effective_fan_speed()
        if speed is None:
            return None
        if speed is FanSpeed.OFF:
            return FAN_OFF
        return FAN_SPEED_TO_HA[speed]

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the active target temperature for the current HVAC mode."""
        mode = self.hvac_mode
        if mode is HVACMode.COOL:
            return self._effective_target_temp_cool()
        if mode is HVACMode.HEAT:
            return self._effective_target_temp_heat()
        if mode is HVACMode.AUTO and isinstance(self.device, SkudoDCInverter):
            if self.device.readings.running_mode is SkudoRunningMode.HEAT:
                if (
                    self._optimistic is not None
                    and self._optimistic.target_temp_auto_heat is not None
                ):
                    return self._optimistic.target_temp_auto_heat
                return self.device.settings.target_temp_auto_heat
            if self.device.readings.running_mode is SkudoRunningMode.COOL:
                if (
                    self._optimistic is not None
                    and self._optimistic.target_temp_auto_cool is not None
                ):
                    return self._optimistic.target_temp_auto_cool
                return self.device.settings.target_temp_auto_cool
            return None
        return None

    def _validate_ikaro_target_temp(self, mode: HVACMode | None) -> None:
        """Ensure IKARO has a valid target temperature before powering on."""
        if not isinstance(self.device, IkaroHW):
            return
        if mode is HVACMode.HEAT:
            current = self._effective_target_temp_heat()
        elif mode is HVACMode.COOL:
            current = self._effective_target_temp_cool()
        else:
            return
        if current is None or not (DEFAULT_MIN_TEMP <= current <= DEFAULT_MAX_TEMP):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="missing_target_temperature",
                translation_placeholders={
                    "hvac_mode": mode.value,
                    "min_temp": str(DEFAULT_MIN_TEMP),
                    "max_temp": str(DEFAULT_MAX_TEMP),
                },
            )

    def _power_off_optimistic(self) -> _OptimisticClimateState:
        """Return optimistic state after turning the unit off."""
        return _OptimisticClimateState(
            power=False,
            fan_speed=FanSpeed.OFF if isinstance(self.device, IkaroHW) else None,
        )

    def _append_power_on_calls(
        self,
        calls: list[Callable[[], Awaitable[None]]],
        optimistic: _OptimisticClimateState,
    ) -> None:
        """Append power-on write calls, restoring IKARO's saved fan speed."""
        if not isinstance(self.device, IkaroHW):
            calls.append(partial(self.device.async_set_power, True))
            optimistic.power = True
            return
        current_speed = self._effective_fan_speed()
        if current_speed not in (None, FanSpeed.OFF):
            calls.append(partial(self.device.async_set_power, True, restore_fan=False))
            optimistic.power = True
            return
        if self._ikaro_last_fan_speed is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="missing_fan_mode",
            )
        calls.append(partial(self.device.async_set_power, True, restore_fan=False))
        calls.append(
            partial(self.device.async_set_fan_speed, self._ikaro_last_fan_speed)
        )
        optimistic.power = True
        optimistic.fan_speed = self._ikaro_last_fan_speed

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set a new target HVAC mode."""
        async with self.coordinator.command_lock:
            if hvac_mode is HVACMode.OFF:
                await self._async_execute_optimistic_locked(
                    partial(self.device.async_set_power, False),
                    optimistic=self._power_off_optimistic(),
                )
                return

            calls: list[Callable[[], Awaitable[None]]] = []
            device_mode: IkaroMode | SkudoMode
            if isinstance(self.device, IkaroHW):
                ikaro_mode = HA_TO_IKARO_MODE[hvac_mode]
                calls.append(partial(self.device.async_set_mode, ikaro_mode))
                device_mode = ikaro_mode
            else:
                skudo_mode = HA_TO_SKUDO_MODE[hvac_mode]
                calls.append(partial(self.device.async_set_mode, skudo_mode))
                device_mode = skudo_mode

            optimistic = _OptimisticClimateState(mode=device_mode)
            if not self._effective_power():
                self._validate_ikaro_target_temp(hvac_mode)
                self._append_power_on_calls(calls, optimistic)

            await self._async_execute_optimistic_locked(*calls, optimistic=optimistic)

    @override
    async def async_turn_on(self) -> None:
        """Turn the fan coil unit on."""
        async with self.coordinator.command_lock:
            calls: list[Callable[[], Awaitable[None]]] = []
            optimistic = _OptimisticClimateState()
            mode = self._effective_mode()
            if isinstance(self.device, IkaroHW) and isinstance(mode, IkaroMode):
                self._validate_ikaro_target_temp(IKARO_MODE_TO_HA[mode])
            self._append_power_on_calls(calls, optimistic)
            await self._async_execute_optimistic_locked(*calls, optimistic=optimistic)

    @override
    async def async_turn_off(self) -> None:
        """Turn the fan coil unit off."""
        async with self.coordinator.command_lock:
            await self._async_execute_optimistic_locked(
                partial(self.device.async_set_power, False),
                optimistic=self._power_off_optimistic(),
            )

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set a new target fan mode."""
        speed = HA_TO_FAN_SPEED[fan_mode]
        async with self.coordinator.command_lock:
            await self._async_execute_optimistic_locked(
                partial(self.device.async_set_fan_speed, speed),
                optimistic=_OptimisticClimateState(fan_speed=speed),
            )

    async def _async_read_skudo_readings(self, device: SkudoDCInverter) -> None:
        """Read fresh input registers before selecting the AUTO setpoint register."""
        try:
            report = await async_poll_with_retries(device.async_update_readings)
        except ModbusError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": format_modbus_error(err)},
            ) from err
        if not report.complete:
            first_error = next(iter(report.failed.values()))
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": format_failed_report(report)},
            ) from first_error
        self.coordinator.async_update_listeners()

    @staticmethod
    def _skudo_auto_temp_call(
        device: SkudoDCInverter,
        temperature: float,
        optimistic: _OptimisticClimateState,
    ) -> Callable[[], Awaitable[None]]:
        """Return the AUTO setpoint write callable matching SKUDO's running mode."""
        running_mode = device.readings.running_mode
        if running_mode is SkudoRunningMode.HEAT:
            optimistic.target_temp_auto_heat = temperature
            return partial(device.async_set_target_temp_auto_heat, temperature)
        if running_mode is SkudoRunningMode.COOL:
            optimistic.target_temp_auto_cool = temperature
            return partial(device.async_set_target_temp_auto_cool, temperature)
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_running_mode",
        )

    def _validate_target_temperature(self, temperature: float) -> None:
        """Re-check target temperature against live device bounds under lock."""
        min_temp, max_temp = self._skudo_temp_bounds()
        if not (min_temp <= temperature <= max_temp):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="temperature_out_of_range",
                translation_placeholders={
                    "temperature": str(temperature),
                    "min_temp": str(min_temp),
                    "max_temp": str(max_temp),
                },
            )

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set a new target temperature for the active mode."""
        new_mode = kwargs.get(ATTR_HVAC_MODE)
        if new_mode is not None:
            requested_mode = HVACMode(new_mode)
            if requested_mode not in self.hvac_modes:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unsupported_hvac_mode",
                    translation_placeholders={"hvac_mode": requested_mode},
                )
        else:
            requested_mode = None

        temperature = kwargs.get(ATTR_TEMPERATURE)
        async with self.coordinator.command_lock:
            calls: list[Callable[[], Awaitable[None]]] = []
            optimistic = _OptimisticClimateState()
            mode = requested_mode if requested_mode is not None else self.hvac_mode
            turn_on = False
            if requested_mode is not None:
                if requested_mode is HVACMode.OFF:
                    calls.append(partial(self.device.async_set_power, False))
                    optimistic = self._power_off_optimistic()
                else:
                    device_mode: IkaroMode | SkudoMode
                    if isinstance(self.device, IkaroHW):
                        ikaro_mode = HA_TO_IKARO_MODE[requested_mode]
                        calls.append(partial(self.device.async_set_mode, ikaro_mode))
                        device_mode = ikaro_mode
                    else:
                        skudo_mode = HA_TO_SKUDO_MODE[requested_mode]
                        calls.append(partial(self.device.async_set_mode, skudo_mode))
                        device_mode = skudo_mode
                    optimistic.mode = device_mode
                    turn_on = not self._effective_power()

            if (
                mode is HVACMode.AUTO
                and isinstance(self.device, SkudoDCInverter)
                and temperature is not None
            ):
                self._validate_target_temperature(temperature)
                await self._async_read_skudo_readings(self.device)
                calls.append(
                    self._skudo_auto_temp_call(self.device, temperature, optimistic)
                )
            elif temperature is not None:
                if mode is HVACMode.COOL:
                    self._validate_target_temperature(temperature)
                    calls.append(
                        partial(self.device.async_set_target_temp_cool, temperature)
                    )
                    optimistic.target_temp_cool = temperature
                elif mode is HVACMode.HEAT:
                    self._validate_target_temperature(temperature)
                    calls.append(
                        partial(self.device.async_set_target_temp_heat, temperature)
                    )
                    optimistic.target_temp_heat = temperature
                elif requested_mode is None:
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key="cannot_set_temperature_in_mode",
                        translation_placeholders={
                            "hvac_mode": mode.value if mode is not None else "unknown"
                        },
                    )

            if turn_on:
                if temperature is None:
                    self._validate_ikaro_target_temp(mode)
                self._append_power_on_calls(calls, optimistic)

            if calls:
                await self._async_execute_optimistic_locked(
                    *calls, optimistic=optimistic
                )
