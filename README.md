# IRIScan Express 4 unter Linux

Der **IRIScan Express 4** (USB `0a38:0161`, Einzug für A4) hat nur Windows- und (veraltete, nicht mehr nutzbare) macOS-Treiber. Dieses Projekt macht ihn auf einem Raspberry Pi
nutzbar. Ein selbst geschriebener Treiber (aus USB-Mitschnitten und dem dekompilierten Windows-Treiber abgeleitet) holt die Bilddaten.
Darauf setzen zwei Wege auf:

1. **Tastenscan:** Blatt einlegen, Taste am Scanner drücken. Der Pi scannt, sammelt die Seiten und legt ein mehrseitiges PDF in einem Ordner ab.
   Zeigt dieser Ordner auf den Eingang von **Paperless-ngx**, landet das Dokument mit OCR durchsuchbar im Archiv.
2. **eSCL/AirScan:** Der Pi bietet den Scanner im Netz an, der Mac findet ihn per Bonjour und scannt aus „Bildaufnahme", „Vorschau" oder
   „Drucker & Scanner", ohne Treiber.

```
 Taste ──► Raspberry Pi ──► PDF in /srv/paperless/consume ──► Paperless-ngx (Docker): OCR, Archiv, Suche
            iriscan-escl ◄──USB── IRIScan Express 4
 Mac (Bildaufnahme) ──eSCL/Bonjour──► iriscan-escl
```

> Stand: läuft auf einem Raspberry Pi 5 (16 GB, NVMe-SSD, Raspberry Pi OS Lite 64 Bit, Debian 13) mit Paperless-ngx 3.4 in Docker.
> Getestet: 11 Blätter A4 nacheinander per Taste, daraus ein PDF, automatische Übernahme und OCR in Paperless. Ein Blatt dauert rund 9 Sekunden.

## Funktionsumfang

- Einblatt-Einzug, A4, 300 dpi in der Hardware; 100/150/200/300 dpi per Verkleinerung
- Farbe und Graustufen, Ausgabe JPEG oder PDF
- schwarze Scannerränder werden automatisch abgeschnitten
- Blattsensor: ohne Blatt meldet der Server „Einzug leer" bzw. lehnt den Auftrag mit 409 ab
- das Seitenende meldet der Scanner selbst
- Wiederherstellung nach Abbrüchen ohne Neustecken (Reste entleeren, Bulk-Only-Reset, USB-Reset)
- Tastenscan mit mehrseitigem PDF (siehe unten); beim Tastenscan wird der graue Papierhintergrund auf Weiß gezogen
- Kommandozeilen-Scan ohne Server (`scan_cli.py`)

Nicht enthalten: mehrere Seiten pro eSCL-Auftrag (der Client startet je Seite einen neuen Auftrag), Auflösungen über 300 dpi, andere Formate als A4,
Anmeldung und Verschlüsselung (HTTP im Heimnetz, wie bei AirScan üblich).

## Einrichtung

Voraussetzungen: Raspberry Pi (3, 4 oder 5) mit Raspberry Pi OS Lite 64 Bit (Debian ab 12), Netzwerk, Scanner an einem USB-2.0-Anschluss.
Für Paperless-ngx empfehlen sich ein Pi 5 oder 4 mit mindestens 4 GB RAM und eine SSD.

### 1. Scandienst

```bash
git clone https://github.com/Meffi29a/iriscan-express4-linux.git iriscan && cd iriscan
./install/install.sh --dry-run                                    # zeigt nur, was passieren würde
sudo ./install/install.sh --pdf-dir /srv/paperless/consume        # installieren, PDFs landen hier
```

Das Skript installiert `python3-usb`, `python3-pil`, `avahi-daemon` und `curl`, legt den Systembenutzer `iriscan` an, kopiert die Programme nach
`/opt/iriscan`, setzt die udev-Regel, schreibt `/etc/default/iriscan-escl`, richtet den systemd-Dienst `iriscan-escl` (niedrige CPU-/IO-Priorität,
400 MB Speichergrenze) ein, meldet den Scanner per Avahi als `_uscan._tcp` an und prüft den Dienst mit einem Selbsttest. Der Port ist 8095
(oder der nächste freie). Der Dienst koppelt `usb-storage` bei jedem Start vom Scanner ab, weil der Kernel ihn sonst als Laufwerk belegt.

