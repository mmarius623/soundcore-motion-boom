"""Verbindung zu einem Lautsprecher: Befehl senden, Antwort abwarten."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import replace

from . import protocol
from .protocol import Frame, FrameReader, SpeakerState
from .transport import Transport, TransportError

ATTEMPTS = 3
REPLY_TIMEOUT = 1.0


class SoundcoreError(Exception):
    """Der Lautsprecher ist nicht erreichbar oder antwortet nicht."""


class SoundcoreClient:
    """Steuert einen Lautsprecher über einen beliebigen Transport."""

    def __init__(self, transport: Transport, on_change: Callable[[], None]) -> None:
        self.transport = transport
        self._on_change = on_change
        self._open = False
        self._reader = FrameReader()
        self._lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        self._pending: tuple[int, asyncio.Future[Frame]] | None = None
        self._checksum = False
        self.state: SpeakerState | None = None
        self.last_state_body: bytes | None = None
        self.recent_raw: deque[str] = deque(maxlen=20)
        self.probe_log: list[str] = []
        self.recent_frames: deque[tuple[int, int]] = deque(maxlen=20)

    @property
    def connected(self) -> bool:
        """Ob der Steuerkanal offen ist."""
        return self._open

    @property
    def checksum(self) -> bool:
        """Ob das Gerät Prüfsummen verwendet."""
        return self._checksum

    async def connect(self) -> None:
        """Kanal öffnen und Status lesen."""
        async with self._connect_lock:
            if self.connected:
                return
            self._reader = FrameReader()
            self.probe_log.clear()
            try:
                await self.transport.open(self._received, self._closed)
            except TransportError as err:
                raise SoundcoreError(str(err)) from err
            self._open = True
            try:
                await self._handshake()
            except BaseException:
                self.close()
                raise

    async def _handshake(self) -> None:
        """Herausfinden, welche Schreibweise das Gerät versteht."""
        for confirm in self.transport.write_modes:
            self.transport.confirm_writes = confirm
            for checksum in (False, True):
                self._checksum = checksum
                try:
                    frame = await self._request(protocol.CMD_STATE, attempts=2)
                except SoundcoreError as err:
                    if not self.connected:
                        raise
                    self._note(confirm, checksum, str(err))
                    continue
                self._checksum = protocol.uses_checksum(frame)
                self._apply_state(frame)
                return
        await self._probe()
        raise SoundcoreError("Verbunden, aber keine Antwort auf die Statusabfrage")

    async def _probe(self) -> None:
        """Mit weiteren reinen Leseabfragen Daten für die Fehlersuche sammeln."""
        for command in (protocol.CMD_BATTERY_LEVEL, protocol.CMD_DEVICE_INFO):
            for confirm in self.transport.write_modes:
                self.transport.confirm_writes = confirm
                for checksum in (False, True):
                    self._checksum = checksum
                    try:
                        await self._request(command, attempts=1)
                        result = "Antwort"
                    except SoundcoreError as err:
                        if not self.connected:
                            raise
                        result = str(err)
                    self._note(confirm, checksum, f"{command:04x}: {result}")
        if (data := await self.transport.read_reply()) is not None:
            self.probe_log.append(f"Direkt gelesen: {protocol.redact(data) or 'leer'}")

    def _note(self, confirm: bool, checksum: bool, text: str) -> None:
        self.probe_log.append(
            f"{'mit' if confirm else 'ohne'} Bestätigung,"
            f" {'mit' if checksum else 'ohne'} Prüfsumme: {text}"
        )

    def close(self) -> None:
        """Verbindung beenden."""
        self.transport.close()
        self._reset()

    def _reset(self) -> None:
        self._open = False
        self.state = None
        if self._pending is not None and not self._pending[1].done():
            self._pending[1].set_exception(SoundcoreError("Verbindung getrennt"))

    def _closed(self) -> None:
        """Die Gegenseite hat getrennt."""
        self._reset()
        self._on_change()

    def _received(self, data: bytes) -> None:
        self.recent_raw.append(protocol.redact(data))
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

    async def _request(
        self, command: int, body: bytes = b"", attempts: int = ATTEMPTS
    ) -> Frame:
        async with self._lock:
            packet = protocol.build_frame(command, body, checksum=self._checksum)
            future: asyncio.Future[Frame] = asyncio.get_running_loop().create_future()
            self._pending = (command, future)
            try:
                for _ in range(attempts):
                    if not self._open:
                        raise SoundcoreError("Nicht verbunden")
                    try:
                        await self.transport.write(packet)
                    except TransportError as err:
                        raise SoundcoreError(str(err)) from err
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
