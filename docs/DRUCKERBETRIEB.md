# Betrieb neben einem Drucker (Klipper/Mainsail)

> **Optional.** Im aktuellen Aufbau läuft der Scandienst auf einem **eigenen** Raspberry Pi 5 (mit Paperless-ngx) und Klipper auf einem getrennten Pi 4.
> Dieses Dokument gilt nur, wenn Scanner und Drucker auf **demselben** Pi laufen sollen. Das ist nicht geprüft, der Druckerschutz (Moonraker-Abfrage)
> ist weiter im Dienst enthalten und schaltet sich nur ein, wenn Moonraker gefunden wird.

Frage: Läuft der eSCL-Server auf einem Raspberry Pi 4 mit MainsailOS parallel zu einem 3D-Drucker (Klipper, Moonraker, Mainsail)?

**Kurzfassung:** Aus den Messungen und der Konfiguration spricht nichts dagegen, solange nicht gleichzeitig gedruckt wird. Ein echter Dauertest
mit angeschlossenem Drucker auf einem Pi 4 steht aus, siehe Abschnitt „Nicht geprüft".

## Was geprüft wurde

Testsystem: **Raspberry Pi 5 (16 GB)** mit MainsailOS (Klipper, Moonraker, Mainsail/nginx, KlipperScreen, Crowsnest installiert).
Am Testsystem war **kein Drucker-Mikrocontroller angeschlossen** (Klipper meldet „mcu: Unable to connect").

| Prüfung | Ergebnis |
|---|---|
| Portkonflikte | Mainsail/nginx belegt **80**, Moonraker **7125**, Crowsnest bedient Webcams standardmäßig auf **8080**. Der Server nutzt deshalb **8095** (Installer wählt ab dort den ersten freien Port) |
| Bonjour | MainsailOS bringt Avahi mit; der Scanner erscheint als `_uscan._tcp` neben dem Hostnamen `<name>.local` |
| CPU | Umrechnung einer Seite (28 MB Rohdaten → 200 dpi, Graustufen, Weißen, JPEG): **0,3 s** auf dem Pi 5 (im Betrieb gemessen). Auf einem Pi 4 ist mit rund dem 2- bis 3-fachen zu rechnen |
| Speicher | Spitze **160 MB** (Resident) bei einem 300-dpi-Auftrag; der Dienst ist auf 400 MB begrenzt |
| USB-Last | 28,5 MB in ca. 8,5 s ≈ 27 Mbit/s im Mittel, also gut 5 % von USB 2.0 (480 Mbit/s) |
| Priorität | Dienst läuft mit `Nice=19`, `CPUSchedulingPolicy=idle`, `IOSchedulingClass=idle`: Klipper und Moonraker werden bevorzugt |
| Druckerschutz | Mit einem simulierten Moonraker getestet: bei `printing`/`paused` lehnt der Server neue Scans mit **503** ab, bei `standby` nimmt er sie an. Ist Moonraker nicht erreichbar, wird nicht blockiert |

## Warum es sicher sein sollte, aber nicht garantiert ist

- Klipper reagiert empfindlich auf Verzögerungen des Hosts („Timer too close", „MCU shutdown"). Die Hauptgefahr ist CPU-Last während eines Drucks.
  Der Scan selbst braucht wenig CPU, die Bildumrechnung kurz einen Kern. Deshalb: niedrigste Priorität und Druckerschutz (standardmäßig an,
  wenn der Installer Moonraker findet).
- Pi 4: vier Kerne, 1 bis 8 GB RAM. Die Speicherspitze von 160 MB passt auch zu 1 GB. Die USB-A-Ports des Pi 4 hängen an einem Hub-Chip; USB-2.0-Geräte
  (Scanner, Drucker-Controller per USB) teilen sich dessen Bandbreite. Bei 27 Mbit/s Scannerlast ist das unkritisch, aber nicht gemessen.
- Webcam (Crowsnest/ustreamer) belastet die CPU zusätzlich. Wer während eines Drucks mit Webcam scannen will, sollte den Druckerschutz nicht abschalten.

## Nicht geprüft

- ein echter Druck oder Fahrbefehle des Druckers **während** eines Scans (am Testsystem war kein Drucker-MCU angeschlossen),
- ein Pi 4 (getestet wurde ein Pi 5),
- Langzeitbetrieb.

## Checkliste für den eigenen Test am Pi 4 mit Drucker

1. Installieren: `sudo ./install/install.sh` (Druckerschutz wird automatisch aktiviert, wenn Moonraker läuft).
2. Ohne Druck prüfen, ob ein Scan klappt (Mac oder `scan_cli.py`).
3. Druckerschutz kurz abschalten, um den Härtetest zu fahren: in `/etc/default/iriscan-escl` die Zeile `ESCL_MOONRAKER=…` auskommentieren,
   `sudo systemctl restart iriscan-escl`.
4. Im Mainsail-Terminal Fahrbefehle ohne Heizen auslösen (Achsen leer bewegen, z. B. `G28`, mehrere lange `G1`-Fahrten) und **gleichzeitig** vom Mac
   scannen. Danach in `klippy.log` nach `Timer too close`, `MCU shutdown`, `Lost communication` suchen.
5. Bleiben die Meldungen aus, die Zeile wieder aktivieren (Schutz an) oder bewusst aus lassen. Treten sie auf: Schutz an lassen und Scans nur
   im Leerlauf des Druckers machen.
6. Mit `top`/`htop` die CPU-Last während des Scans ansehen; `journalctl -u iriscan-escl` zeigt Aufträge und Fehler.
