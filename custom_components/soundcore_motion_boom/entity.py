"""Gemeinsame Basis der Entitäten."""

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import SoundcoreCoordinator


class SoundcoreEntity(CoordinatorEntity[SoundcoreCoordinator]):
    """Entität, die nur bei lesbarem Status verfügbar ist."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SoundcoreCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.address)},
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            manufacturer=MANUFACTURER,
            model="Motion Boom",
            name=coordinator.config_entry.title,
        )

    @property
    def available(self) -> bool:
        """Ob ein Status vorliegt."""
        return super().available and self.coordinator.data is not None
