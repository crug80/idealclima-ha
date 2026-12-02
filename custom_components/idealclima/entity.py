"""Base entity for the Ideal Clima integration."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from modbus_connection import ModbusError

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MODBUS_RETRIES
from .coordinator import IdealclimaDataUpdateCoordinator
from .helpers import IdealclimaDevice, async_write_with_retries, format_modbus_error


@dataclass(frozen=True, slots=True)
class WriteStep:
    """Describe a single Modbus write operation and whether retries are allowed."""

    call: Callable[[], Awaitable[None]]
    retryable: bool = True


type WriteOperation = Callable[[], Awaitable[None]] | WriteStep


class IdealclimaEntity(CoordinatorEntity[IdealclimaDataUpdateCoordinator]):
    """Defines a base Ideal Clima entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: IdealclimaDataUpdateCoordinator,
        description: EntityDescription | None = None,
    ) -> None:
        """Initialize the base entity."""
        super().__init__(coordinator)
        self.device: IdealclimaDevice = coordinator.device
        self._attr_device_info = coordinator.device_info
        entry_id = coordinator.config_entry.entry_id
        if description is not None:
            self.entity_description = description
            self._attr_unique_id = f"{entry_id}_{description.key}"
        else:
            self._attr_unique_id = entry_id

    async def _async_execute_locked(
        self,
        *calls: WriteOperation,
        expected_power: bool | None = None,
    ) -> None:
        """Run Modbus write callables sequentially while holding command_lock."""
        self.coordinator.cancel_followup_refresh()
        try:
            for step in calls:
                if isinstance(step, WriteStep):
                    await async_write_with_retries(
                        step.call,
                        retries=MODBUS_RETRIES if step.retryable else 0,
                    )
                else:
                    await async_write_with_retries(step)
        except ModbusError as err:
            await self.coordinator.async_refresh()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": format_modbus_error(err)},
            ) from err
        await self.coordinator.async_refresh()
        if (
            expected_power is not None
            and self.coordinator.last_update_success
            and self.device.settings.power is not expected_power
        ):
            self.coordinator.schedule_followup_refresh()

    async def _async_execute(
        self,
        *calls: WriteOperation,
        expected_power: bool | None = None,
    ) -> None:
        """Acquire the device command lock, run writes, and refresh coordinator."""
        async with self.coordinator.command_lock:
            await self._async_execute_locked(*calls, expected_power=expected_power)
