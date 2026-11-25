# USB-Protokoll des IRIScan Express 4

Abgeleitet aus USBPcap-Mitschnitten der Windows-Software (TWAIN-Treiber 6.20) und dem dekompilierten Treiber
(`IRIScanExpress4.dll`, `NvUSBScan.dll`, `SCANSERVICE.exe`). Zuverlässig ist, was `src/iriscan.py` tatsächlich tut und was in
Dutzenden Scans funktioniert hat. Alles andere ist als Vermutung markiert.

## 1. Gerät

- USB `0a38:0161`, Hersteller-String „IRIS", Produkt „IRIScanExpress4", Firmware-Revision 0.11 (INQUIRY).
- Ein Interface der Klasse Massenspeicher (08) mit Bulk-Only-Transport, Endpunkte **IN 0x81** und **OUT 0x02**. Es gibt keinen Interrupt-Endpunkt.
- Der Scanner meldet sich als Laufwerk **ohne Medium**: `TEST UNIT READY` liefert immer `NOT READY`, REQUEST SENSE ASC 0x3A. Das ist normal
  und auch unter Windows so (kein Bereitschaftssignal).
- Der Kernel-Treiber `usb-storage` muss vom Interface abgekoppelt werden (udev-Regel).

## 2. Befehlsverpackung

Normale SCSI-Befehle (INQUIRY, TEST UNIT READY, REQUEST SENSE) laufen unverändert als CBW/Daten/CSW. Alles Scanner-spezifische läuft
über **Vendor-Wrapper** mit 16-Byte-CDB:

| Wrapper | Bedeutung |
|---|---|
| `c5 07 … 00 0a 02 03 …` | **SCSI-Befehl senden**: 10 Byte Daten (Schreibvorgang) enthalten das eigentliche SCSI-CDB |
| `c5 07 … 00 59 02 03 …` | **SET WINDOW**: 89 Byte (10 Byte CDB `24 …` + 79 Byte Fenster) |
| `c5 07 … 00 <n> 02 <idx> <typ> …` | **Antwort lesen**: n Byte; idx 1 oder 2; typ 0 = Datenbyte(s), 1 = 4-Byte-Befehlsstatus, 2 = 24-Byte-Information |
| `c5 07 … 00 10 ff <k> 00 …` | **Statusabfrage** (16 Byte), k = 3 bis 6 – im Hintergrund von Windows ständig gestellt |
| `c3 07 <Adresse 4 B> <Länge 4 B> 00…` | **Bilddaten lesen** aus dem Gerätespeicher, Adresse und Länge big endian |

Nach jedem gesendeten Befehl liest der Treiber den Befehlsstatus (Typ 1, Index 1 und 2; Antwort `10 00 00 00` und `00 00 00 00`).

## 3. Befehle

