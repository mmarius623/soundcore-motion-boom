"""Lautstärke, EQ und Ausschalten."""

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SoundcoreConfigEntry, SoundcoreCoordinator
from .entity import SoundcoreEntity
from .protocol import EQ_PRESET_COUNT

# Die Namen der Voreinstellungen sind für die Motion Boom nicht bekannt.
SOUND_MODES = [f"EQ {number}" for number in range(1, EQ_PRESET_COUNT + 1)]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SoundcoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Media-Player anlegen."""
    async_add_entities([SoundcoreMediaPlayer(entry.runtime_data)])


class SoundcoreMediaPlayer(SoundcoreEntity, MediaPlayerEntity):
    """Der Lautsprecher selbst."""

    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_sound_mode_list = SOUND_MODES

    def __init__(self, coordinator: SoundcoreCoordinator) -> None:
        super().__init__(coordinator, "speaker")

    @property
    def volume_step(self) -> float:
        """Eine Gerätestufe."""
        return 1 / self.coordinator.max_volume

    @property
    def available(self) -> bool:
        """Auch ausgeschaltet sichtbar."""
        return True

    @property
    def state(self) -> MediaPlayerState:
        """An, sobald der Lautsprecher verbunden ist."""
        if self.coordinator.client.connected or self.coordinator.data is not None:
            return MediaPlayerState.ON
        return MediaPlayerState.OFF

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Bedienung nur anbieten, wenn der Status lesbar ist."""
        if self.coordinator.data is None:
            return MediaPlayerEntityFeature(0)
        features = (
            MediaPlayerEntityFeature.VOLUME_SET | MediaPlayerEntityFeature.VOLUME_STEP
        )
        if not self.coordinator.client.simple:
            features |= MediaPlayerEntityFeature.TURN_OFF
        if self.coordinator.data.eq_preset is not None:
            features |= MediaPlayerEntityFeature.SELECT_SOUND_MODE
        return features

    @property
    def volume_level(self) -> float | None:
        """Lautstärke von 0 bis 1."""
        if (data := self.coordinator.data) is None:
            return None
        return min(1.0, data.volume / self.coordinator.max_volume)

    @property
    def sound_mode(self) -> str | None:
        """Aktive EQ-Voreinstellung; None bei eigenem EQ aus der App."""
        data = self.coordinator.data
        if data is None or data.eq_preset is None or data.eq_preset >= EQ_PRESET_COUNT:
            return None
        return SOUND_MODES[data.eq_preset]

    async def async_set_volume_level(self, volume: float) -> None:
        """Lautstärke setzen."""
        level = round(volume * self.coordinator.max_volume)
        await self.coordinator.async_command(
            lambda: self.coordinator.client.set_volume(level)
        )

    async def async_select_sound_mode(self, sound_mode: str) -> None:
        """EQ-Voreinstellung wählen."""
        await self.coordinator.async_command(
            lambda: self.coordinator.client.set_eq_preset(
                SOUND_MODES.index(sound_mode)
            )
        )

    async def async_turn_off(self) -> None:
        """Ausschalten. Einschalten geht über Bluetooth nicht."""
        await self.coordinator.async_power_off()
