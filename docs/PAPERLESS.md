# Paperless-ngx am Scanner-Pi

Der Scandienst legt fertige PDFs in einen Ordner. Paperless-ngx (Docker) überwacht diesen Ordner, macht OCR auf Deutsch und Englisch,
archiviert das Dokument und löscht die PDF aus dem Eingang. Gemessen auf einem Raspberry Pi 5 (16 GB, NVMe-SSD, Debian 13, 64 Bit).

```
Taste am Scanner ──► iriscan-escl (systemd) ──PDF──► /srv/paperless/consume ──► Paperless-ngx (Docker) ──► Archiv + Volltextsuche
```

## Einrichtung

1. Scandienst installieren, Ausgabeordner = Eingang von Paperless:
   `sudo ./install/install.sh --pdf-dir /srv/paperless/consume`
2. Docker: `sudo apt-get install -y docker.io docker-compose`
3. Paperless: `sudo sh install/paperless/setup.sh` – legt `/srv/paperless/{data,media,export,consume}` an (Besitzer `iriscan`),
   kopiert `docker-compose.yml`, erzeugt `/srv/paperless/.env` mit zufälligem Datenbankpasswort und Schlüssel (nur root lesbar)
   und startet PostgreSQL 17, Redis 8 und Paperless.
4. Administrator anlegen (einmalig): `cd /srv/paperless && sudo docker-compose exec webserver python3 manage.py createsuperuser`
5. Weboberfläche: `http://<pi>:8000`

Der Container läuft mit `USERMAP_UID/GID` des Benutzers `iriscan`, damit er PDFs im Eingang lesen und löschen darf.
OCR-Sprache `deu+eng`, Zeitzone Europe/Berlin, zwei Arbeitsprozesse mit je zwei Threads. Die Drehschwelle der OCR (`PAPERLESS_OCR_ROTATE_PAGES_THRESHOLD`) ist auf 4
gesenkt (Standard 12), damit quer bedruckte Blätter gedreht werden.

## Ergebnis des Praxistests

**16.11.2026, Erstversuch (300 dpi, Farbe, JPEG 90):**


| Prüfpunkt | Ergebnis |
|---|---|
| Taste kurz, 11 Blätter A4 nacheinander | je 45 Blöcke ≈ 27,5 MB, ca. 8 s Scan pro Blatt, alle Seiten vollständig |
| Taste lang | Dokument sofort beendet, PDF mit 11 Seiten (36 MB), JPEGs gelöscht |
| Übernahme durch Paperless | automatisch, OCR 200 s für 11 Seiten (300 dpi), Ausgabe PDF/A-2b, Archivgröße −53 % |
| Seitenausrichtung | automatisch erkannt |
| Eingangsordner | nach der Übernahme leer, Zwischenordner `/var/lib/iriscan/inbox` leer |

**Mit den neuen Standardwerten (200 dpi, Graustufen, Hintergrund weiß, JPEG 75):**

| Prüfpunkt | Ergebnis |
|---|---|
| Bildaufbereitung auf dem Pi 5 | 0,32 s je Seite |
| Seitengröße | 323 KB als JPEG, PDF 324 KB (vorher etwa 3 MB je Seite) |
| Übernahme in Paperless | automatisch, 13,7 s für eine Seite |
| Quer bedrucktes Blatt (Tabelle) | Erkennungssicherheit der Drehung 9,45, mit Schwelle 12 nicht gedreht, mit Schwelle 4 gedreht |

## Stolpersteine

- **`Access denied` am Scanner nach dem Installieren:** Die udev-Regel gilt nur für neu erkannte Geräte. War der Scanner schon angesteckt,
  blieben die Rechte `0664 root`. Der Installer löst jetzt `udevadm trigger` aus; sonst Scanner einmal umstecken.
- `/home/<benutzer>` ist für andere Benutzer gesperrt: Installationsdateien nach `/tmp` kopieren, wenn ein anderer Benutzer `sudo` ausführt.
- `docker-compose` liest `/srv/paperless/.env` nur als root; ohne `sudo` funktionieren nur `docker ps` und `docker logs <container>`.
- Das Dokumentdatum übernimmt Paperless aus dem erkannten Text, nicht aus dem Scanzeitpunkt.
- Nach einer Änderung der OCR-Einstellungen wird ein vorhandenes Dokument neu verarbeitet mit
  `docker exec paperless-webserver-1 python3 manage.py shell -c "from documents.tasks import update_document_content_maybe_archive_file as t; t.delay(document_id=<ID>)"`
  (`document_archiver --overwrite` hat im Test nichts verändert).

## Dokument löschen

In der Weboberfläche das Dokument löschen (landet im Papierkorb) und danach im **Papierkorb** endgültig löschen. Erst dann werden Original,
Archiv-PDF, Vorschau und Suchindex-Eintrag entfernt; sonst räumt Paperless den Papierkorb nach 30 Tagen auf. Solange ein Dokument im Papierkorb liegt,
wird dieselbe Datei beim erneuten Import als Duplikat abgelehnt.

## Ausblick

NAS als Archivziel (`data`/`media` verlagern), lokale KI (Ollama auf stärkerem Rechner, z. B. paperless-ai) und Abfragen per MCP.
Beides ist nicht umgesetzt.
