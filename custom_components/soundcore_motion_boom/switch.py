"""Bluetooth-Verbindung herstellen und trennen."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SoundcoreConfigEntry, SoundcoreCoordinator
from .entity import SoundcoreEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SoundcoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Schalter anlegen."""
    async_add_entities([ConnectionSwitch(entry.runtime_data)])


class ConnectionSwitch(SoundcoreEntity, SwitchEntity):
    """An heißt: tatsächlich verbunden."""

    def __init__(self, coordinator: SoundcoreCoordinator) -> None:
        super().__init__(coordinator, "connection")

    @property
    def available(self) -> bool:
        """Immer bedienbar."""
        return True

    @property
    def is_on(self) -> bool:
        """Ob verbunden."""
        return (
            self.coordinator.client.connected or self.coordinator.data is not None
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Verbinden."""
        await self.coordinator.async_connect()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Trennen und getrennt bleiben."""
        await self.coordinator.async_disconnect()
