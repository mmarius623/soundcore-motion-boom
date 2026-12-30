"""Verbindung zu einem Lautsprecher: Befehl senden, Antwort abwarten."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import replace
import time

from . import protocol
from .protocol import Frame, FrameReader, SpeakerState
from .transport import Transport, TransportError

ATTEMPTS = 3
CONNECT_ATTEMPTS = 3
RECONNECT_DELAY = 1.0
SCAN_TIMEOUT = 0.5
VERIFY_DELAY = 0.3
WRITE_RETRY_DELAY = 0.5
REPLY_TIMEOUT = 1.0


class SoundcoreError(Exception):
    """Der Lautsprecher ist nicht erreichbar oder antwortet nicht."""


class ConnectionLost(SoundcoreError):
    """Die Verbindung brach ab, der Befehl kam evtl. nicht an."""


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
        self.simple = False
        self._scan_queue = deque(protocol.SCAN_COMMANDS)
        self._opened_at = 0.0
        self._last_command = 0
        self.drops: deque[str] = deque(maxlen=20)
        self.values: dict[int, bytes] = {}
        self.changes: deque[str] = deque(maxlen=50)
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
        """Kanal öffnen und Status lesen; nach einem Abbruch neu versuchen."""
        async with self._connect_lock:
            if self.connected:
                return
            self.probe_log.clear()
            for attempt in range(1, CONNECT_ATTEMPTS + 1):
                try:
                    await self._connect_once()
                    return
                except ConnectionLost as err:
                    self.probe_log.append(f"Verbindung {attempt} abgebrochen: {err}")
                    if attempt == CONNECT_ATTEMPTS:
                        raise
                    await asyncio.sleep(RECONNECT_DELAY)

    async def _connect_once(self) -> None:
        self._reader = FrameReader()
        try:
            await self.transport.open(self._received, self._closed)
        except TransportError as err:
            raise SoundcoreError(str(err)) from err
        self._open = True
        self._opened_at = time.monotonic()
        try:
            await self._handshake()
        except SoundcoreError as err:
            lost = not self.connected
            self.close()
            if lost:
                raise ConnectionLost(str(err)) from err
            raise
        except BaseException:
            self.close()
            raise

    async def _handshake(self) -> None:
        """Herausfinden, welche Abfragen und welche Schreibweise das Gerät versteht."""
        # Die Motion+ meldet alles auf 0101, die Motion Boom kennt nur Einzelabfragen.
        commands = [protocol.CMD_STATE, protocol.CMD_SINGLE_VOLUME]
        if self.transport.single_queries:
            commands.remove(protocol.CMD_STATE)
        for command in commands:
            for confirm in self.transport.write_modes:
                self.transport.confirm_writes = confirm
                for checksum in (True, False):
                    self._checksum = checksum
                    try:
                        frame = await self._request(command, attempts=1)
                    except SoundcoreError as err:
                        if not self.connected:
                            raise
                        self._note(confirm, checksum, str(err))
                        continue
                    self.simple = command == protocol.CMD_SINGLE_VOLUME
                    if self.simple:
                        self._checksum = frame.sum_matches
                        self._apply_volume(self._strip(frame))
                    else:
                        self._checksum = protocol.uses_checksum(frame)
                        self._apply_state(frame)
                    return
        if (data := await self.transport.read_reply()) is not None:
            self.probe_log.append(f"Direkt gelesen: {self._redact(data) or 'leer'}")
        raise SoundcoreError("Verbunden, aber keine Antwort auf die Statusabfrage")

    def _redact(self, data: bytes) -> str:
        return protocol.redact(data, self.transport.address)

    @property
    def scanned(self) -> bool:
        """Ob alle Leseabfragen einmal gestellt wurden."""
        return not self._scan_queue

    async def scan(self) -> None:
        """Per Leseabfrage prüfen, was das Gerät noch meldet."""
        while self._scan_queue and self.connected:
            # Vorher entfernen: Trennt das Gerät bei einer Abfrage, darf sie sich
            # nach dem Neuverbinden nicht wiederholen.
            command = self._scan_queue.popleft()
            try:
                await self._read(command, attempts=1, timeout=SCAN_TIMEOUT)
            except SoundcoreError:
                continue
        self._on_change()

    async def _read(
        self, command: int, attempts: int = ATTEMPTS, timeout: float | None = None
    ) -> None:
        """Einzelwert lesen und Änderungen für die Diagnose festhalten."""
        body = self._strip(await self._request(command, b"", attempts, timeout))
        old = self.values.get(command)
        if old is not None and old != body:
            self.changes.append(
                f"{time.strftime('%H:%M:%S')} {command:04x}:"
                f" {self._redact(old)} -> {self._redact(body)}"
            )
        self.values[command] = body
        self._apply_single(command, body)

    def _apply_single(self, command: int, body: bytes) -> None:
        if command == protocol.CMD_SINGLE_VOLUME:
            self._apply_volume(body)
        elif command == protocol.CMD_SINGLE_BATTERY and self.state and len(body) == 1:
            self.state = replace(self.state, battery_level=body[0])

    def _apply_volume(self, body: bytes) -> None:
        if len(body) != 1:
            return
        if self.state is None:
            self.state = SpeakerState(volume=body[0])
        else:
            self.state = replace(self.state, volume=body[0])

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
            self._pending[1].set_exception(ConnectionLost("Verbindung getrennt"))

    def _closed(self) -> None:
        """Die Gegenseite hat getrennt."""
        self.drops.append(
            f"{time.strftime('%H:%M:%S')} nach {time.monotonic() - self._opened_at:.0f} s,"
            f" letzter Befehl {self._last_command:04x}"
        )
        self._reset()
        self._on_change()

    def _received(self, data: bytes) -> None:
        self.recent_raw.append(self._redact(data))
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
        elif self.simple:
            self._apply_single(frame.command, body)
        elif frame.command == protocol.CMD_VOLUME_NOTICE:
            self._apply_volume(body)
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
        self,
        command: int,
        body: bytes = b"",
        attempts: int = ATTEMPTS,
        timeout: float | None = None,
    ) -> Frame:
        async with self._lock:
            packet = protocol.build_frame(command, body, checksum=self._checksum)
            future: asyncio.Future[Frame] = asyncio.get_running_loop().create_future()
            self._pending = (command, future)
            self._last_command = command
            error = f"Keine Antwort auf Befehl {command:04x}"
            try:
                for _ in range(attempts):
                    if not self._open:
                        raise ConnectionLost("Nicht verbunden")
                    try:
                        await self.transport.write(packet)
                    except TransportError as err:
                        error = str(err)
                        # Auch wenn schon neu verbunden ist: Der Abbruch steht hier.
                        if future.done() or not self._open:
                            raise ConnectionLost(error) from err
                        # Ein einzelner GATT-Fehler muss nicht das Ende sein.
                        await asyncio.sleep(WRITE_RETRY_DELAY)
                        continue
                    done, _pending = await asyncio.wait(
                        [future], timeout=timeout or REPLY_TIMEOUT
                    )
                    if done:
                        return future.result()
                raise SoundcoreError(error)
            finally:
                self._pending = None
                future.cancel()

    async def refresh(self) -> None:
        """Status neu lesen."""
        if not self.simple:
            self._apply_state(await self._request(protocol.CMD_STATE))
            return
        await self._read(protocol.CMD_SINGLE_VOLUME)
        for command in list(self.values):
            if command != protocol.CMD_SINGLE_VOLUME:
                await self._read(command)

    async def _set(self, command: int, value: int) -> None:
        # Unbekanntes Statusformat heißt: Das Gerät versteht evtl. auch die
        # Befehle anders. Dann lieber nichts senden.
        if self.state is None:
            raise SoundcoreError("Status nicht lesbar, Befehl nicht gesendet")
        if not self.simple:
            await self._request(command, bytes([value]))
            await self.refresh()
            return
        try:
            await self._request(command, bytes([value]), attempts=1)
        except ConnectionLost:
            raise
        except SoundcoreError:
            pass  # Ohne Bestätigung entscheidet das Zurücklesen.

    async def _verify(self, command: int, value: int) -> None:
        """Zurücklesen, ob der Wert übernommen wurde."""
        for _ in range(3):
            await self._read(command)
            if self.values[command] == bytes([value]):
                return
            await asyncio.sleep(VERIFY_DELAY)
        raise SoundcoreError(
            f"Der Lautsprecher hat den Wert {value} nicht übernommen,"
            f" er meldet {self._redact(self.values[command])}"
        )

    async def set_volume(self, level: int) -> None:
        """Lautstärke in Gerätestufen setzen."""
        if self.simple:
            await self._set(protocol.CMD_SINGLE_SET_VOLUME, level)
            await self._verify(protocol.CMD_SINGLE_VOLUME, level)
        else:
            await self._set(protocol.CMD_SET_VOLUME, level)

    async def set_auto_power_off(self, minutes: int) -> None:
        """Abschaltzeit setzen."""
        self._require_full_mode()
        await self._set(
            protocol.CMD_SET_AUTO_POWER_OFF, protocol.AUTO_POWER_OFF[minutes]
        )

    async def set_eq_preset(self, preset: int) -> None:
        """EQ-Voreinstellung wählen."""
        self._require_full_mode()
        await self._set(protocol.CMD_SET_EQ_PRESET, preset)

    async def power_off(self) -> None:
        """Lautsprecher ausschalten."""
        self._require_full_mode()
        if self.state is None:
            raise SoundcoreError("Status nicht lesbar, Befehl nicht gesendet")
        try:
            await self._request(protocol.CMD_POWER_OFF)
        except SoundcoreError:
            # Trennt das Gerät, bevor es bestätigt, hat es sich ausgeschaltet.
            if self.connected:
                raise
        self.close()

    def _require_full_mode(self) -> None:
        """Befehle der Motion+ nicht an Geräte senden, die sie anders verstehen."""
        if self.simple:
            raise SoundcoreError("Der Befehl ist für dieses Gerät noch nicht bekannt")
