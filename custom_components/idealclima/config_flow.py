"""Config flow for the Ideal Clima integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

from modbus_connection import ModbusError, ModbusTcpParams
import probatio

from homeassistant.components.modbus import async_get_temporary_unit
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_MODEL, CONF_PORT, CONF_TYPE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    SerialPortSelector,
    TextSelector,
)

from .const import (
    CONF_BAUDRATE,
    CONF_UNIT_ID,
    DEFAULT_BAUDRATE,
    DEFAULT_PORT,
    DEFAULT_UNIT_ID,
    DOMAIN,
    FACTORY_DEFAULT_UNIT_ID,
    MAX_UNIT_ID,
    MIN_UNIT_ID,
    MODEL_NAMES,
    TYPE_SERIAL,
    TYPE_TCP,
    IdealclimaModel,
)
from .helpers import (
    async_update_device_with_retries,
    create_device,
    create_modbus_params,
)

_LOGGER = logging.getLogger(__name__)

MODEL_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=list(IdealclimaModel),
        translation_key=CONF_MODEL,
        mode=SelectSelectorMode.DROPDOWN,
    )
)


UNIT_ID_SELECTOR = probatio.All(
    NumberSelector(
        NumberSelectorConfig(
            mode=NumberSelectorMode.BOX, min=MIN_UNIT_ID, max=MAX_UNIT_ID
        )
    ),
    probatio.MultipleOf(1),
    probatio.Coerce(int),
)

STEP_TCP_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(
            CONF_MODEL, default=IdealclimaModel.SKUDO_DC_INVERTER
        ): MODEL_SELECTOR,
        probatio.Required(CONF_HOST): TextSelector(),
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.All(
            NumberSelector(
                NumberSelectorConfig(mode=NumberSelectorMode.BOX, min=1, max=65535)
            ),
            probatio.MultipleOf(1),
            probatio.Coerce(int),
        ),
        probatio.Required(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): UNIT_ID_SELECTOR,
    }
)

STEP_SERIAL_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(
            CONF_MODEL, default=IdealclimaModel.SKUDO_DC_INVERTER
        ): MODEL_SELECTOR,
        probatio.Required(CONF_DEVICE): SerialPortSelector(),
        probatio.Required(CONF_BAUDRATE, default=DEFAULT_BAUDRATE): probatio.All(
            NumberSelector(NumberSelectorConfig(mode=NumberSelectorMode.BOX, min=1)),
            probatio.MultipleOf(1),
            probatio.Coerce(int),
        ),
        probatio.Required(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): UNIT_ID_SELECTOR,
    }
)


async def _async_probe(hass: HomeAssistant, data: Mapping[str, Any]) -> None:
    """Connect to the unit and verify it answers a full update, or raise."""
    async with async_get_temporary_unit(
        hass, create_modbus_params(data), data[CONF_UNIT_ID]
    ) as unit:
        device = create_device(unit, data)
        report = await async_update_device_with_retries(device)
        if not report.complete:
            _LOGGER.debug(
                "Incomplete probe for unit %s (updated=%s, failed=%s)",
                data[CONF_UNIT_ID],
                sorted(report.updated),
                report.failed,
            )
            raise next(iter(report.failed.values()))


class IdealclimaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle an Ideal Clima config flow."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick how the fan coil is reached."""
        return self.async_show_menu(
            step_id="user", menu_options=[TYPE_TCP, TYPE_SERIAL]
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose how the fan coil is reached during reconfiguration."""
        return self.async_show_menu(
            step_id="reconfigure", menu_options=[TYPE_TCP, TYPE_SERIAL]
        )

    async def async_step_tcp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a fan coil reached over Modbus TCP."""
        return await self._async_step_link(TYPE_TCP, STEP_TCP_DATA_SCHEMA, user_input)

    async def async_step_serial(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a fan coil reached over a serial port."""
        return await self._async_step_link(
            TYPE_SERIAL, STEP_SERIAL_DATA_SCHEMA, user_input
        )

    def _has_matching_entry(
        self,
        endpoint: tuple[str, str, int] | tuple[str, str],
        unit_id: int,
        exclude_entry_id: str | None = None,
    ) -> bool:
        """Return whether another config entry targets the same Modbus unit."""
        return any(
            entry.entry_id != exclude_entry_id
            and entry.data[CONF_UNIT_ID] == unit_id
            and create_modbus_params(entry.data).endpoint == endpoint
            for entry in self._async_current_entries()
        )

    async def _async_step_link(
        self,
        connection_type: str,
        schema: probatio.Schema,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Validate the link settings and probe the fan coil."""
        reconfigure_entry = (
            self._get_reconfigure_entry() if self.source == SOURCE_RECONFIGURE else None
        )
        exclude_entry_id = (
            reconfigure_entry.entry_id if reconfigure_entry is not None else None
        )
        errors: dict[str, str] = {}
        if user_input is not None:
            unit_id = user_input[CONF_UNIT_ID]
            if unit_id == FACTORY_DEFAULT_UNIT_ID:
                errors[CONF_UNIT_ID] = "factory_default_unit_id"
            else:
                data = {CONF_TYPE: connection_type, **user_input}
                params = create_modbus_params(data)
                if isinstance(params, ModbusTcpParams):
                    data[CONF_HOST] = params.host

                if self._has_matching_entry(params.endpoint, unit_id, exclude_entry_id):
                    return self.async_abort(reason="already_configured")

                try:
                    await _async_probe(self.hass, data)
                except ModbusError as err:
                    _LOGGER.debug(
                        "Failed to probe %s unit %s (%s): %s",
                        params.endpoint,
                        unit_id,
                        type(err).__name__,
                        err,
                    )
                    errors["base"] = "cannot_connect"
                except HomeAssistantError as err:
                    _LOGGER.debug(
                        "Failed to acquire %s unit %s (%s): %s",
                        params.endpoint,
                        unit_id,
                        type(err).__name__,
                        err,
                    )
                    errors["base"] = (
                        "device_in_use"
                        if err.translation_key == "device_in_use"
                        else "cannot_connect"
                    )
                except Exception:
                    _LOGGER.exception("Unexpected exception")
                    errors["base"] = "unknown"
                else:
                    if self._has_matching_entry(
                        params.endpoint, unit_id, exclude_entry_id
                    ):
                        return self.async_abort(reason="already_configured")

                    model_name = MODEL_NAMES[IdealclimaModel(data[CONF_MODEL])]
                    title = f"{model_name} ({unit_id})"
                    if reconfigure_entry is not None:
                        return self.async_update_reload_and_abort(
                            reconfigure_entry,
                            title=title,
                            data=data,
                        )
                    return self.async_create_entry(
                        title=title,
                        data=data,
                    )

        suggested_values = (
            user_input
            if user_input is not None
            else (reconfigure_entry.data if reconfigure_entry is not None else None)
        )
        return self.async_show_form(
            step_id=connection_type,
            data_schema=self.add_suggested_values_to_schema(schema, suggested_values),
            errors=errors,
        )
