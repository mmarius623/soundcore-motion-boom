"""Zwei Wege zum Lautsprecher: Bluetooth LE (auch über Proxys) und klassisch."""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Callable
import logging
import os
from typing import Any

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback

from .bluez import BluezError, BluezManager

_LOGGER = logging.getLogger(__name__)

# Von anderen Soundcore-Geräten bekannt (Dienst 011cf5da-...)
WRITE_UUID = "00007777-0000-1000-8000-00805f9b34fb"
# Dienst der Motion Boom (A3118)
MOTION_BOOM_SERVICE = "0122f5da-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "00008888-0000-1000-8000-00805f9b34fb"

type DataCallback = Callable[[bytes], None]
type CloseCallback = Callable[[], None]


class TransportError(Exception):
    """Verbindung nicht möglich oder abgebrochen."""


class Transport(ABC):
    """Ein Kanal, der Bytes in beide Richtungen überträgt."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.details: dict[str, Any] = {}
        # BLE kennt Schreiben mit und ohne Bestätigung; der Client probiert beides.
        self.write_modes: tuple[bool, ...] = (True,)
        self.confirm_writes = True
        # Das Gerät kennt sicher nur Einzelabfragen.
        self.single_queries = False

    async def read_reply(self) -> bytes | None:
        """Antwortkanal direkt auslesen, wo das möglich ist."""
        return None

    def unreachable_reason(self) -> str | None:
        """Grund, warum ein Versuch gerade zwecklos wäre."""
        return None

    @abstractmethod
    async def open(self, on_data: DataCallback, on_close: CloseCallback) -> None:
        """Kanal öffnen. on_close nur, wenn die Gegenseite trennt."""

    @abstractmethod
    async def write(self, data: bytes) -> None:
        """Daten senden."""

    @abstractmethod
    def close(self) -> None:
        """Kanal schließen."""

    async def release(self) -> None:  # noqa: B027
        """Lautsprecher auch für andere Geräte freigeben."""


class ClassicTransport(Transport):
    """Klassisches Bluetooth über den Adapter am Home-Assistant-Rechner."""

    def __init__(self, bluez: BluezManager, address: str) -> None:
        super().__init__(address)
        self._bluez = bluez
        self._fd: int | None = None
        self._uuid = ""

    async def open(self, on_data: DataCallback, on_close: CloseCallback) -> None:
        """RFCOMM-Kanal öffnen."""
        try:
            fd, self._uuid = await self._bluez.open_channel(self.address)
        except BluezError as err:
            raise TransportError(str(err)) from err
        os.set_blocking(fd, False)
        self._fd = fd
        self.details = {"service_uuid": self._uuid}
        asyncio.get_running_loop().add_reader(fd, self._readable, on_data, on_close)

    def _readable(self, on_data: DataCallback, on_close: CloseCallback) -> None:
        assert self._fd is not None
        try:
            data = os.read(self._fd, 4096)
        except BlockingIOError:
            return
        except OSError as err:
            _LOGGER.debug("Lesefehler: %s", err)
            data = b""
        if data:
            on_data(data)
        else:
            self.close()
            on_close()

    async def write(self, data: bytes) -> None:
        """Daten senden."""
        if self._fd is None:
            raise TransportError("Nicht verbunden")
        try:
            os.write(self._fd, data)
        except OSError as err:
            raise TransportError(f"Senden fehlgeschlagen: {err}") from err

    def close(self) -> None:
        """Kanal schließen."""
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        asyncio.get_running_loop().remove_reader(fd)
        os.close(fd)
        self._bluez.release_channel(self._uuid)

    async def release(self) -> None:
        """Bluetooth ganz trennen, auch den Ton."""
        try:
            await self._bluez.disconnect(self.address)
        except BluezError as err:
            raise TransportError(str(err)) from err


class BleTransport(Transport):
    """Bluetooth LE über Home Assistant, also auch über ESPHome-Proxys."""

    def __init__(self, hass: HomeAssistant, address: str, name: str) -> None:
        super().__init__(address)
        self._hass = hass
        self._name = name
        self._client: BleakClient | None = None
        self._write_char: BleakGATTCharacteristic | None = None
        self._notify_char: BleakGATTCharacteristic | None = None
        self._closing: asyncio.Task[None] | None = None

    def unreachable_reason(self) -> str | None:
        """Prüfen, ob ein Gateway den Lautsprecher sieht und verbinden kann."""
        if bluetooth.async_ble_device_from_address(
            self._hass, self.address, connectable=True
        ):
            return None
        if bluetooth.async_address_present(
            self._hass, self.address, connectable=False
        ):
            return "Kein Gateway in Reichweite kann Verbindungen aufbauen"
        return "Kein Gateway empfängt den Lautsprecher"

    async def open(self, on_data: DataCallback, on_close: CloseCallback) -> None:
        """Verbinden und Benachrichtigungen einschalten."""
        if self._closing is not None:
            await asyncio.wait([self._closing])
        if reason := self.unreachable_reason():
            raise TransportError(reason)

        @callback
        def disconnected(client: BleakClient) -> None:
            # Nur melden, wenn es die aktuelle, nicht selbst beendete Verbindung ist.
            if self._client is client:
                self._client = None
                on_close()

        client: BleakClient | None = None
        try:
            client = await establish_connection(
                BleakClientWithServiceCache,
                bluetooth.async_ble_device_from_address(
                    self._hass, self.address, connectable=True
                ),
                self._name,
                disconnected,
                max_attempts=3,
            )
            self.details = {
                "gatt": {
                    service.uuid: {
                        char.uuid: sorted(char.properties)
                        for char in service.characteristics
                    }
                    for service in client.services
                }
            }
            self._write_char = client.services.get_characteristic(WRITE_UUID)
            notify = client.services.get_characteristic(NOTIFY_UUID)
            if self._write_char is None or notify is None:
                raise TransportError(
                    "Kein Soundcore-Steuerdienst über Bluetooth LE gefunden"
                )
            properties = self._write_char.properties
            self.write_modes = tuple(
                confirm
                for confirm, name in (
                    (True, "write"),
                    (False, "write-without-response"),
                )
                if name in properties
            )
            self.single_queries = MOTION_BOOM_SERVICE in self.details["gatt"]
            self._notify_char = notify
            self._client = client
            await client.start_notify(notify, lambda _, data: on_data(bytes(data)))
        except BaseException as err:
            self._client = None
            if client is not None:
                self._disconnect(client)
            if isinstance(err, (BleakError, TimeoutError)):
                raise TransportError(f"Bluetooth LE: {err or 'Timeout'}") from err
            raise

    async def write(self, data: bytes) -> None:
        """Daten senden."""
        if self._client is None or self._write_char is None:
            raise TransportError("Nicht verbunden")
        try:
            await self._client.write_gatt_char(
                self._write_char,
                data,
                response=self.confirm_writes,
            )
        except (BleakError, TimeoutError) as err:
            raise TransportError(f"Senden fehlgeschlagen: {err}") from err

    async def read_reply(self) -> bytes | None:
        """Den Benachrichtigungskanal direkt auslesen."""
        if self._client is None or self._notify_char is None:
            return None
        if "read" not in self._notify_char.properties:
            return None
        try:
            return bytes(await self._client.read_gatt_char(self._notify_char))
        except (BleakError, TimeoutError) as err:
            _LOGGER.debug("Lesen: %s", err)
            return None

    def close(self) -> None:
        """Verbindung im Hintergrund trennen."""
        if self._client is not None:
            client, self._client = self._client, None
            self._disconnect(client)

    def _disconnect(self, client: BleakClient) -> None:
        async def disconnect() -> None:
            try:
                await client.disconnect()
            except (BleakError, TimeoutError) as err:
                _LOGGER.debug("Trennen: %s", err)

        # Kein Hintergrund-Task: Er soll beim Beenden noch fertig werden.
        self._closing = self._hass.async_create_task(disconnect())