Optionen: `--port N`, `--pdf-dir ORDNER`, `--page-dir ORDNER`, `--doc-timeout SEKUNDEN`, `--no-printer-guard`, `--dry-run`, `--uninstall`.
Erneutes Ausführen aktualisiert eine bestehende Installation und behält die Einstellungen.

### 2. Paperless-ngx (optional, Archiv mit OCR)

```bash
sudo apt-get install -y docker.io docker-compose
sudo sh install/paperless/setup.sh
cd /srv/paperless && sudo docker-compose exec webserver python3 manage.py createsuperuser
```

Weboberfläche: `http://<pi>:8000`. Einzelheiten, Messwerte und Stolpersteine: [docs/PAPERLESS.md](docs/PAPERLESS.md).

## Tastenscan

Der Scanner hat eine Taste, die der Pi laufend abfragt.

| Aktion | Wirkung |
|---|---|
| Blatt einlegen, Taste **kurz** drücken | Das Blatt wird gescannt und als Seite des offenen Dokuments gespeichert |
| Taste **lang** drücken (ab etwa einer Sekunde) | Dokument ist fertig, das PDF wird sofort gebaut |
| Taste **ohne Blatt** drücken | Dokument ist fertig |
| 90 Sekunden (`--doc-timeout`) keine neue Seite | Dokument ist fertig |

Beim Fertigstellen baut der Dienst **ein mehrseitiges PDF** im PDF-Ordner (die JPEG-Daten werden unverändert eingebettet) und löscht danach die
JPEG-Seiten. Ein einzelnes Blatt wird ebenfalls ein einseitiges PDF. Beim Stoppen des Dienstes wird ein offenes Dokument abgeschlossen, nach einem
Neustart nimmt er übrig gebliebene Seiten wieder auf. Ist der Zielordner (z. B. ein NAS) nicht erreichbar, bleiben die JPEGs erhalten und der Dienst
versucht es alle 30 Sekunden erneut. Ein NAS muss auf dem Pi eingebunden sein und dem Benutzer `iriscan` Schreibrechte geben.

Standardmäßig scannt die Taste mit **200 dpi in Graustufen**, hebt den Papierhintergrund auf Weiß und speichert JPEG mit Qualität 75. Das ergibt
rund 0,2 bis 0,3 MB pro Textseite statt etwa 3 MB bei 300 dpi in Farbe.

| Einstellung (`/etc/default/iriscan-escl`) | Option | Bedeutung |
|---|---|---|
| `ESCL_PDF_DIR` | `--pdf-dir` | Zielordner der fertigen PDFs; schaltet den Tastenscan ein |
| `ESCL_PAGE_DIR` | `--page-dir` | Zwischenablage der JPEG-Seiten (lokal auf dem Pi, nicht auf dem NAS) |
| `ESCL_DOC_TIMEOUT` | `--doc-timeout` | Sekunden ohne neue Seite, bis das PDF gebaut wird (90) |
| `ESCL_BUTTON_DPI` | `--button-dpi` | Auflösung 100/150/200/300 (200) |
| `ESCL_BUTTON_COLOR=1` | `--button-color` | Farbe statt Graustufen |
| `ESCL_BUTTON_WHITEN=0` | `--no-whiten` | Papierhintergrund nicht auf Weiß ziehen |
| `ESCL_BUTTON_QUALITY` | `--button-quality` | JPEG-Qualität 1–95 (75) |
| `ESCL_PORT` | `--port` | Port des eSCL-Servers (8095) |

Nach einer Änderung: `sudo systemctl restart iriscan-escl`. Bei hochkant eingelegten Schreiben erkennt Paperless die Seitenlage von selbst; für quer
bedruckte Blätter ist in `install/paperless/docker-compose.yml` die Drehschwelle der OCR auf 4 gesenkt.

## Am Mac benutzen (eSCL)

1. Blatt in den Scanner legen (Einzug, bis er es greift).
2. „Bildaufnahme" öffnen (oder Systemeinstellungen → Drucker & Scanner → Scanner hinzufügen), **„IRIScan Express 4 (\<Pi-Name\>)"** wählen, „Scannen".

Prüfen ohne GUI:

```bash
dns-sd -B _uscan._tcp local                              # der Scanner muss erscheinen
curl http://<pi-name>.local:8095/eSCL/ScannerStatus      # AdfState: ScannerAdfLoaded / ScannerAdfEmpty
```

