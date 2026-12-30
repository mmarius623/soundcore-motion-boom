"""Hält die Verbindung und verteilt den Status an die Entitäten."""

from collections.abc import Awaitable, Callable
import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .bluez import BluezManager
from .client import ConnectionLost, SoundcoreClient, SoundcoreError
from .const import (
    CONF_MAX_VOLUME,
    CONF_TRANSPORT,
    DEFAULT_MAX_VOLUME,
    DOMAIN,
    POLL_INTERVAL,
    POWER_OFF_PAUSE,
    RETRY_MAX,
    RETRY_MIN,
    TRANSPORT_BLE,
)
from .protocol import SINGLE_MAX_VOLUME, SpeakerState
from .transport import BleTransport, ClassicTransport, Transport, TransportError

_LOGGER = logging.getLogger(__name__)

# So oft wird ohne Wartezeit neu verbunden, bis eine Verbindung einmal hält.
QUICK_RECONNECTS = 3

type SoundcoreConfigEntry = ConfigEntry[SoundcoreCoordinator]


@callback
def get_bluez(hass: HomeAssistant) -> BluezManager:
    """Die gemeinsame Bluetooth-Verbindung holen."""
    if DOMAIN not in hass.data:
        hass.data[DOMAIN] = BluezManager()
    return hass.data[DOMAIN]


class SoundcoreCoordinator(DataUpdateCoordinator[SpeakerState | None]):
    """Status ist None, solange der Lautsprecher aus oder getrennt ist."""

    config_entry: SoundcoreConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SoundcoreConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=POLL_INTERVAL,
        )
        self.address: str = entry.data[CONF_ADDRESS]
        transport: Transport
        if entry.data.get(CONF_TRANSPORT) == TRANSPORT_BLE:
            transport = BleTransport(hass, self.address, entry.title)
        else:
            transport = ClassicTransport(get_bluez(hass), self.address)
        self.client = SoundcoreClient(transport, self._pushed)
        self.enabled = True
        self.firmware: str | None = None
        self.last_error: str | None = None
        self._retry_delay = RETRY_MIN
        self._next_retry = 0.0
        self._quick_reconnects = 0
        self._warned_format = False

    @property
    def max_volume(self) -> int:
        """Stufe bei voller Lautstärke."""
        default = SINGLE_MAX_VOLUME if self.client.simple else DEFAULT_MAX_VOLUME
        return self.config_entry.options.get(CONF_MAX_VOLUME, default)

    @callback
    def _pushed(self) -> None:
        if (
            not self.client.connected
            and self.enabled
            and self.data is not None
            and self._quick_reconnects < QUICK_RECONNECTS
            and time.monotonic() >= self._next_retry
        ):
            # Kurzer Abbruch: letzten Stand behalten und sofort neu verbinden.
            self._quick_reconnects += 1
            self.config_entry.async_create_background_task(
                self.hass, self.async_refresh(), "soundcore_motion_boom_reconnect"
            )
            return
        self.async_set_updated_data(self._current())

    @callback
    def _current(self) -> SpeakerState | None:
        state = self.client.state
        if state is not None:
            self.firmware = state.firmware or self.firmware
        elif self.client.connected and not self._warned_format:
            self._warned_format = True
            _LOGGER.warning(
                "%s antwortet, aber in einem unbekannten Format. Bitte die Diagnosedaten"
                " herunterladen, damit das Format ergänzt werden kann",
                self.name,
            )
        return state

    async def _async_update_data(self) -> SpeakerState | None:
        if not self.enabled:
            return None
        try:
            if self.client.connected:
                await self.client.refresh()
                self._quick_reconnects = 0
            elif reason := self.client.transport.unreachable_reason():
                self.last_error = reason
            elif time.monotonic() >= self._next_retry:
                await self._connect()
        except SoundcoreError as err:
            # Ausgeschaltet oder außer Reichweite ist normal und kein Fehler.
            _LOGGER.debug("%s: %s", self.name, err)
            self.last_error = str(err)
            self.client.close()
        return self._current()

    async def _connect(self) -> None:
        try:
            await self.client.connect()
        except SoundcoreError:
            self._next_retry = time.monotonic() + self._retry_delay
            self._retry_delay = min(self._retry_delay * 2, RETRY_MAX)
            raise
        self._retry_delay = RETRY_MIN
        self._next_retry = 0.0
        self.last_error = None
        if not self.enabled:  # währenddessen ausgeschaltet
            self.client.close()
        elif self.client.simple and not self.client.scanned:
            self.config_entry.async_create_background_task(
                self.hass, self.client.scan(), "soundcore_motion_boom_scan"
            )

    async def async_connect(self) -> None:
        """Auf Wunsch des Nutzers sofort verbinden."""
        self.enabled = True
        self._next_retry = 0.0
        self._retry_delay = RETRY_MIN
        try:
            await self._connect()
        except SoundcoreError as err:
            self.last_error = str(err)
            raise HomeAssistantError(f"Verbindung fehlgeschlagen: {err}") from err
        finally:
            self.async_set_updated_data(self._current())

    async def async_disconnect(self) -> None:
        """Trennen und getrennt bleiben, z. B. damit das Handy verbinden kann."""
        self.enabled = False
        self.client.close()
        self.async_set_updated_data(None)
        try:
            await self.client.transport.release()
        except TransportError as err:
            raise HomeAssistantError(f"Trennen fehlgeschlagen: {err}") from err

    async def async_command(self, command: Callable[[], Awaitable[None]]) -> None:
        """Befehl ausführen, bei Verbindungsabbruch einmal wiederholen."""
        try:
            try:
                if self.client.state is None:
                    # Wartet auch, falls gerade im Hintergrund verbunden wird.
                    await self._connect()
                await command()
            except ConnectionLost:
                # Im Einzelmodus nicht wiederholen: Trennt der Lautsprecher wegen
                # des Befehls, würde es nur noch einmal passieren.
                if not self.enabled or self.client.simple:
                    raise
                await self._connect()
                await command()
        except SoundcoreError as err:
            self.last_error = str(err)
            raise HomeAssistantError(f"Befehl fehlgeschlagen: {err}") from err
        finally:
            # Nach einem Abbruch meldet sich das Neuverbinden mit dem neuen Stand.
            if self.client.connected and self.client.state is not None:
                self.async_set_updated_data(self._current())

    async def async_power_off(self) -> None:
        """Ausschalten und eine Weile nicht neu verbinden."""
        self._next_retry = time.monotonic() + POWER_OFF_PAUSE
        try:
            await self.client.power_off()
        except SoundcoreError as err:
            self._next_retry = 0.0
            raise HomeAssistantError(f"Ausschalten fehlgeschlagen: {err}") from err
        finally:
            self.async_set_updated_data(self._current())
