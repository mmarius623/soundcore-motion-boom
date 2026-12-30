"""Automatische Abschaltzeit."""

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SoundcoreConfigEntry, SoundcoreCoordinator
from .entity import SoundcoreEntity
from .protocol import AUTO_POWER_OFF


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SoundcoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Auswahl anlegen."""
    async_add_entities([AutoPowerOffSelect(entry.runtime_data)])


class AutoPowerOffSelect(SoundcoreEntity, SelectEntity):
    """Zeit bis zum automatischen Ausschalten."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = [str(minutes) for minutes in AUTO_POWER_OFF]

    def __init__(self, coordinator: SoundcoreCoordinator) -> None:
        super().__init__(coordinator, "auto_power_off")

    @property
    def available(self) -> bool:
        """Nur, wenn das Gerät die Zeit meldet."""
        data = self.coordinator.data
        return super().available and data is not None and data.auto_power_off is not None

    @property
    def current_option(self) -> str | None:
        """Eingestellte Minuten."""
        data = self.coordinator.data
        if data is None or data.auto_power_off is None:
            return None
        return str(data.auto_power_off)

    async def async_select_option(self, option: str) -> None:
        """Zeit setzen."""
        await self.coordinator.async_command(
            lambda: self.coordinator.client.set_auto_power_off(int(option))
        )
