"""Zugriff auf BlueZ über D-Bus: suchen, koppeln, verbinden, RFCOMM öffnen.

Home Assistants eigene Bluetooth-Schnittstelle kann nur Bluetooth LE. Der
Lautsprecher spricht aber klassisches Bluetooth, deshalb der direkte Weg.
"""

import asyncio
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass
import logging
import os
import time
from typing import Any

from dbus_fast import BusType, DBusError, Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.errors import DBusFastError
from dbus_fast.service import ServiceInterface, dbus_method

_LOGGER = logging.getLogger(__name__)

BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
OBJECT_PATH = "/de/soundcore_motion_boom"

SPP_UUID = "00001101-0000-1000-8000-00805f9b34fb"
VENDOR_UUID_PREFIX = "0cf12d31-fac3-4553-bd80-d6832e7"

CALL_TIMEOUT = 30
CHANNEL_TIMEOUT = 15
MAJOR_CLASS_AUDIO = 0x04


class BluezError(Exception):
    """Fehler beim Zugriff auf Bluetooth."""


class DeviceNotFound(BluezError):
    """BlueZ kennt das Gerät nicht."""


@dataclass(frozen=True)
class BluezDevice:
    """Ein BlueZ bekanntes Gerät."""

    path: str
    address: str
    name: str
    paired: bool
    connected: bool
    uuids: tuple[str, ...]
    device_class: int

    @property
    def is_audio(self) -> bool:
        """Ob das Gerät wie ein Lautsprecher aussieht."""
        name = self.name.lower()
        return (
            (self.device_class >> 8) & 0x1F == MAJOR_CLASS_AUDIO
            or "soundcore" in name
            or "motion boom" in name
        )

    @property
    def is_soundcore(self) -> bool:
        """Ob Name oder Dienst auf Soundcore hinweisen."""
        name = self.name.lower()
        return (
            "soundcore" in name
            or "motion boom" in name
            or any(uuid.startswith(VENDOR_UUID_PREFIX) for uuid in self.uuids)
        )


class _Profile(ServiceInterface):
    """Nimmt die von BlueZ geöffneten RFCOMM-Kanäle entgegen."""

    def __init__(self) -> None:
        super().__init__("org.bluez.Profile1")
        self.waiting: dict[str, asyncio.Future[int]] = {}

    @dbus_method()
    def Release(self) -> None:
        """BlueZ gibt das Profil frei."""

    @dbus_method()
    def NewConnection(self, device: "o", fd: "h", properties: "a{sv}") -> None:  # noqa: F821, F722, UP037
        """Ein Kanal ist offen."""
        future = self.waiting.pop(device, None)
        if future is None or future.done():
            os.close(fd)
            raise DBusError("org.bluez.Error.Rejected", "Keine Verbindung erwartet")
        future.set_result(fd)

    @dbus_method()
    def RequestDisconnection(self, device: "o") -> None:  # noqa: F821, UP037
        """BlueZ trennt. Das Ende sieht der Client am geschlossenen Kanal."""


class _Agent(ServiceInterface):
    """Bestätigt nur Kopplungen ohne PIN, die diese Integration selbst startet."""

    def __init__(self, device_path: str) -> None:
        super().__init__("org.bluez.Agent1")
        self._device_path = device_path

    def _check(self, device: str) -> None:
        if device != self._device_path:
            raise DBusError("org.bluez.Error.Rejected", "Fremdes Gerät")

    @dbus_method()
    def Release(self) -> None:
        """BlueZ gibt den Agenten frei."""

    @dbus_method()
    def Cancel(self) -> None:
        """BlueZ bricht die Anfrage ab."""

    @dbus_method()
    def RequestAuthorization(self, device: "o") -> None:  # noqa: F821, UP037
        """Kopplung ohne PIN bestätigen."""
        self._check(device)

    @dbus_method()
    def AuthorizeService(self, device: "o", uuid: "s") -> None:  # noqa: F821, UP037
        """Dienst des gekoppelten Geräts erlauben."""
        self._check(device)


