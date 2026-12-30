"""Konstanten für Soundcore Motion Boom."""

from datetime import timedelta

DOMAIN = "soundcore_motion_boom"
MANUFACTURER = "Anker Soundcore"

CONF_TRANSPORT = "transport"
TRANSPORT_BLE = "ble"
TRANSPORT_CLASSIC = "classic"

CONF_MAX_VOLUME = "max_volume"
# 16 Stufen gelten für die Motion+. Für die Motion Boom ist das eine Annahme.
DEFAULT_MAX_VOLUME = 16

POLL_INTERVAL = timedelta(seconds=30)
RETRY_MIN = 15
POWER_OFF_PAUSE = 60
RETRY_MAX = 300
