"""Helpers for the Ideal Clima integration."""

from collections.abc import Awaitable, Callable, Mapping
import logging
from typing import Any

from idealclima_modbus import IkaroHW, SkudoDCInverter
from modbus_connection import (
    GatewayPathUnavailableError,
    GatewayTargetError,
    ModbusConnectionError,
    ModbusError,
    ModbusProtocolError,
    ModbusSerialParams,
    ModbusTcpParams,
    ModbusTimeoutError,
    ModbusUnit,
    ServerDeviceBusyError,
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

RETRYABLE_WRITE_ERRORS: tuple[type[ModbusError], ...] = (
    ModbusTimeoutError,
    ModbusProtocolError,
    ServerDeviceBusyError,
    GatewayPathUnavailableError,
    GatewayTargetError,
)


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
    component_polls: Mapping[str, Callable[[], Awaitable[UpdateReport]]] | None = None,
    retries: int = MODBUS_RETRIES,
) -> UpdateReport:
    """Poll a device, retrying transient errors and only failed components."""
    updated: set[str] = set()
    target_component: str | None = None
    current_poll = poll
    attempt = 0

    while True:
        try:
            report = await current_poll()
        except ModbusConnectionError:
            raise
        except ModbusError as err:
            if attempt >= retries:
                if target_component is not None:
                    return UpdateReport(updated=updated, failed={target_component: err})
                raise
            _LOGGER.debug(
                "Modbus poll attempt %d/%d failed (%s), retrying",
                attempt + 1,
                retries + 1,
                format_modbus_error(err),
            )
        else:
            updated |= report.updated
            if report.complete or attempt >= retries:
                return UpdateReport(updated=updated, failed=dict(report.failed))
            _LOGGER.debug(
                "Modbus poll attempt %d/%d incomplete (%s), retrying",
                attempt + 1,
                retries + 1,
                format_failed_report(report),
            )
            if component_polls is not None and len(report.failed) == 1:
                failed_name = next(iter(report.failed))
                if (targeted := component_polls.get(failed_name)) is not None:
                    target_component = failed_name
                    current_poll = targeted
        attempt += 1


async def async_update_device_with_retries(
    device: IdealclimaDevice,
    *,
    retries: int = MODBUS_RETRIES,
) -> UpdateReport:
    """Poll readings and settings, retrying only failed components."""
    return await async_poll_with_retries(
        device.async_update,
        component_polls={
            "readings": device.async_update_readings,
            "settings": device.async_update_settings,
        },
        retries=retries,
    )


async def async_write_with_retries(
    call: Callable[[], Awaitable[None]],
    *,
    retries: int = MODBUS_RETRIES,
) -> None:
    """Run a Modbus write callable, retrying only transient Modbus errors."""
    attempt = 0
    while True:
        try:
            await call()
        except RETRYABLE_WRITE_ERRORS as err:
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
