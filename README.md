# Soundcore Motion Boom für Home Assistant

Koppelt die Anker Soundcore Motion Boom (A3118) per Bluetooth und steuert sie lokal, ohne Cloud.

**Status: experimentell.** Die Integration wurde gegen einen simulierten Lautsprecher getestet, nicht gegen echte Hardware. Die Befehle stammen von der Schwester-Box Motion+ (A3116). Antwortet die Motion Boom in einem anderen Format, sendet die Integration keine Steuerbefehle und schreibt eine Warnung ins Protokoll.

## Funktionen

| Entität | Funktion |
| --- | --- |
| Media-Player | Lautstärke, EQ-Voreinstellung 1 bis 6, Ausschalten |
| Akku, Lädt, Firmware | Akku in 20-Prozent-Schritten, Ladezustand, Version |
| Automatisch ausschalten | 5, 10, 30 oder 60 Minuten |
| Verbindung | Bluetooth verbinden und trennen |

## Voraussetzungen

Einer von zwei Wegen:

- **Bluetooth-Gateways (empfohlen):** ESPHome-Bluetooth-Proxy mit aktiven Verbindungen (`bluetooth_proxy: active: true`). Shelly-Geräte empfangen nur und können nicht verbinden.
- **Bluetooth direkt am Home-Assistant-Rechner:** klassisches Bluetooth, Linux mit BlueZ. Beim Container muss `/run/dbus` eingebunden sein.

Getestet mit Home Assistant 2026.10.4.

### Einzelmodus der Motion Boom

Die Motion Boom beantwortet die Sammelabfrage der Motion+ nicht, sondern nur Einzelabfragen. Die Befehle für Akku (`0102`) und Lautstärke (`0109` lesen, `0188` setzen) sind von ähnlich aufgebauten Lautsprechern (Tronsmart Mirtune C3 Plus, Tribit StormBox Micro 2) abgeleitet. Ausschalten, EQ, Ladezustand und Abschaltzeit sind bei der Motion Boom noch gesperrt oder ohne Wert, weil ihre Befehle nicht bekannt sind. Die Diagnosedaten zeigen unter `single_values`, `changes` und `drops`, was die Box meldet und wann sie trennt.

## Installation

1. In HACS über das Drei-Punkte-Menü **Benutzerdefinierte Repositories** öffnen, `https://github.com/mmarius623/soundcore-motion-boom` als Typ **Integration** hinzufügen und herunterladen. Ohne HACS: den Ordner `custom_components/soundcore_motion_boom` nach `/config/custom_components/` kopieren.
2. Home Assistant neu starten.
3. Lautsprecher einschalten und die Soundcore-App schließen. Nur für den Weg ohne Gateway zusätzlich vom Handy trennen und die Bluetooth-Taste drücken.
4. **Einstellungen > Geräte & Dienste > Integration hinzufügen > Soundcore Motion Boom**.

## Grenzen

- **Einschalten geht nicht.** Ist der Lautsprecher aus, ist auch sein Bluetooth aus.
- **Keine Tonausgabe.** Die Integration steuert nur, und Gateways übertragen grundsätzlich keinen Ton. Für Musik und Sprachausgabe braucht es Bluetooth direkt am Home-Assistant-Rechner und zusätzlich eine App (Add-on), zum Beispiel <https://github.com/dcybeldesign/ha-mpd-bluetooth-bridge>.
- Solange Home Assistant verbunden ist, kann die Soundcore-App (bei klassischem Bluetooth auch das Handy) eventuell nicht verbinden, und der Lautsprecher schaltet sich eventuell nicht selbst aus. Dafür gibt es den Schalter „Verbindung“. Nach einem Neustart von Home Assistant ist er wieder an.
- Was hinter „EQ 1“ bis „EQ 6“ steckt, ist für die Motion Boom nicht bekannt. Einfach durchhören.

## Wenn etwas nicht passt

- **Volle Lautstärke wird nicht erreicht oder falsch angezeigt:** Lautsprecher am Gerät ganz laut stellen, Diagnosedaten herunterladen und den Wert `volume` in den Optionen als „Lautstärkestufen“ eintragen.
- **Warnung „unbekanntes Format“ oder keine Reaktion:** Diagnosedaten herunterladen (Gerät > Drei-Punkte-Menü). Adresse und Seriennummer sind darin unkenntlich gemacht.
- **Mehr Details im Protokoll:**

  ```yaml
  logger:
    logs:
      custom_components.soundcore_motion_boom: debug
  ```

## Quelle

Die Protokollkenntnisse stammen aus [OpenSCQ30](https://github.com/Oppzippy/OpenSCQ30) und aus Geräteberichten im Projekt [PairFree](https://github.com/Omega-Destroyer/PairFree). Kein offizielles Anker-Produkt.