eSCL-Aufträge verwenden die vom Client gewählten Einstellungen (Auflösung, Farbe, Format), das Weißen gilt nur für den Tastenscan.

## Kommandozeile am Pi (ohne Mac)

```bash
sudo systemctl stop iriscan-escl                 # der Dienst darf den Scanner nicht gleichzeitig nutzen
python3 /opt/iriscan/scan_cli.py seite.jpg       # 300 dpi Farbe
python3 /opt/iriscan/scan_cli.py seite.pdf --dpi 200 --gray
sudo systemctl start iriscan-escl
```

## Fehlersuche

| Symptom | Ursache / Abhilfe |
|---|---|
| Taste ohne Reaktion, im Protokoll `Access denied` | Die udev-Regel gilt erst für neu erkannte Geräte: Scanner einmal neu stecken (der Installer löst die Erkennung bei bereits angesteckten Geräten aus) |
| `Resource busy` im Protokoll | `usb-storage` belegt den Scanner: `sudo systemctl restart iriscan-escl` oder Scanner neu stecken |
| Scanner erscheint am Mac nicht | `systemctl status iriscan-escl`, `avahi-daemon` aktiv? Mac und Pi im selben Netz (mDNS)? |
| Auftrag wird mit 409 abgelehnt | Kein Blatt erkannt: Blatt bis zum Anschlag einlegen |
| Scanner blinkt rot | Es lag kein Blatt, als der Scanner angesteckt wurde oder beim Scan-Start: Blatt einlegen; bleibt es, Scanner neu stecken |
| `Overflow`/`Timeout` nach Abbruch | wird beim nächsten Verbinden automatisch behoben (Entleeren, Bulk-Only-Reset, USB-Reset) |
| PDF landet nicht im Zielordner | Schreibrechte von `iriscan` auf den Ordner prüfen; die JPEGs bleiben liegen und der Dienst versucht es erneut |
| Protokoll ansehen | `journalctl -u iriscan-escl -f` |

## Deinstallieren

```bash
sudo ./install/install.sh --uninstall
```

entfernt Dienst, Programme, udev-Regel, Bonjour-Datei, Konfiguration und den Benutzer `iriscan`. Die Pakete bleiben installiert. Paperless-ngx
wird mit `cd /srv/paperless && sudo docker-compose down` angehalten; die Daten liegen in `/srv/paperless` und in den Docker-Volumes.

## Aufbau des Repos

| Pfad | Inhalt |
|---|---|
| `src/iriscan.py` | Treiberbibliothek (pyusb): Verbindung mit Wiederherstellung, Blattsensor, Taste, Scan-Schleife |
| `src/escl_server.py` | eSCL-Server, Tastenscan mit mehrseitigem PDF, Bildaufbereitung (Pillow), Avahi-Datei |
| `src/scan_cli.py` | Einzelscan auf der Kommandozeile |
| `install/` | `install.sh`, udev-Regel, systemd-Dienst, `unbind-storage.sh` |
| `install/paperless/` | Compose-Datei und Einrichtungsskript für Paperless-ngx |
| `docs/PROTOKOLL.md` | das abgeleitete USB-Protokoll des Scanners (Befehle, Taste, Kalibrierung) |
| `docs/PAPERLESS.md` | Paperless-ngx als Archiv mit OCR: Einrichtung, Praxistest, Stolpersteine |
| `docs/ANALYSE.md` | wie das Protokoll ermittelt wurde (Mitschnitt, Ghidra), Irrtümer und offene Punkte |
| `docs/DRUCKERBETRIEB.md` | optional: Betrieb auf einem Pi, auf dem auch Klipper/Moonraker läuft (Druckerschutz) |
| `tools/` | Parser für USBPcap-Mitschnitte, Ghidra-Skripte, `read_calib.py` |

## Hinweise zu Recht und Herkunft

Das Protokoll wurde zur Herstellung der Interoperabilität aus eigenen USB-Mitschnitten und der Analyse der Treiberdateien auf dem eigenen
Rechner abgeleitet. Das Repo enthält **keine** Treiberdateien, Dekompilate oder Mitschnitte (siehe `.gitignore`); `docs/ANALYSE.md`
beschreibt, wie man sie selbst erzeugt. „IRIS", „IRIScan" und „Canon" sind Marken ihrer Inhaber. Es gibt keine Gewähr.
