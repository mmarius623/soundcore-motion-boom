"""Einrichtung über die Oberfläche: suchen, auswählen, koppeln."""

import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers import selector

from .bluez import BluezDevice, BluezError, DeviceNotFound
from .const import CONF_MAX_VOLUME, DEFAULT_MAX_VOLUME, DOMAIN
from .coordinator import SoundcoreConfigEntry, get_bluez

_LOGGER = logging.getLogger(__name__)

SCAN_SECONDS = 25
MAC = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")


class SoundcoreConfigFlow(ConfigFlow, domain=DOMAIN):
    """Einrichtungsdialog."""

    VERSION = 1

    def __init__(self) -> None:
        self._devices: dict[str, BluezDevice] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: SoundcoreConfigEntry) -> "SoundcoreOptions":
        """Optionen anbieten."""
        return SoundcoreOptions()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Hinweis zum Kopplungsmodus zeigen, dann suchen."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                found = await get_bluez(self.hass).scan(SCAN_SECONDS)
            except BluezError as err:
                _LOGGER.warning("Bluetooth-Suche fehlgeschlagen: %s", err)
                errors["base"] = "bluetooth_unavailable"
            else:
                configured = self._async_current_ids()
                self._devices = {
                    dev.address: dev
                    for dev in sorted(
                        found,
                        key=lambda dev: (
                            not dev.is_soundcore,
                            not dev.is_audio,
                            dev.name,
                        ),
                    )
                    # Eine Geräteklasse haben nur Geräte mit klassischem Bluetooth.
                    if (dev.device_class or dev.is_soundcore)
                    and dev.address not in configured
                }
                if self._devices:
                    return await self.async_step_select()
                errors["base"] = "no_devices"
        return self.async_show_form(step_id="user", errors=errors)

    async def async_step_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Gerät auswählen oder Adresse eintippen, dann koppeln."""
        errors: dict[str, str] = {}
        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip().upper().replace("-", ":")
            if not MAC.fullmatch(address):
                errors[CONF_ADDRESS] = "invalid_address"
            else:
                await self.async_set_unique_id(address)
                self._abort_if_unique_id_configured()
                bluez = get_bluez(self.hass)
                try:
                    await bluez.pair(address)
                    device = await bluez.find(address)
                except DeviceNotFound:
                    errors["base"] = "not_found"
                except BluezError as err:
                    _LOGGER.warning("Kopplung fehlgeschlagen: %s", err)
                    errors["base"] = "pairing_failed"
                else:
                    return self.async_create_entry(
                        title=device.name, data={CONF_ADDRESS: address}
                    )

        options = [
            selector.SelectOptionDict(value=dev.address, label=f"{dev.name} ({dev.address})")
            for dev in self._devices.values()
        ]
        default = options[0]["value"] if options else vol.UNDEFINED
        return self.async_show_form(
            step_id="select",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS, default=default): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            custom_value=True,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
        )


class SoundcoreOptions(OptionsFlowWithReload):
    """Optionen."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Zahl der Lautstärkestufen."""
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_MAX_VOLUME: int(user_input[CONF_MAX_VOLUME])}
            )
        current = self.config_entry.options.get(CONF_MAX_VOLUME, DEFAULT_MAX_VOLUME)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_MAX_VOLUME, default=current): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=5, max=127, step=1, mode=selector.NumberSelectorMode.BOX
                        )
                    )
                }
            ),
        )
