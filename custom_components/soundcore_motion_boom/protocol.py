"""Soundcore-Protokoll (Bytes rein, Bytes raus, ohne Bluetooth).

Aufbau eines Pakets:
    5 Byte Richtung | 2 Byte Befehl | 2 Byte Gesamtlänge (LE) | Daten | [Prüfsumme]

Die Befehle und das Statusformat stammen von der Schwester-Box Motion+ (A3116),
dokumentiert vom Projekt OpenSCQ30. Für die Motion Boom (A3118) sind sie eine
begründete Annahme. Deshalb wird jeder Status geprüft, bevor er gilt.
"""

from dataclasses import dataclass
import re

OUTBOUND = bytes.fromhex("08ee000000")
INBOUND = bytes.fromhex("09ff000001")
# Beim Lesen zählen nur die ersten zwei Bytes, falls ein Modell die übrigen ändert.
_INBOUND_START = INBOUND[:2]
HEADER_LEN = 9
MAX_FRAME_LEN = 1024

CMD_STATE = 0x0101
# Bei Kopfhörern der Akku, bei der Motion+ nachweislich die Lautstärke
CMD_VOLUME_NOTICE = 0x0103
CMD_BATTERY_CHARGING = 0x0104
CMD_SET_VOLUME = 0x0181
CMD_SET_AUTO_POWER_OFF = 0x0183
CMD_POWER_OFF = 0x0185
CMD_SET_EQ_PRESET = 0x0281

EQ_PRESET_COUNT = 6
BATTERY_STEPS = 5
# Einzelabfragen der Motion Boom. Vorbild sind Lautsprecher mit gleichem Aufbau:
# Tronsmart Mirtune C3 Plus (gleiche Nummern) und Tribit StormBox Micro 2 (gleiche
# Nummern in Gruppe 02, dort ist 0288 das Setzen der Lautstärke zu 0209).
# 0181 darf hier nie gesendet werden: Die Motion Boom trennt daraufhin.
CMD_SINGLE_BATTERY = 0x0102
CMD_SINGLE_VOLUME = 0x0109
CMD_SINGLE_SET_VOLUME = 0x0188
SINGLE_MAX_VOLUME = 31
SCAN_COMMANDS = (
    *(CMD_SINGLE_BATTERY, 0x0103, 0x0104, 0x0105, 0x0106),
    *(0x0108, CMD_SINGLE_VOLUME, 0x0111, 0x0113),
)
# Minuten -> Wert im Protokoll
AUTO_POWER_OFF = {5: 1, 10: 2, 30: 3, 60: 4}

# Laden, Akku, Lautstärke, unbekannt, Abschaltzeit, Firmware "12.34", Seriennummer,
# EQ-Nummer, 9 EQ-Bänder
_STATE_PREFIX_LEN = 5
_STATE_BODY_LEN = 36
_FIRMWARE_AND_SERIAL = re.compile(rb"\d\d\.\d\d[0-9A-Za-z]{16}")


@dataclass(frozen=True)
class Frame:
    """Ein empfangenes Paket. Die Prüfsumme ist, falls vorhanden, noch im Body."""

    command: int
    body: bytes
    sum_matches: bool


@dataclass(frozen=True)
class SpeakerState:
    """Status des Lautsprechers."""

    volume: int
    battery_level: int | None = None
    charging: bool | None = None
    auto_power_off: int | None = None
    firmware: str | None = None
    serial: str | None = None
    eq_preset: int | None = None

    @property
    def battery_percent(self) -> int | None:
        """Akku in Prozent (die Motion+ meldet nur 0 bis 5)."""
        if self.battery_level is None:
            return None
        if self.battery_level <= BATTERY_STEPS:
            return self.battery_level * 100 // BATTERY_STEPS
        # Manche Lautsprecher melden stattdessen direkt Prozent.
        return self.battery_level if 10 < self.battery_level <= 100 else None


def build_frame(command: int, body: bytes = b"", *, checksum: bool = False) -> bytes:
    """Paket zum Lautsprecher bauen."""
    length = HEADER_LEN + len(body) + checksum
    frame = OUTBOUND + command.to_bytes(2, "big") + length.to_bytes(2, "little") + body
    return frame + bytes([sum(frame) & 0xFF]) if checksum else frame


class FrameReader:
    """Setzt den Bytestrom wieder zu Paketen zusammen."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[Frame]:
        """Daten anhängen und alle vollständigen Pakete zurückgeben."""
        self._buffer += data
        frames: list[Frame] = []
        while True:
            start = self._buffer.find(_INBOUND_START)
            if start < 0:
                # Ein angefangener Header am Ende muss erhalten bleiben.
                del self._buffer[: max(0, len(self._buffer) - len(_INBOUND_START) + 1)]
                return frames
            del self._buffer[:start]
            if len(self._buffer) < HEADER_LEN:
                return frames
            length = int.from_bytes(self._buffer[7:9], "little")
            if not HEADER_LEN <= length <= MAX_FRAME_LEN:
                del self._buffer[:1]
                continue
            if len(self._buffer) < length:
                return frames
            raw = bytes(self._buffer[:length])
            del self._buffer[:length]
            frames.append(
                Frame(
                    command=int.from_bytes(raw[5:7], "big"),
                    body=raw[HEADER_LEN:],
                    sum_matches=length > HEADER_LEN
                    and sum(raw[:-1]) & 0xFF == raw[-1],
                )
            )


def redact(data: bytes, address: str = "") -> str:
    """Hex-Darstellung ohne Seriennummer und Bluetooth-Adresse."""
    # Klassische und LE-Adresse unterscheiden sich nur im ersten Byte.
    if tail := bytes.fromhex(address.replace(":", ""))[1:]:
        for secret in (tail, tail[::-1]):
            data = data.replace(secret, b"*" * len(secret))
    # Firmware "12.34" direkt davor bleibt stehen.
    return re.sub(
        rb"(\.\d\d)?([0-9A-Za-z]{8,})",
        lambda match: (match[1] or b"") + b"*" * len(match[2]),
        data,
    ).hex(" ")


def uses_checksum(frame: Frame) -> bool:
    """Am Statuspaket erkennen, ob das Gerät Prüfsummen verwendet."""
    # Die bekannte Länge entscheidet zuerst: Eine passende Summe kann Zufall sein.
    return frame.sum_matches and len(frame.body) != _STATE_BODY_LEN


def parse_state(body: bytes) -> SpeakerState | None:
    """Status lesen. None, wenn das Format nicht zur Motion+ passt."""
    match = _FIRMWARE_AND_SERIAL.match(body, _STATE_PREFIX_LEN)
    if match is None or body[0] > 1:
        return None
    text = match.group().decode("ascii")
    rest = body[match.end() :]
    minutes = {value: key for key, value in AUTO_POWER_OFF.items()}
    return SpeakerState(
        battery_level=body[1] if body[1] <= BATTERY_STEPS else None,
        charging=body[0] == 1,
        volume=body[2],
        auto_power_off=minutes.get(body[4]),
        firmware=text[:5],
        serial=text[5:],
        eq_preset=rest[0] if rest else None,
    )
