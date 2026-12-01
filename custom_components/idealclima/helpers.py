"""Helpers for the Ideal Clima integration."""

from collections.abc import Awaitable, Callable, Mapping
import logging
from typing import Any

from idealclima_modbus import IkaroHW, SkudoDCInverter
from modbus_connection import (
    ModbusConnectionError,
    ModbusError,
    ModbusSerialParams,
    ModbusTcpParams,
    ModbusUnit,
)
from modbus_connection.model import UpdateReport

from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_MODEL, CONF_PORT, CONF_TYPE

from .const import (
    CONF_BAUDRATE,
    MESSAGE_SPACING,
    MODBUS_RETRIES,
    TYPE_SERIAL,
    IdealclimaModel,
)

_LOGGER = logging.getLogger(__name__)

type IdealclimaDevice = IkaroHW | SkudoDCInverter


def create_modbus_params(
    data: Mapping[str, Any],
) -> ModbusSerialParams | ModbusTcpParams:
    """Build the Modbus link parameters from config entry data."""
    if data[CONF_TYPE] == TYPE_SERIAL:
        return ModbusSerialParams(
            device=data[CONF_DEVICE], baudrate=data[CONF_BAUDRATE]
        )
    return ModbusTcpParams(host=data[CONF_HOST].strip(), port=data[CONF_PORT])


def create_device(unit: ModbusUnit, data: Mapping[str, Any]) -> IdealclimaDevice:
    """Instantiate the appropriate Ideal Clima device model for a Modbus unit."""
    if data[CONF_MODEL] == IdealclimaModel.IKARO_HW:
        return IkaroHW(unit, message_spacing=MESSAGE_SPACING)
    return SkudoDCInverter(unit, message_spacing=MESSAGE_SPACING)


def format_modbus_error(err: ModbusError) -> str:
    """Format a Modbus error with its type name and message."""
    if message := str(err):
        return f"{type(err).__name__}: {message}"
    return type(err).__name__


def format_failed_report(report: UpdateReport) -> str:
    """Format failed components from an incomplete Modbus update report."""
    return ", ".join(
        f"{component} ({format_modbus_error(err)})"
        for component, err in report.failed.items()
    )


async def async_poll_with_retries(
    poll: Callable[[], Awaitable[UpdateReport]],
    *,
    retries: int = MODBUS_RETRIES,
) -> UpdateReport:
    """Poll a device, retrying transient Modbus errors and incomplete reports."""
    attempt = 0
    while True:
        try:
            report = await poll()
        except ModbusConnectionError:
            raise
        except ModbusError as err:
            if attempt >= retries:
                raise
            _LOGGER.debug(
                "Modbus poll attempt %d/%d failed (%s), retrying",
                attempt + 1,
                retries + 1,
                format_modbus_error(err),
            )
        else:
            if report.complete or attempt >= retries:
                return report
            _LOGGER.debug(
                "Modbus poll attempt %d/%d incomplete (%s), retrying",
                attempt + 1,
                retries + 1,
                format_failed_report(report),
            )
        attempt += 1


async def async_write_with_retries(
    call: Callable[[], Awaitable[None]],
    *,
    retries: int = MODBUS_RETRIES,
) -> None:
    """Run a Modbus write callable, retrying transient Modbus errors."""
    attempt = 0
    while True:
        try:
            await call()
        except ModbusConnectionError:
            raise
        except ModbusError as err:
            if attempt >= retries:
                raise
            _LOGGER.debug(
                "Modbus write attempt %d/%d failed (%s), retrying",
                attempt + 1,
                retries + 1,
                format_modbus_error(err),
            )
            attempt += 1
        else:
            return
