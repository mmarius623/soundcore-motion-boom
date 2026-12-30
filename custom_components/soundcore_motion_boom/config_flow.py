"""Einrichtung über die Oberfläche: suchen, auswählen, koppeln."""

import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers import selector

from .bluez import BluezDevice, BluezError, DeviceNotFound
from .client import SoundcoreClient, SoundcoreError
from .const import (
    CONF_MAX_VOLUME,
    CONF_TRANSPORT,
    DEFAULT_MAX_VOLUME,
    DOMAIN,
    TRANSPORT_BLE,
    TRANSPORT_CLASSIC,
)
from .coordinator import SoundcoreConfigEntry, get_bluez
from .transport import BleTransport

_LOGGER = logging.getLogger(__name__)

SCAN_SECONDS = 25
DEFAULT_NAME = "Soundcore Motion Boom"
# Die Motion Boom meldet 0122f5da-..., andere Soundcore-Geräte z. B. 011cf5da-...
SERVICE_SUFFIX = "f5da-0000-1000-8000-00805f9b34fb"
MANUFACTURER_ID = 4102
MAC = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")


def _is_soundcore(info: BluetoothServiceInfoBleak) -> bool:
    """Am Dienst erkennen; die Motion Boom sendet per LE keinen Namen."""
    return "soundcore" in info.name.lower() or any(
        uuid[4:] == SERVICE_SUFFIX for uuid in info.service_uuids
    )


def _classic_address(info: BluetoothServiceInfoBleak) -> str | None:
    """Die klassische Adresse steht in den Herstellerdaten."""
    data = info.manufacturer_data.get(MANUFACTURER_ID, b"")
    return data[2:8].hex(":").upper() if len(data) == 8 else None


def _name(info: BluetoothServiceInfoBleak | None) -> str:
    """Name des Geräts oder der Modellname, wenn es keinen sendet."""
    if info is None or info.name.upper().replace("-", ":") == info.address:
        return DEFAULT_NAME
    return info.name


def _address_schema(
    options: list[selector.SelectOptionDict], default: Any
) -> vol.Schema:
    """Auswahl mit freier Eingabe einer Adresse."""
    return vol.Schema(
        {
            vol.Required(CONF_ADDRESS, default=default): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        }
    )


class SoundcoreConfigFlow(ConfigFlow, domain=DOMAIN):
    """Einrichtungsdialog."""

    VERSION = 1

    def __init__(self) -> None:
        self._devices: dict[str, BluezDevice] = {}
        self._discovered: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: SoundcoreConfigEntry) -> "SoundcoreOptions":
        """Optionen anbieten."""
        return SoundcoreOptions()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Verbindungsweg wählen."""
        return self.async_show_menu(step_id="user", menu_options=["ble", "classic"])

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Home Assistant hat den Lautsprecher selbst entdeckt."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._discovered = discovery_info.address
        self.context["title_placeholders"] = {"name": _name(discovery_info)}
        return await self.async_step_ble()

    async def async_step_ble(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Gerät aus den Empfangsdaten der Gateways wählen."""
        errors: dict[str, str] = {}
        error = ""
        infos = {
            info.address: info
            for info in bluetooth.async_discovered_service_info(
                self.hass, connectable=False
            )
        }
        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip().upper().replace("-", ":")
            if not MAC.fullmatch(address):
                errors[CONF_ADDRESS] = "invalid_address"
            else:
                # Wer die Adresse vom Handy oder Computer abliest, hat die klassische.
                address = next(
                    (i.address for i in infos.values() if _classic_address(i) == address),
                    address,
                )
                await self.async_set_unique_id(address, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                name = _name(infos.get(address))
                transport = BleTransport(self.hass, address, name)
                client = SoundcoreClient(transport, lambda: None)
                try:
                    await client.connect()
                except SoundcoreError as err:
                    error = str(err)
                    errors["base"] = "ble_failed"
                    _LOGGER.warning(
                        "Verbindung zu %s fehlgeschlagen: %s; Versuche: %s;"
                        " Empfangen: %s; Dienste: %s",
                        address,
                        err,
                        client.probe_log,
                        list(client.recent_raw),
                        transport.details,
                    )
                else:
                    client.close()
                    return self.async_create_entry(
                        title=name,
                        data={CONF_ADDRESS: address, CONF_TRANSPORT: TRANSPORT_BLE},
                    )

        options = [
            selector.SelectOptionDict(
                value=info.address, label=f"{_name(info)} ({info.address})"
            )
            for info in sorted(infos.values(), key=lambda info: -info.rssi)
            if _is_soundcore(info)
        ]
        default = (
            user_input[CONF_ADDRESS]
            if user_input
            else self._discovered or (options[0]["value"] if options else vol.UNDEFINED)
        )
        return self.async_show_form(
            step_id="ble",
            data_schema=_address_schema(options, default),
            errors=errors,
            description_placeholders={"error": error},
        )

    async def async_step_classic(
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
        return self.async_show_form(step_id="classic", errors=errors)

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
                        title=device.name,
                        data={
                            CONF_ADDRESS: address,
                            CONF_TRANSPORT: TRANSPORT_CLASSIC,
                        },
                    )

        options = [
            selector.SelectOptionDict(value=dev.address, label=f"{dev.name} ({dev.address})")
            for dev in self._devices.values()
        ]
        default = options[0]["value"] if options else vol.UNDEFINED
        return self.async_show_form(
            step_id="select",
            data_schema=_address_schema(options, default),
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
        coordinator = getattr(self.config_entry, "runtime_data", None)
        current = coordinator.max_volume if coordinator else DEFAULT_MAX_VOLUME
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
