# IRIScan Express 4 unter Linux – eSCL/AirScan-Server für macOS

Der **IRIScan Express 4** (USB `0a38:0161`) hat nur Windows- und (veraltet und nicht mehr nutzbare) macOS-Treiber. Dieses Projekt macht ihn auf einem Raspberry Pi nutzbar:
Ein selbst geschriebener Treiber (aus USB-Mitschnitten und dem dekompilierten Windows-Treiber abgeleitet) holt die Bilddaten, und ein
kleiner **eSCL-/AirScan-Server** bietet den Scanner im Netz an. Der Mac findet ihn per Bonjour und scannt aus „Bildaufnahme", „Vorschau"
oder „Drucker & Scanner", ohne Treiber, ohne Pi-Kenntnisse im Alltag.

```
 Mac (Bildaufnahme) ──WLAN/LAN──► Raspberry Pi ──USB──► IRIScan Express 4
   eSCL über HTTP, Bonjour        iriscan-escl.service
```

> Status: läuft stabil auf einem Raspberry Pi 5 (Raspberry Pi OS/MainsailOS, Debian 13). Ein Scan dauert rund 9 Sekunden. Nicht getestet:
> Pi 4 und Betrieb neben einem angeschlossenen Drucker (siehe [docs/DRUCKERBETRIEB.md](docs/DRUCKERBETRIEB.md)).

## Funktionsumfang

