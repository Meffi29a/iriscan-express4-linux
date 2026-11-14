# Wie das Protokoll ermittelt wurde

## Vorgehen

1. **Mitschnitt unter Windows** (mit installiertem Originaltreiber): Wireshark mit USBPcap, nur das Scanner-Gerät aufzeichnen. Wichtig:
   Puffergröße 64, Snapshot-Länge 65535 (größer wird nicht angenommen). USBPcap kürzt dann jedes 64-KB-Paket um 28 Byte (Pseudo-Header), das
   Bild ist aber vollständig. Mit einem Filter auf andere Geräte (Maus, Tastatur, …) aufpassen: Im Mitschnitt kamen 30-Byte-Berichte vom
   Endpunkt 0x81 – sie stammten von einem **anderen** USB-Gerät am selben Bus.
2. **Transaktionen herauslösen:** `tools/pcaptx.py` liest `.pcapng` (USBPcap) und liefert Bulk-Transaktionen (CBW, Daten, CSW). Beispiel:

   ```python
   from pcaptx import transactions
   tx = transactions("mitschnitt.pcapng")
   for t in tx[:20]:
       print(t["cdb"].hex(), t["dlen"], t["dir"], t["out"][:12].hex(), t["in"][:12].hex())
   ```
3. **Treiber dekompilieren** (Ghidra 12, headless, JDK 21). Aus dem Windows-Installationspaket die CAB-Dateien mit `unshield` entpacken, dann:

   ```bash
   analyzeHeadless <projektordner> proj -import IRIScanExpress4.dll \
       -scriptPath tools/ghidra -postScript DecompileAll.java out.c -deleteProject
   ```

   `DecompileAt.java` legt an angegebenen Adressen Funktionen an (z. B. Thread-Einstiege) und dekompiliert sie, `DumpVtables.java` listet die
   virtuellen Funktionstabellen. Auf Apple-Silicon-Macs fehlt dem Ghidra-Release der native Decompiler; er lässt sich aus dem Quellbaum
   (`make ghidra_opt` im Verzeichnis `Ghidra/Features/Decompiler/src/decompile/cpp`) bauen.
4. **Befehle den Funktionen zuordnen:** Der Treiber schreibt viele Logzeilen (`=> StartScan`, `<= ReadScanEx2 ret = …`). Über diese Zeichenketten
   lassen sich Funktionen benennen.

## Wichtige Funktionen (IRIScanExpress4.dll 6.20, Windows)

| Adresse | Funktion |
|---|---|
| 0x1000d140 / 0x10012b00 | `StartScan` / `StartJob` (überwiegend Host-Speicherverwaltung, startet die Threads) |
| 0x10017f10 | IO-Thread: SET WINDOW, Gamma, RESERVE, SCAN, Leseschleife |
| 0x1001c6d0 | `CAsicIO::DoImage` – das Bildblock-Protokoll |
| 0x1001d600 | `CAsicIO::InitializeDevice` (Verbinden, VID/PID, INQUIRY) |
| 0x1001dc50 | Datenbyte lesen (Blattsensor) |
| 0x10016650 | Lesen aus der internen Pipe (FIFO zwischen IO-Thread und Anwendung) |

## Irrtümer auf dem Weg (damit sie niemand wiederholt)

- **„Der Zeiger im 30-Byte-Bericht ist die Bildposition."** Falsch: Die Berichte kamen von einem fremden USB-Gerät.
- **„Der Scanner schreibt beim nächsten Scan an einer weiter hinten liegenden Stelle weiter."** Falsch: Jeder Scan beginnt wieder bei
  derselben Adresse (0x462240). Die alten Daten in früheren Versuchen stammten daher, dass Blöcke gelesen wurden, **bevor** der Scanner sie
  geschrieben hatte (Wiedergabe nach festem Zeitablauf statt Warten auf Status 1).
- **„NOT READY bei TEST UNIT READY heißt: nicht bereit."** Falsch: Immer so (Massenspeicher ohne Medium).
- **„Das Vorspiel (5000 Transaktionen) ist nötig."** Falsch: Es ist Hintergrundbetrieb der Windows-Software.
- **„Die Farbebenen liegen pro Pixel verschachtelt."** Falsch: pro Zeile R-, G- und B-Ebene hintereinander (7776 Byte je Zeile).
- Ein Scan mit abgeändertem Fenster (Modus 2 = Grau) liefert weiter RGB-Daten: Graustufen entstehen per Software.
