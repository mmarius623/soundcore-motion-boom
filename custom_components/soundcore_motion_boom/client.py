"""Verbindung zu einem Lautsprecher: Befehl senden, Antwort abwarten."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import replace
import logging
import os

from . import protocol
from .bluez import BluezError, BluezManager
from .protocol import Frame, FrameReader, SpeakerState

_LOGGER = logging.getLogger(__name__)

ATTEMPTS = 3
REPLY_TIMEOUT = 1.0


class SoundcoreError(Exception):
    """Der Lautsprecher ist nicht erreichbar oder antwortet nicht."""


class SoundcoreClient:
    """Steuert einen Lautsprecher über den RFCOMM-Kanal."""

    def __init__(
        self, bluez: BluezManager, address: str, on_change: Callable[[], None]
    ) -> None:
        self._bluez = bluez
        self._address = address
        self._on_change = on_change
        self._fd: int | None = None
        self._uuid: str | None = None
        self._reader = FrameReader()
        self._lock = asyncio.Lock()
        self._pending: tuple[int, asyncio.Future[Frame]] | None = None
        self._checksum = False
        self.state: SpeakerState | None = None
        self.uuid: str | None = None
        self.last_state_body: bytes | None = None
        self.recent_frames: deque[tuple[int, int]] = deque(maxlen=20)

    @property
    def connected(self) -> bool:
        """Ob der Steuerkanal offen ist."""
        return self._fd is not None

    @property
    def checksum(self) -> bool:
        """Ob das Gerät Prüfsummen verwendet."""
        return self._checksum

    async def connect(self) -> None:
        """Kanal öffnen und Status lesen."""
        if self.connected:
            return
        try:
            fd, uuid = await self._bluez.open_channel(self._address)
        except BluezError as err:
            raise SoundcoreError(str(err)) from err
        os.set_blocking(fd, False)
        self._fd = fd
        self._uuid = self.uuid = uuid
        self._reader = FrameReader()
        asyncio.get_running_loop().add_reader(fd, self._readable)
        try:
            await self._handshake()
        except BaseException:
            self.close()
            raise

    async def _handshake(self) -> None:
        """Herausfinden, ob das Gerät mit oder ohne Prüfsumme spricht."""
        for checksum in (False, True):
            self._checksum = checksum
            try:
                frame = await self._request(protocol.CMD_STATE)
            except SoundcoreError:
                if not self.connected or checksum:
                    raise
                continue
            self._checksum = protocol.uses_checksum(frame)
            self._apply_state(frame)
            return

    def close(self) -> None:
        """Kanal schließen."""
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        asyncio.get_running_loop().remove_reader(fd)
        os.close(fd)
        if self._uuid is not None:
            self._bluez.release_channel(self._uuid)
            self._uuid = None
        self.state = None
        if self._pending is not None and not self._pending[1].done():
            self._pending[1].set_exception(SoundcoreError("Verbindung getrennt"))

    def _readable(self) -> None:
        assert self._fd is not None
        try:
            data = os.read(self._fd, 4096)
        except BlockingIOError:
            return
        except OSError as err:
            _LOGGER.debug("Lesefehler: %s", err)
            data = b""
        if not data:
            self.close()
            self._on_change()
            return
        for frame in self._reader.feed(data):
            self._handle(frame)

    def _handle(self, frame: Frame) -> None:
        self.recent_frames.append((frame.command, len(frame.body)))
        if self._pending is not None and self._pending[0] == frame.command:
            future = self._pending[1]
            if not future.done():
                future.set_result(frame)
                return
        # Unaufgeforderte Meldung, z. B. nach Tastendruck am Gerät
        body = self._strip(frame)
        if frame.command == protocol.CMD_STATE:
            self._apply_state(frame)
        elif self.state is None or len(body) != 1:
            return
        elif frame.command == protocol.CMD_BATTERY_LEVEL:
            if body[0] > protocol.BATTERY_STEPS:
                return
            self.state = replace(self.state, battery_level=body[0])
        elif frame.command == protocol.CMD_BATTERY_CHARGING:
            self.state = replace(self.state, charging=body[0] == 1)
        else:
            return
        self._on_change()

    def _strip(self, frame: Frame) -> bytes:
        return frame.body[:-1] if self._checksum else frame.body

    def _apply_state(self, frame: Frame) -> None:
        self.last_state_body = self._strip(frame)
        self.state = protocol.parse_state(self.last_state_body)

    async def _request(self, command: int, body: bytes = b"") -> Frame:
        async with self._lock:
            packet = protocol.build_frame(command, body, checksum=self._checksum)
            future: asyncio.Future[Frame] = asyncio.get_running_loop().create_future()
            self._pending = (command, future)
            try:
                for _ in range(ATTEMPTS):
                    if self._fd is None:
                        raise SoundcoreError("Nicht verbunden")
                    try:
                        os.write(self._fd, packet)
                    except OSError as err:
                        raise SoundcoreError(f"Senden fehlgeschlagen: {err}") from err
                    done, _pending = await asyncio.wait(
                        [future], timeout=REPLY_TIMEOUT
                    )
                    if done:
                        return future.result()
                raise SoundcoreError(f"Keine Antwort auf Befehl {command:04x}")
            finally:
                self._pending = None
                future.cancel()

    async def refresh(self) -> None:
        """Status neu lesen."""
        self._apply_state(await self._request(protocol.CMD_STATE))

    async def _set(self, command: int, value: int) -> None:
        # Unbekanntes Statusformat heißt: Das Gerät versteht evtl. auch die
        # Befehle anders. Dann lieber nichts senden.
        if self.state is None:
            raise SoundcoreError("Status nicht lesbar, Befehl nicht gesendet")
        await self._request(command, bytes([value]))
        await self.refresh()

    async def set_volume(self, level: int) -> None:
        """Lautstärke in Gerätestufen setzen."""
        await self._set(protocol.CMD_SET_VOLUME, level)

    async def set_auto_power_off(self, minutes: int) -> None:
        """Abschaltzeit setzen."""
        await self._set(
            protocol.CMD_SET_AUTO_POWER_OFF, protocol.AUTO_POWER_OFF[minutes]
        )

    async def set_eq_preset(self, preset: int) -> None:
        """EQ-Voreinstellung wählen."""
        await self._set(protocol.CMD_SET_EQ_PRESET, preset)

    async def power_off(self) -> None:
        """Lautsprecher ausschalten."""
        if self.state is None:
            raise SoundcoreError("Status nicht lesbar, Befehl nicht gesendet")
        try:
            await self._request(protocol.CMD_POWER_OFF)
        except SoundcoreError:
            # Trennt das Gerät, bevor es bestätigt, hat es sich ausgeschaltet.
            if self.connected:
                raise
        self.close()