- Einblatt-Einzug („Document Feeder"), A4, 300 dpi Hardware; 100/150/200/300 dpi per Verkleinerung
- Farbe und Graustufen, Ausgabe JPEG oder PDF
- schwarze Scannerränder werden automatisch abgeschnitten
- Blattsensor: ohne Blatt meldet der Server „Einzug leer" bzw. lehnt den Auftrag mit 409 ab
- das Seitenende meldet der Scanner selbst (kein Raten nach Bildgröße)
- Wiederherstellung nach Abbrüchen ohne Neustecken (Reste entleeren, Bulk-Only-Reset, USB-Reset)
- Druckerschutz: läuft Klipper/Moonraker auf dem Pi, werden Scans während eines Drucks abgelehnt
- Tastenscan: Taste am Scanner drücken, Blätter nacheinander scannen, daraus entsteht ein mehrseitiges PDF in einem Zielordner (z. B. NAS)
- Kommandozeilen-Scan ohne Server (`scan_cli.py`)

Nicht enthalten: mehrere Seiten pro Auftrag (der Client startet je Seite einen neuen Auftrag), Auflösungen über 300 dpi, andere Formate als A4,
Anmeldung/Verschlüsselung (HTTP im Heimnetz, wie bei AirScan üblich).

## Neuen Raspberry Pi einrichten

Voraussetzungen: Raspberry Pi mit Raspberry Pi OS oder MainsailOS (Debian ab 12), Netzwerk, Scanner per USB 2.0 am Pi
(Zero 2 W, 3, 4, 5; ein USB-Anschluss mit High Speed ist nötig).

```bash
git clone https://github.com/Meffi29a/iriscan-express4-linux.git iriscan && cd iriscan
./install/install.sh --dry-run        # zeigt nur, was passieren würde (ohne sudo)
sudo ./install/install.sh             # installieren
```

Das Skript erledigt alles:

1. installiert `python3-usb`, `python3-pil`, `avahi-daemon`, `curl` (nur was fehlt)
2. wählt einen freien Port ab 8095 (80 belegt Mainsail, 8080 meist die Webcam von Crowsnest), merkt ihn sich in `/etc/default/iriscan-escl`
3. legt den Systembenutzer `iriscan` an und kopiert die Programme nach `/opt/iriscan`
4. installiert die udev-Regel (USB-Zugriff und Abkoppeln des Kernel-Treibers `usb-storage`, der den Scanner sonst als Laufwerk belegt);
   der Dienst koppelt `usb-storage` zusätzlich bei jedem Start selbst ab, weil die Regel allein nach einem Neustart des Pi nicht zuverlässig greift
5. erkennt Moonraker (Port 7125) und aktiviert dann den Druckerschutz
6. legt den systemd-Dienst `iriscan-escl` an (niedrigste CPU-/IO-Priorität, 400 MB Speichergrenze) und startet ihn
7. meldet den Scanner per Avahi als `_uscan._tcp` an und prüft mit einem Selbsttest, ob der Dienst antwortet

Optionen: `--port N`, `--no-printer-guard`, `--dry-run`, `--uninstall`. Erneutes Ausführen aktualisiert eine bestehende Installation.

### Am Mac benutzen

1. Blatt in den Scanner legen (Einzug, bis er es greift).
2. „Bildaufnahme" öffnen (oder Systemeinstellungen → Drucker & Scanner → Scanner hinzufügen), **„IRIScan Express 4 (\<Pi-Name\>)"** wählen,
   „Scannen".

Prüfen ohne GUI:

```bash
dns-sd -B _uscan._tcp local                              # der Scanner muss erscheinen
curl http://<pi-name>.local:<port>/eSCL/ScannerStatus     # AdfState: ScannerAdfLoaded / ScannerAdfEmpty
```

### Tastenscan: Blatt einlegen, Taste drücken, PDF landet im Ordner (z. B. NAS)

Der Scanner hat eine Taste. Der Pi fragt sie ab (der Scanner meldet sie nicht von selbst) und scannt bei Tastendruck:

```bash
sudo ./install/install.sh --pdf-dir /mnt/nas/scans        # PDFs landen hier; Zwischenablage /var/lib/iriscan/inbox
```

Ablauf: Blatt einlegen → Taste drücken → der Scanner zieht das Blatt ein, die Seite wird als JPEG in der Zwischenablage gespeichert.
Am Ende die Taste ohne Blatt drücken oder lang gedrückt halten, um das PDF sofort zu erzeugen.
Nächstes Blatt einlegen und wieder die Taste drücken: Es wird die nächste Seite desselben Dokuments. Das Dokument ist fertig, wenn
**die Taste ohne eingelegtes Blatt gedrückt wird**, **die Taste lang gedrückt wird** (ab etwa einer Sekunde) oder wenn `--doc-timeout` Sekunden
(Standard 90) lang nichts mehr passiert. Dann baut der Dienst
**ein mehrseitiges PDF** im PDF-Ordner (die JPEG-Daten werden unverändert eingebettet) und **löscht danach die JPEG-Dateien**. Beim Stoppen des Dienstes wird ein offenes Dokument ebenfalls abgeschlossen; nach einem Absturz oder Neustart
nimmt der Dienst übrig gebliebene Seiten wieder auf. Ist das Ziel (z. B. das NAS) nicht erreichbar, bleiben die JPEGs erhalten und der Dienst
versucht es alle 30 Sekunden erneut. Während eines Drucks (Druckerschutz) wird die Taste ignoriert; ohne Blatt und ohne offenes Dokument meldet der Dienst nur `no_paper`.

| Einstellung (`/etc/default/iriscan-escl`) | Option | Bedeutung |
|---|---|---|
| `ESCL_PDF_DIR` | `--pdf-dir` | Zielordner der fertigen PDFs; schaltet den Tastenscan ein |
| `ESCL_PAGE_DIR` | `--page-dir` | Zwischenablage der JPEG-Seiten (lokal auf dem Pi lassen, nicht auf dem NAS) |
| `ESCL_DOC_TIMEOUT` | `--doc-timeout` | Sekunden ohne neue Seite, bis das PDF gebaut wird (90) |
| `ESCL_BUTTON_DPI` | `--button-dpi` | Auflösung (100/150/200/300, Standard **200**) |
| `ESCL_BUTTON_COLOR=1` | `--button-color` | Farbe statt Graustufen (Standard: Graustufen) |
| `ESCL_BUTTON_WHITEN=0` | `--no-whiten` | Papierhintergrund nicht auf Weiß ziehen (Standard: wird weiß) |
| `ESCL_BUTTON_QUALITY` | `--button-quality` | JPEG-Qualität 1–95 (Standard 75) |
| `ESCL_NOTIFY_URL` | `--notify-url` | Webhook, bekommt Text per POST (z. B. `https://ntfy.sh/<thema>` oder Home Assistant) |
| `ESCL_NOTIFY_CMD` | `--notify-cmd` | Shell-Befehl mit `ESCL_EVENT` und `ESCL_TEXT` in der Umgebung (z. B. eine LED am GPIO schalten) |

**Rückmeldung:** Die Farbe der Taste lässt sich **nicht** per Software ändern (siehe [docs/PROTOKOLL.md](docs/PROTOKOLL.md), Abschnitt Taste): Sie ist
blau im Ruhezustand und blinkt rot bei Fehlern oder fehlendem Blatt, das bestimmt die Firmware. Stattdessen meldet der Dienst die Ereignisse
`page_saved`, `document_finished`, `no_paper` und `error` per Webhook oder Befehl, z. B. als Nachricht aufs Handy.
Das NAS muss auf dem Pi eingebunden sein (NFS oder SMB) und dem Benutzer `iriscan` Schreibrechte geben.

**Archiv mit OCR:** Zeigt `--pdf-dir` auf den Eingangsordner von Paperless-ngx, landen die PDFs automatisch durchsuchbar im Archiv, siehe [docs/PAPERLESS.md](docs/PAPERLESS.md).

### Kommandozeile am Pi (ohne Mac)

```bash
sudo systemctl stop iriscan-escl                 # der Dienst darf den Scanner nicht gleichzeitig nutzen
python3 /opt/iriscan/scan_cli.py seite.jpg       # 300 dpi Farbe
python3 /opt/iriscan/scan_cli.py seite.pdf --dpi 200 --gray
sudo systemctl start iriscan-escl
```

## Fehlersuche

| Symptom | Ursache / Abhilfe |
|---|---|
| Scanner erscheint am Mac nicht | `systemctl status iriscan-escl`, `avahi-daemon` aktiv? Mac und Pi im selben Netz/VLAN (mDNS)? |
| `Resource busy` im Protokoll | `usb-storage` belegt den Scanner: `sudo systemctl restart iriscan-escl` (koppelt ihn ab) oder Scanner einmal neu stecken |
| Auftrag wird mit 409 abgelehnt | kein Blatt erkannt: Blatt bis zum Anschlag einlegen, Blattsensor wird erst dann gelesen |
| 503 „Der Drucker druckt gerade" | Druckerschutz aktiv; `--no-printer-guard` bei der Installation oder `ESCL_MOONRAKER` in `/etc/default/iriscan-escl` entfernen |
| Scanner blinkt rot | Es lag kein Blatt, als der Scanner angesteckt wurde bzw. beim Scan-Start: Blatt einlegen, kurz warten; bleibt es, Scanner aus- und einstecken |
| `Overflow`/`Timeout` nach Abbruch | wird beim nächsten Verbinden automatisch behoben (Entleeren, Bulk-Only-Reset, USB-Reset) |
| Protokoll ansehen | `journalctl -u iriscan-escl -f` |

Konfiguration: `/etc/default/iriscan-escl` (`ESCL_PORT`, `ESCL_MOONRAKER`), danach `sudo systemctl restart iriscan-escl`.

## Deinstallieren

```bash
sudo ./install/install.sh --uninstall
```

entfernt Dienst, Programme, udev-Regel, Bonjour-Datei, Konfiguration und den Benutzer `iriscan`. Die Pakete bleiben installiert.

## Aufbau des Repos

| Pfad | Inhalt |
|---|---|
| `src/iriscan.py` | Treiberbibliothek (pyusb): Verbindung mit Wiederherstellung, Blattsensor, Scan-Schleife |
| `src/escl_server.py` | eSCL-Server, Bildaufbereitung (Pillow), Druckerschutz, Erzeugung der Avahi-Datei |
| `src/scan_cli.py` | Einzelscan auf der Kommandozeile |
| `install/` | `install.sh`, udev-Regel, systemd-Dienst, `unbind-storage.sh` |
| `docs/PROTOKOLL.md` | das abgeleitete USB-Protokoll des Scanners |
| `docs/PAPERLESS.md` | Paperless-ngx (Docker) als Archiv mit OCR, Einrichtung und Praxistest |
| `install/paperless/` | Compose-Datei und Einrichtungsskript für Paperless-ngx |
| `docs/DRUCKERBETRIEB.md` | Betrieb neben Klipper/Mainsail, Messwerte, Grenzen |
| `docs/ANALYSE.md` | wie das Protokoll ermittelt wurde (Mitschnitt, Ghidra), Irrtümer und offene Punkte |
| `tools/` | Parser für USBPcap-Mitschnitte, Ghidra-Skripte für das Dekompilieren |

## Hinweise zu Recht und Herkunft

Das Protokoll wurde zur Herstellung der Interoperabilität aus eigenen USB-Mitschnitten und der Analyse der Treiberdateien auf dem eigenen
Rechner abgeleitet. Das Repo enthält **keine** Treiberdateien, Dekompilate oder Mitschnitte (siehe `.gitignore`); `docs/ANALYSE.md`
beschreibt, wie man sie selbst erzeugt. „IRIS", „IRIScan" und „Canon" sind Marken ihrer Inhaber. Es gibt keine Gewähr.
