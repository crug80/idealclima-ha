"""Data update coordinator for the Ideal Clima integration."""

import asyncio
from datetime import timedelta
import logging
from typing import override

from modbus_connection import ModbusConnectionError, ModbusError, ModbusTimeoutError
from modbus_connection.model import UpdateReport

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_MODEL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    ATTR_MANUFACTURER,
    DOMAIN,
    MODBUS_RETRIES,
    MODEL_NAMES,
    SCAN_INTERVAL,
    IdealclimaModel,
)
from .helpers import (
    IdealclimaDevice,
    async_update_device_with_retries,
    format_failed_report,
    format_modbus_error,
)

_LOGGER = logging.getLogger(__name__)

type IdealclimaConfigEntry = ConfigEntry[IdealclimaDataUpdateCoordinator]


class IdealclimaDataUpdateCoordinator(DataUpdateCoordinator[UpdateReport]):
    """Class to manage fetching Ideal Clima device data."""

    config_entry: IdealclimaConfigEntry
    device: IdealclimaDevice

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IdealclimaConfigEntry,
        device: IdealclimaDevice,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=timedelta(seconds=SCAN_INTERVAL),
        )
        self.device = device
        self.command_lock = asyncio.Lock()
        self.last_update_report: UpdateReport | None = None
        self.poll_count = 0
        self._write_count = 0
        model = IdealclimaModel(entry.data[CONF_MODEL])
        self.device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            manufacturer=ATTR_MANUFACTURER,
            model=MODEL_NAMES[model],
        )

    @callback
    def async_commit_optimistic(self) -> None:
        """Record an acknowledged optimistic write and reset the poll timer."""
        self._write_count += 1
        self.async_set_updated_data(self.data)

    @override
    async def _async_update_data(self) -> UpdateReport:
        """Poll both input readings and holding settings from the unit."""
        write_count_at_start = self._write_count
        retries = MODBUS_RETRIES if self.last_update_success else 0
        try:
            report = await async_update_device_with_retries(
                self.device, retries=retries
            )
        except (ModbusConnectionError, ModbusTimeoutError) as err:
            self.last_update_report = None
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="device_unreachable",
                translation_placeholders={"error": format_modbus_error(err)},
            ) from err
        except ModbusError as err:
            self.last_update_report = None
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="modbus_error",
                translation_placeholders={"error": format_modbus_error(err)},
            ) from err

        self.last_update_report = report
        if not report.complete:
            first_error = next(iter(report.failed.values()))
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="modbus_error",
                translation_placeholders={"error": format_failed_report(report)},
            ) from first_error

        if self._write_count == write_count_at_start:
            self.poll_count += 1
        return report
