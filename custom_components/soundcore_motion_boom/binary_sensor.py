"""Ladezustand."""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SoundcoreConfigEntry, SoundcoreCoordinator
from .entity import SoundcoreEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SoundcoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Sensor anlegen."""
    async_add_entities([ChargingSensor(entry.runtime_data)])


class ChargingSensor(SoundcoreEntity, BinarySensorEntity):
    """Ob der Akku lädt."""

    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SoundcoreCoordinator) -> None:
        super().__init__(coordinator, "charging")

    @property
    def is_on(self) -> bool | None:
        """Ladezustand."""
        data = self.coordinator.data
        return data.charging if data else None
