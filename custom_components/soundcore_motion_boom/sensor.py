"""Akkustand und Firmware."""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SoundcoreConfigEntry, SoundcoreCoordinator
from .entity import SoundcoreEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SoundcoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Sensoren anlegen."""
    async_add_entities(
        [BatterySensor(entry.runtime_data), FirmwareSensor(entry.runtime_data)]
    )


class BatterySensor(SoundcoreEntity, SensorEntity):
    """Akkustand in 20-Prozent-Schritten."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SoundcoreCoordinator) -> None:
        super().__init__(coordinator, "battery")

    @property
    def native_value(self) -> int | None:
        """Akkustand."""
        data = self.coordinator.data
        return data.battery_percent if data else None


class FirmwareSensor(SoundcoreEntity, SensorEntity):
    """Firmware-Version, bleibt auch getrennt sichtbar."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SoundcoreCoordinator) -> None:
        super().__init__(coordinator, "firmware")

    @property
    def available(self) -> bool:
        """Sobald die Version einmal gelesen wurde."""
        return self.coordinator.firmware is not None

    @property
    def native_value(self) -> str | None:
        """Version."""
        return self.coordinator.firmware
