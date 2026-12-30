"""Soundcore Motion Boom für Home Assistant."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import SoundcoreConfigEntry, SoundcoreCoordinator, get_bluez

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.MEDIA_PLAYER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: SoundcoreConfigEntry) -> bool:
    """Lautsprecher einrichten."""
    coordinator = SoundcoreCoordinator(hass, entry)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Im Hintergrund, damit ein ausgeschalteter Lautsprecher den Start nicht bremst.
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), "soundcore_motion_boom_connect"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SoundcoreConfigEntry) -> bool:
    """Lautsprecher entladen."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    coordinator = entry.runtime_data
    coordinator.enabled = False
    coordinator.client.close()
    if not hass.config_entries.async_loaded_entries(DOMAIN):
        get_bluez(hass).close()
    return True
