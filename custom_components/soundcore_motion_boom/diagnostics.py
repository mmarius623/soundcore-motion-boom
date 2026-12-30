"""Diagnosedaten, um das Protokoll der Motion Boom zu bestätigen."""

import re
from typing import Any

from homeassistant.core import HomeAssistant

from .const import CONF_TRANSPORT, TRANSPORT_CLASSIC
from .coordinator import SoundcoreConfigEntry


def _redact(body: bytes) -> str:
    """Seriennummer (lange Zeichenkette) unkenntlich machen, Rest als Hex."""
    # Firmware "12.34" direkt davor bleibt stehen.
    return re.sub(
        rb"(\.\d\d)?([0-9A-Za-z]{8,})",
        lambda match: (match[1] or b"") + b"*" * len(match[2]),
        body,
    ).hex(" ")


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
        "state_body_hex": _redact(client.last_state_body)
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
        "recent_frames": [
            {"command": f"{command:04x}", "body_length": length}
            for command, length in client.recent_frames
        ],
    }