| Befehl (10 Byte) | Bedeutung |
|---|---|
| `08 00 00 00 02 00 …` | **Blattsensor**: READ(6), Datentyp 0. Antwort Typ 0, Index 2: Bit 0 = Blatt erkannt (sonst Fehler 0x69 „kein Papier" im Treiber) |
| `24 …` (89 Byte) | SET WINDOW: 300 dpi, Ursprung 0/0, Breite 10 368 und Länge 17 280 (Einheiten 1/1200 Zoll), Modus 5 (RGB), 8 Bit |
| `16 00 …` | RESERVE |
| `1b 00 00 00 00 80 00 00 00 00` | SCAN |
| `28 00 00 00 0a 0d 1f ea e0 00` | READ(10) „nächsten Bildblock bereitstellen" |
| `17 00 …` | RELEASE (Auftrag beenden) |

Das Fenster aus dem Mitschnitt (byteidentisch) steht in `src/iriscan.py` (`WINDOW_300`): X-/Y-Auflösung an den Bytes 20–23, Breite 32–35, Länge
36–39, Modus Byte 43 (5 = RGB), Tiefe Byte 44 (8).

## 4. Ablauf eines Scans

```
Handshake:  INQUIRY (36 Byte, "IRIS … IRIScanExpress4"), TEST UNIT READY, REQUEST SENSE, Statusabfragen
Blattsensor
SET WINDOW → RESERVE → SCAN
Schleife je Block:
    READ(10) senden
    Information abfragen (24 Byte, Typ 2, Index 1 und 2) bis Status = 1 (Block fertig) oder 3 (Seitenende)
    Block lesen: c3-Lesevorgänge je 64 KB ab der gemeldeten Adresse, Adresse +0x10000, letzter Lesevorgang mit dem Rest
    Befehlsstatus lesen
bei Status 3: RELEASE
```

**Information (24 Byte, sechs 32-Bit-Werte little endian)**

| Wert | Bedeutung |
|---|---|
| 0 | Status: 0 noch nicht fertig · 1 Block fertig · 2 Fehler · 3 **Seitenende (EOP)** |
| 1, 2 | 1, 0 (Bedeutung unbekannt) |
| 3 | Breite in Byte (2592) |
| 4 | Höhe in Farbzeilen (240, letzter Block weniger) |
| 5 | **Adresse** des Blocks im Gerätespeicher |

- Ein Block hat 240 Farbzeilen zu 2592 Byte (622 080 Byte) = 80 RGB-Zeilen. Bei A4 sind das 45 bis 47 Blöcke, ca. 27,5 bis 28,5 MB; ein Scan dauert etwa 8 bis 9 Sekunden.
- Die Adressen der Blöcke liegen aufeinander (Schritt 622 080); der Speicher ist ein Ring (im Mitschnitt Rücksprung nach 38 Blöcken, ca. 23,6 MB).
  Das Gerät speichert nie das ganze Blatt: Der Host muss die Blöcke laufend abholen.
- **Nicht** nach festen Adressen aus einem Mitschnitt lesen und nicht nach festen Zeitabläufen: Erst auf Status 1 warten, dann lesen. Sonst
  liest man Reste des vorigen Scans.

## 5. Bildformat

Jede Rohzeile hat **7776 Byte = R (2592) | G (2592) | B (2592)** (ebenenweise je Zeile, nicht verschachtelt). 2592 Pixel bei 300 dpi
sind 8,64 Zoll, breiter als A4 (2480); der Rand ist schwarz und wird abgeschnitten. Die Zeilenzahl hängt von der Blattlänge ab (A4 ca. 3660 bis 3740).

## 6. Fehlerbehandlung

- Ein abgebrochener Lauf lässt eine unbeantwortete Antwort im Scanner zurück. Der nächste Befehl liest dann die alte Antwort, alles läuft versetzt,
  Folge: `Overflow` oder Timeouts. Abhilfe in `IriScanner.connect()`: Reste entleeren → Bulk-Only-Reset (Klassenanfrage `0xFF`, Clear-Halt auf
  beiden Endpunkten) → USB-Reset.
- `set_configuration` nur aufrufen, wenn die Konfiguration nicht schon aktiv ist (sonst meldet der xHCI-Treiber
  „Trying to add endpoint 0x81 without dropping it").
- Der Scanner blinkt rot, wenn beim Scan-Start kein Blatt erkannt wurde.

## 7. Was der Windows-Treiber sonst noch tut (nicht nötig)

Die rund 5000 Transaktionen vor dem Fenster im Mitschnitt sind Hintergrundbetrieb der Windows-Software: Tastenabfragen
(READ(10) Typ 0xA1), Einstellungsspeicher lesen (Typ 0x69, 128 Byte), Lampenstatus (Typ 0xA0), INQUIRY (165 Byte), Statusabfragen, dazu
einmalig WRITE(10) 0x95/0x96/0x83. Laut dem SANE-Avision-Backend (`avision.h`) sind das 0x95 = Zeilen am Ende anhängen/abschneiden
(„attach/truncate tail", Wert 120), 0x96 = am Anfang (head) und 0x83 = 3×3-Farbmatrix. Ein Scan funktioniert ohne all das (getestet). Die Daten des Writes 0x83 im Mitschnitt sind die Einheitsmatrix (keine Farbkorrektur).

## 7a. Taste und LED

- Der Scanner hat eine Taste (INQUIRY-Antwort, 165 Byte: Byte 50 hat Bit 0x40, Byte 92 = 1). Der Host muss sie **abfragen** (kein Interrupt).
- Abfrage: READ(10) `28 00 a1 00 0a 0d 00 00 10 00` (Datentyp 0xA1, 16 Byte), Antwort Typ 0, Index 2.
- Ein Druck erscheint **genau einmal** im Antwortpaket, beim nächsten Lesen ist wieder alles null. Auswertung wie im Windows-Treiber: Byte 0 Bit 7 = gedrückt,
  Byte 1 = Funktionsnummer (2 oder 3), Byte 6 = Tastenindex. Die Abfrage mit mindestens 5 Hz fängt jeden Druck (der Dienst fragt alle 0,2 s ab).
- `SetLEDNumber` des Treibers (WRITE(10) Datentyp 0xA4, 8 Byte, erstes Byte = Nummer) wird vom Scanner angenommen, hatte aber bei den Nummern
  0 bis 8, 16 und 255 **keine sichtbare Wirkung**: Die Taste blieb blau. Die Farbe bestimmt die Firmware: blau im Ruhezustand, rot blinkend
  bei Fehlern oder wenn beim Scan-Start kein Blatt erkannt wurde.
- Lampenbefehle (Datentyp 0xA0) betreffen die Scanlampe, nicht die Tastenfarbe.
- **Warum die LED-Nummer nichts bewirkt:** Das SANE-Avision-Backend (`avision.c`) beschreibt dasselbe 16-Byte-Paket: Byte 0 = Flag 0x80 (Druck) und
  Anzahl der Tasten, Byte 1 bis 5 = gedrückte Tasten (1-basiert), **Byte 6 = die 7-Segment-Anzeige „der AV220 und Verwandten"**, Byte 7 bis 15 reserviert.
  „LED-Nummer" ist also die Ziffer einer Siebensegment-Anzeige, die der Express 4 nicht hat (er hat nur die Taste mit der Firmware-Farbe). Weder der
  Windows-Treiber (einzige LED-Funktion `SetLEDNumber`) noch das SANE-Backend kennt einen Befehl für die Tastenfarbe; die TWAIN-Fähigkeit
  `CAP_INDICATORS` betrifft nur die Fortschrittsanzeige am Bildschirm. In den INI-Dateien des Treiberpakets gibt es keine LED-Einstellung.
- **Bit 6 von Byte 0 = langer Druck** (gemessen, 3× kurz und 3× lang: kurz `81 03 00 00 00 00 01 …`, lang `c1 03 00 00 00 00 01 …`). Beim ersten Versuch mit etwa
  einer Sekunde Druck kam dreimal lang und einmal kurz, die Grenze liegt also etwa bei einer Sekunde. Das SANE-Backend vermutete das nur („bit 6 is long/short press?“).
  Der Dienst nutzt den langen Druck, um ein offenes Mehrseitendokument zu beenden.

## 7b. Kalibrierung / Weißabgleich

- Der Treiber kennt eine Host-Kalibrierung (`DoCalibration`: Kalibrierformat lesen mit Datentyp 0x60, Referenzzeilen 0x61/0x62, Korrekturtabelle
  senden mit 0x82). Im Mitschnitt läuft sie **nicht**.
- Gemessen (`tools/read_calib.py`, READ(10) Datentyp 0x60, 32 Byte): `0a 20 01 08 03 01 00 00 00 00 be 00 be 00 be 00 ...`
  = 2592 Pixel je Zeile, 1 Byte je Kanal, 8 Zeilen, **Flag 3 = "braucht keine Kalibrierung"** (der Scanner kalibriert selbst in der Firmware),
  Gain 0, **Shading-Ziel je Kanal 0x00BE = 190**. Weiß wird also auf etwa 190 von 255 abgebildet: Das ist das Papiergrau der Rohdaten.
- Weißabgleich nach dem Scan in Software (`whiten()` in `escl_server.py`) hebt den Hintergrund auf 255; die Treiber-Software hat dafür ebenfalls
  `AutoLevel` (Standard aus). Ob sich das Shading-Ziel in der Hardware ändern lässt (0x82-Tabelle senden), ist nicht erprobt.

## 8. Offene Punkte

- Wirkung der Writes 0x95/0x96 (je 120 Zeilen am Anfang/Ende abschneiden?), 0x83 (Farbmatrix) und von „Send Gamma": Bildqualität ohne sie gut, nicht verglichen.
- Weitere Auflösungen als 300 dpi in Hardware (der Treiber nennt 300 × 900 dpi): Fensterwerte für andere Auflösungen sind nicht erprobt.
- Papierformate und Teilbereiche in Hardware.
- Mehrfacheinzug, Schieflage und Abbruch per Taste kennt der Windows-Treiber; hier nicht umgesetzt.
- Shading-Ziel (190 von 255) in der Hardware anheben: nicht erprobt, das Weißen übernimmt die Software.
