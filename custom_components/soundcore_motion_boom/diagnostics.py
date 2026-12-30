"""Diagnosedaten, um das Protokoll der Motion Boom zu bestätigen."""

from typing import Any

from homeassistant.core import HomeAssistant

from .const import CONF_TRANSPORT, TRANSPORT_CLASSIC
from .coordinator import SoundcoreConfigEntry
from .protocol import redact


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SoundcoreConfigEntry
) -> dict[str, Any]:
    """Diagnosedaten ohne Adresse und Seriennummer."""
    coordinator = entry.runtime_data
    client = coordinator.client
    state = client.state
    return {
        "connected": client.connected,
        "transport": entry.data.get(CONF_TRANSPORT, TRANSPORT_CLASSIC),
        "transport_details": client.transport.details,
        "unreachable_reason": client.transport.unreachable_reason(),
        "checksum": client.checksum,
        "max_volume": coordinator.max_volume,
        "last_error": (coordinator.last_error or "").replace(
            coordinator.address, "**"
        ),
        "state_body_hex": redact(client.last_state_body, coordinator.address)
        if client.last_state_body
        else None,
        "state": {
            "battery_level": state.battery_level,
            "charging": state.charging,
            "volume": state.volume,
            "auto_power_off": state.auto_power_off,
            "firmware": state.firmware,
            "eq_preset": state.eq_preset,
        }
        if state
        else None,
        "single_values": {
            f"{command:04x}": redact(body, coordinator.address)
            for command, body in client.values.items()
        },
        "drops": list(client.drops),
        "scan_finished": client.scanned,
        "changes": list(client.changes),
        "probe_log": client.probe_log,
        "recent_raw": list(client.recent_raw),
        "recent_frames": [
            {"command": f"{command:04x}", "body_length": length}
            for command, length in client.recent_frames
        ],
    }