class BluezManager:
    """Eine gemeinsame D-Bus-Verbindung für alle Lautsprecher."""

    def __init__(self) -> None:
        self._bus: MessageBus | None = None
        self._bus_lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        self._profiles: dict[str, tuple[str, _Profile]] = {}
        self._in_use: Counter[str] = Counter()
        self._counter = 0

    async def _get_bus(self) -> MessageBus:
        async with self._bus_lock:
            if self._bus is None or not self._bus.connected:
                self._profiles.clear()
                self._in_use.clear()
                try:
                    self._bus = await MessageBus(
                        bus_type=BusType.SYSTEM, negotiate_unix_fd=True
                    ).connect()
                except (OSError, EOFError, DBusFastError) as err:
                    self._bus = None
                    raise BluezError(f"D-Bus nicht erreichbar: {err}") from err
            return self._bus

    def close(self) -> None:
        """D-Bus-Verbindung schließen; BlueZ meldet die Profile dann selbst ab."""
        if self._bus is not None and self._bus.connected:
            self._bus.disconnect()
        self._bus = None

    async def _call(
        self,
        path: str,
        interface: str,
        member: str,
        signature: str = "",
        body: list[Any] | None = None,
        wait: float = CALL_TIMEOUT,
    ) -> list[Any]:
        bus = await self._get_bus()
        try:
            async with asyncio.timeout(wait):
                reply = await bus.call(
                    Message(
                        destination=BLUEZ,
                        path=path,
                        interface=interface,
                        member=member,
                        signature=signature,
                        body=body or [],
                    )
                )
        except TimeoutError as err:
            raise BluezError(f"{member}: Zeitüberschreitung") from err
        except (OSError, EOFError, DBusFastError) as err:
            raise BluezError(f"{member}: {err}") from err
        if reply is None:
            raise BluezError(f"{member}: keine Antwort")
        if reply.message_type is MessageType.ERROR:
            text = reply.body[0] if reply.body else ""
            raise BluezError(f"{reply.error_name}: {text}")
        return reply.body

    async def _objects(self) -> dict[str, dict[str, dict[str, Variant]]]:
        body = await self._call(
            "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"
        )
        return body[0]

    async def devices(self) -> list[BluezDevice]:
        """Alle Geräte, die BlueZ kennt."""
        result = []
        for path, interfaces in (await self._objects()).items():
            if (raw := interfaces.get(DEVICE)) is None:
                continue
            props = {key: variant.value for key, variant in raw.items()}
            result.append(
                BluezDevice(
                    path=path,
                    address=props["Address"].upper(),
                    name=props.get("Name") or props.get("Alias") or props["Address"],
                    paired=props.get("Paired", False),
                    connected=props.get("Connected", False),
                    uuids=tuple(uuid.lower() for uuid in props.get("UUIDs", [])),
                    device_class=props.get("Class", 0),
                )
            )
        return result

    async def find(self, address: str) -> BluezDevice:
        """Gerät nach Adresse suchen; gekoppelte Einträge haben Vorrang."""
        matches = [dev for dev in await self.devices() if dev.address == address.upper()]
        if not matches:
            raise DeviceNotFound(f"{address} ist nicht bekannt")
        return max(matches, key=lambda dev: (dev.connected, dev.paired))

    async def scan(self, seconds: float) -> list[BluezDevice]:
        """Nach klassischen Bluetooth-Geräten suchen."""
        adapters = [
            path
            for path, interfaces in (await self._objects()).items()
            if (adapter := interfaces.get(ADAPTER))
            and (powered := adapter.get("Powered"))
            and powered.value
        ]
        if not adapters:
            raise BluezError("Kein eingeschalteter Bluetooth-Adapter gefunden")
        started = []
        try:
            for path in adapters:
                try:
                    await self._call(
                        path,
                        ADAPTER,
                        "SetDiscoveryFilter",
                        "a{sv}",
                        [{"Transport": Variant("s", "bredr")}],
                    )
                    await self._call(path, ADAPTER, "StartDiscovery")
                    started.append(path)
                except BluezError as err:
                    _LOGGER.warning("Suche auf %s nicht möglich: %s", path, err)
            if not started:
                raise BluezError("Die Suche konnte nicht gestartet werden")
            # Vor dem Stoppen lesen: Danach verwirft BlueZ ungekoppelte Geräte.
            deadline = time.monotonic() + seconds
            while True:
                await asyncio.sleep(min(2, seconds))
                devices = await self.devices()
                if time.monotonic() >= deadline or any(
                    dev.is_soundcore and not dev.paired for dev in devices
                ):
                    break
            _LOGGER.info(
                "Suche auf %s beendet: %d Geräte, davon klassisches Bluetooth: %s",
                started,
                len(devices),
                [dev.name for dev in devices if dev.device_class] or "keine",
            )
            return devices
        finally:
            for path in started:
                with suppress(BluezError):
                    await self._call(path, ADAPTER, "StopDiscovery")

    async def pair(self, address: str) -> None:
        """Koppeln (falls nötig) und als vertrauenswürdig markieren."""
        device = await self.find(address)
        if not device.paired:
            bus = await self._get_bus()
            agent = _Agent(device.path)
            agent_path = f"{OBJECT_PATH}/agent"
            bus.export(agent_path, agent)
            try:
                await self._call(
                    "/org/bluez",
                    "org.bluez.AgentManager1",
                    "RegisterAgent",
                    "os",
                    [agent_path, "NoInputNoOutput"],
                )
                await self._call(device.path, DEVICE, "Pair")
            finally:
                with suppress(BluezError):
                    await self._call(
                        "/org/bluez",
                        "org.bluez.AgentManager1",
                        "UnregisterAgent",
                        "o",
                        [agent_path],
                    )
                bus.unexport(agent_path, agent)
        await self._call(
            device.path,
            "org.freedesktop.DBus.Properties",
            "Set",
            "ssv",
            [DEVICE, "Trusted", Variant("b", True)],
        )

    async def disconnect(self, address: str) -> None:
        """Bluetooth-Verbindung ganz trennen, auch den Ton."""
        device = await self.find(address)
        if device.connected:
            await self._call(device.path, DEVICE, "Disconnect")

    async def open_channel(self, address: str) -> tuple[int, str]:
        """Steuerkanal öffnen. Gibt Dateideskriptor und Dienst-UUID zurück."""
        async with self._connect_lock:
            device = await self.find(address)
            if not device.paired:
                raise BluezError("Der Lautsprecher ist nicht gekoppelt")
            if not device.connected:
                try:
                    await self._call(device.path, DEVICE, "Connect")
                except BluezError as err:
                    # Ohne Audiodienst auf dem Host meldet BlueZ hier einen Fehler,
                    # obwohl der Steuerkanal funktioniert.
                    if "profile-unavailable" not in str(err):
                        raise
                    _LOGGER.debug("Kein Audioprofil verfügbar: %s", err)
                device = await self.find(address)

            candidates = [
                uuid for uuid in device.uuids if uuid.startswith(VENDOR_UUID_PREFIX)
            ]
            if not candidates and SPP_UUID in device.uuids:
                candidates = [SPP_UUID]
            if not candidates:
                raise BluezError(
                    f"Kein Soundcore-Steuerdienst gefunden, nur: {device.uuids}"
                )
            error: BluezError | None = None
            for uuid in candidates:
                try:
                    return await self._open_uuid(device.path, uuid), uuid
                except BluezError as err:
                    _LOGGER.debug("Kanal %s: %s", uuid, err)
                    error = err
            assert error is not None
            raise error

    async def _open_uuid(self, device_path: str, uuid: str) -> int:
        profile = await self._ensure_profile(uuid)
        future: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        profile.waiting[device_path] = future
        try:
            await self._call(
                device_path,
                DEVICE,
                "ConnectProfile",
                "s",
                [uuid],
                wait=CHANNEL_TIMEOUT,
            )
            async with asyncio.timeout(CHANNEL_TIMEOUT):
                fd = await future
        except (BluezError, TimeoutError, asyncio.CancelledError) as err:
            profile.waiting.pop(device_path, None)
            if future.done() and not future.cancelled():
                os.close(future.result())
            if isinstance(err, asyncio.CancelledError):
                raise
            await self._drop_profile(uuid)
            raise BluezError(str(err) or "Kanal: Zeitüberschreitung") from err
        self._in_use[uuid] += 1
        return fd

    async def _ensure_profile(self, uuid: str) -> _Profile:
        bus = await self._get_bus()
        if uuid in self._profiles:
            return self._profiles[uuid][1]
        self._counter += 1
        path = f"{OBJECT_PATH}/profile{self._counter}"
        profile = _Profile()
        bus.export(path, profile)
        try:
            await self._call(
                "/org/bluez",
                "org.bluez.ProfileManager1",
                "RegisterProfile",
                "osa{sv}",
                [path, uuid, {"Role": Variant("s", "client")}],
            )
        except BluezError:
            bus.unexport(path, profile)
            raise
        self._profiles[uuid] = (path, profile)
        return profile

    async def _drop_profile(self, uuid: str) -> None:
        """Profil neu anmelden lassen, z. B. nach einem Neustart von BlueZ."""
        if self._in_use[uuid] > 0 or uuid not in self._profiles:
            return
        path, profile = self._profiles.pop(uuid)
        with suppress(BluezError):
            await self._call(
                "/org/bluez",
                "org.bluez.ProfileManager1",
                "UnregisterProfile",
                "o",
                [path],
            )
        if self._bus is not None:
            self._bus.unexport(path, profile)

    def release_channel(self, uuid: str) -> None:
        """Vom Client nach dem Schließen des Kanals aufzurufen."""
        if self._in_use[uuid] > 0:
            self._in_use[uuid] -= 1
