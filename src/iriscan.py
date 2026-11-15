"""
IRIScan Express 4 - Treiberbibliothek fuer Linux (pyusb), abgeleitet aus dem Windows-Treiber und den USB-Mitschnitten.

Ablauf eines Scans (siehe ABLAUF_TREIBER.md):
  Handshake -> Blattsensor -> SET WINDOW -> RESERVE -> SCAN -> je Block: READ(10), auf Info-Status 1 warten,
  Block ab der gemeldeten Adresse lesen -> bei Info-Status 3 (Seitenende) RELEASE.

Verwendung:
    sc = IriScanner()
    with sc.session():            # oeffnen, Reste entleeren, Handshake; am Ende Schnittstelle freigeben
        if sc.paper_present():
            raw = sc.scan()       # bytes: Zeilen zu 7776 Byte = R(2592) | G(2592) | B(2592)
"""
import logging
import struct
import time
from contextlib import contextmanager

import usb.core
import usb.util

log = logging.getLogger("iriscan")

VID, PID = 0x0A38, 0x0161
OUT_EP, IN_EP = 0x02, 0x81
LINE_BYTES = 7776          # R, G und B je 2592 Byte
PLANE_PIXELS = 2592

# SET WINDOW, 300 dpi, RGB 8 Bit, Breite 10368 / Laenge 17280 (Einheiten 1/1200 Zoll), byteidentisch zum Windows-Mitschnitt
WINDOW_300 = bytes.fromhex(
    "24000000000000004f0000000000000000470000012c012c000000000000"
    "00000000288000004380808080050800000300000000000000000000ff1d"
    "e0ff001e6010e01000006400640064800000000b000000000000000000"
)
assert len(WINDOW_300) == 89
WRAP_WRITE10 = bytes.fromhex("c507000000000000000a020300000000")
WRAP_WINDOW = bytes.fromhex("c5070000000000000059020300000000")
CMD_PAPER = bytes.fromhex("08000000020000000000")      # READ(6) Typ 0: Statusbyte, Bit 0 = Blatt erkannt
CMD_BUTTON = bytes.fromhex("2800a1000a0d00001000")      # READ(10) Typ 0xA1: Tastenstatus, 16 Byte
CMD_RESERVE = bytes.fromhex("16000000000000000000")
CMD_SCAN = bytes.fromhex("1b000000008000000000")
CMD_READ = bytes.fromhex("280000000a0d1feae000")
CMD_RELEASE = bytes.fromhex("17000000000000000000")

FIRST_BLOCK_TIMEOUT_S = 180
BLOCK_TIMEOUT_S = 60
POLL_PAUSE_S = 0.02
MAX_BLOCKS = 400


class ScannerError(Exception):
    pass


class NoPaper(ScannerError):
    pass


class IriScanner:
    def __init__(self):
        self.dev = None
        self._tag = 0x6000
        self.serial = None

    # ---- Grundfunktionen -------------------------------------------------------------------------------
    def _next_tag(self):
        self._tag += 1
        return self._tag

    def _bot(self, cdb, dlen, direction, payload=None, timeout_ms=3000):
        flags = 0x80 if direction == "in" else 0x00
        cbw = struct.pack("<IIIBBB", 0x43425355, self._next_tag(), dlen, flags, 0, 16) + cdb.ljust(16, b"\0")
        self.dev.write(OUT_EP, cbw, timeout=timeout_ms)
        data = b""
        if dlen and direction == "out":
            self.dev.write(OUT_EP, payload, timeout=5000)
        elif dlen and direction == "in":
            data = bytes(self.dev.read(IN_EP, dlen, timeout=timeout_ms))
        csw = bytes(self.dev.read(IN_EP, 13, timeout=5000))
        if len(csw) != 13 or csw[:4] != b"USBS":
            raise ScannerError(f"ungueltige CSW: {csw.hex()}")
        return data, csw[12]

    def _vendor_read(self, length, b10, b11, b12):
        cdb = bytes.fromhex("c507000000000000") + bytes([0, length, b10, b11, b12, 0, 0, 0])
        data, st = self._bot(cdb, length, "in")
        if st != 0 or len(data) != length:
            raise ScannerError(f"Lesen {cdb.hex()} fehlgeschlagen: status={st} len={len(data)}")
        return data

    def _poll_status(self):
        for n in (4, 6, 4, 3, 3, 5):
            self._vendor_read(16, 0xFF, n, 0)

    def _cmd_status(self):
        return self._vendor_read(4, 0x02, 0x01, 0x01), self._vendor_read(4, 0x02, 0x02, 0x01)

    def _send_cmd10(self, payload, what):
        _, st = self._bot(WRAP_WRITE10, 10, "out", payload)
        if st != 0:
            raise ScannerError(f"{what}: CSW status {st}")
        self._poll_status()
        a, b = self._cmd_status()
        log.debug("%s gesendet, Befehlsstatus %s / %s", what, a.hex(), b.hex())

    def _read_info(self):
        i1 = self._vendor_read(24, 0x02, 0x01, 0x02)
        i2 = self._vendor_read(24, 0x02, 0x02, 0x02)
        return struct.unpack("<6I", i1), struct.unpack("<6I", i2)

    # ---- Verbindung mit Wiederherstellung -------------------------------------------------------------------
    def _drain(self, timeout_ms=300):
        n = 0
        for _ in range(100):
            try:
                n += len(bytes(self.dev.read(IN_EP, 65536, timeout=timeout_ms)))
            except usb.core.USBError:
                break
        return n

    def _bot_reset(self):
        try:
            self.dev.ctrl_transfer(0x21, 0xFF, 0, 0, None, timeout=2000)
        except usb.core.USBError as e:
            log.warning("BOT-Reset: %s", e)
        for ep in (IN_EP, OUT_EP):
            try:
                self.dev.clear_halt(ep)
            except usb.core.USBError:
                pass
        time.sleep(0.2)

    def _open(self):
        dev = usb.core.find(idVendor=VID, idProduct=PID)
        if dev is None:
            raise ScannerError("Scanner nicht gefunden (0A38:0161)")
        try:
            if dev.get_active_configuration().bConfigurationValue != 1:
                dev.set_configuration(1)
        except usb.core.USBError:
            dev.set_configuration(1)
        usb.util.claim_interface(dev, 0)
        self.dev = dev
        try:
            self.serial = dev.serial_number
        except Exception:
            pass

    def _handshake(self):
        data, st = self._bot(bytes.fromhex("120000002400"), 36, "in")
        ident = data[8:36].decode("ascii", "replace").strip()
        if st != 0 or "IRIS" not in ident:
            raise ScannerError(f"Identitaet nicht bestaetigt: {ident!r}")
        # TEST UNIT READY meldet immer NOT READY / kein Medium (Massenspeicher-Maske), das ist normal.
        self._bot(bytes.fromhex("000000000000"), 0, "in")
        self._bot(bytes.fromhex("030000001200"), 18, "in")
        self._poll_status()
        log.info("Verbunden: %s", ident)

    def connect(self):
        self._open()
        for stufe in ("normal", "bot-reset", "usb-reset"):
            try:
                if stufe == "bot-reset":
                    log.warning("Wiederherstellung 1: Entleeren und Bulk-Only-Reset")
                    self._bot_reset()
                elif stufe == "usb-reset":
                    log.warning("Wiederherstellung 2: USB-Reset")
                    try:
                        usb.util.release_interface(self.dev, 0)
                    except Exception:
                        pass
                    self.dev.reset()
                    usb.util.dispose_resources(self.dev)
                    time.sleep(3)
                    self._open()
                    self._bot_reset()
                rest = self._drain()
                if rest:
                    log.info("Reste entleert: %d Byte", rest)
                self._handshake()
                return
            except (usb.core.USBError, ScannerError) as e:
                log.warning("Handshake fehlgeschlagen (%s): %s", stufe, e)
        raise ScannerError("Scanner antwortet nicht - bitte einmal abziehen und wieder einstecken")

    def ensure_connected(self):
        """Verbindung nur aufbauen, wenn noch keine besteht (der Dienst haelt sie offen, z. B. fuer die Tastenabfrage)."""
        if self.dev is None:
            self.connect()

    def close(self):
        if self.dev is not None:
            try:
                usb.util.release_interface(self.dev, 0)
                usb.util.dispose_resources(self.dev)
            except Exception:
                pass
            self.dev = None

    @contextmanager
    def session(self):
        self.connect()
        try:
            yield self
        finally:
            self.close()

    # ---- Scan ------------------------------------------------------------------------------------------------
    def paper_present(self):
        """Blattsensor wie im Treiber (StartJob): READ(6) Typ 0, Antwort Index 2, Bit 0 = Blatt erkannt."""
        _, st = self._bot(WRAP_WRITE10, 10, "out", CMD_PAPER)
        if st != 0:
            raise ScannerError(f"Blattabfrage: CSW status {st}")
        self._vendor_read(2, 0x02, 0x01, 0x00)
        flag = self._vendor_read(2, 0x02, 0x02, 0x00)
        self._cmd_status()
        return bool(flag[0] & 1)

    def button_status(self):
        """Tastenstatus lesen (wie GetButtonStatus im Windows-Treiber): 16 Byte, alle Null = keine Taste gedrueckt."""
        _, st = self._bot(WRAP_WRITE10, 10, "out", CMD_BUTTON)
        if st != 0:
            raise ScannerError(f"Tastenabfrage: CSW status {st}")
        self._vendor_read(16, 0x02, 0x01, 0x00)
        data = self._vendor_read(16, 0x02, 0x02, 0x00)
        self._cmd_status()
        return data

    def write_data(self, dtc, data, dtq=0):
        """WRITE(10) mit Datentyp-Code dtc und Datenbytes (wie IoObject::WriteData des Windows-Treibers):
        2a 00 <dtc> 00 <dtq 2 Byte> <Laenge 3 Byte> 00, danach die Daten; alles zusammen als ein Schreibvorgang."""
        cdb = bytes([0x2A, 0x00, dtc, 0x00]) + dtq.to_bytes(2, "big") + len(data).to_bytes(3, "big") + b"\x00"
        payload = cdb + bytes(data)
        wrap = bytes.fromhex("c507000000000000") + bytes([0, len(payload)]) + bytes.fromhex("020300000000")
        _, st = self._bot(wrap, len(payload), "out", payload)
        if st != 0:
            raise ScannerError(f"WRITE Typ {dtc:#04x}: CSW status {st}")
        self._poll_status()
        self._cmd_status()

    def set_led(self, n):
        """SetLEDNumber des Windows-Treibers: WRITE Typ 0xA4, 8 Byte, erstes Byte = Nummer. Bedeutung der Nummern: siehe docs."""
        self.write_data(0xA4, bytes([n & 0xFF]) + bytes(7))

    @staticmethod
    def parse_button(data):
        """Tastenereignis aus den 16 Byte von button_status(): (gedrueckt, Funktionsnummer, Tastenindex, langer_Druck).
        Gemessen (3x kurz, 3x lang): kurzer Druck 81 03 00 00 00 00 01 ..., langer Druck c1 03 00 00 00 00 01 ... (Bit 6 = langer Druck).
        Ein Druck wird genau einmal gemeldet, danach ist alles wieder Null. Auswertung wie im Windows-Treiber: Bit 7 von Byte 0 = gedrueckt,
        Funktionsnummer (Byte 1) 2 oder 3, Byte 6 = Tastenindex. Die Grenze zwischen kurz und lang liegt bei etwa einer Sekunde."""
        pressed = bool(data[0] & 0x80) and data[1] in (2, 3)
        return pressed, data[1], data[6], bool(data[0] & 0x40)

    def _wait_for_block(self, timeout_s):
        t0 = time.time()
        while True:
            _, i2 = self._read_info()
            st = i2[0]
            if st == 1:
                return st, i2[3], i2[4], i2[5]
            if st == 3:
                return st, 0, 0, 0
            if st == 2:
                raise ScannerError(f"Scanner meldet Fehlerstatus 2 (Info {i2})")
            if time.time() - t0 > timeout_s:
                raise ScannerError(f"Timeout nach {timeout_s}s beim Warten auf einen Block (Status {st})")
            self._poll_status()
            time.sleep(POLL_PAUSE_S)

    def _read_block(self, addr, size, out):
        got = 0
        while got < size:
            n = min(65536, size - got)
            cdb = bytes.fromhex("c307") + struct.pack(">II", addr + got, n) + bytes(6)
            data, st = self._bot(cdb, n, "in", timeout_ms=5000)
            if st != 0 or len(data) != n:
                raise ScannerError(f"Bildlesen @{addr + got:#x}: status={st} len={len(data)} erwartet {n}")
            out += data
            got += n

    def scan(self, progress=None):
        """Ein Blatt scannen (300 dpi RGB). Gibt die Rohdaten zurueck: Zeilen zu 7776 Byte (R|G|B je 2592).
        progress(block_nr, bytes_gesamt) wird nach jedem Block aufgerufen."""
        if not self.paper_present():
            raise NoPaper("Kein Blatt im Einzug erkannt")
        _, st = self._bot(WRAP_WINDOW, len(WINDOW_300), "out", WINDOW_300)
        if st != 0:
            raise ScannerError("Fenster vom Scanner abgelehnt")
        self._poll_status()
        self._cmd_status()
        self._send_cmd10(CMD_RESERVE, "RESERVE")
        self._send_cmd10(CMD_SCAN, "SCAN")
        raw = bytearray()
        released = False
        try:
            for n in range(MAX_BLOCKS):
                self._send_cmd10(CMD_READ, f"READ Block {n + 1}")
                st, w, h, addr = self._wait_for_block(FIRST_BLOCK_TIMEOUT_S if n == 0 else BLOCK_TIMEOUT_S)
                if st == 3:
                    log.info("Seitenende nach %d Bloecken, %d Byte", n, len(raw))
                    break
                self._read_block(addr, w * h, raw)
                self._cmd_status()
                if progress:
                    progress(n + 1, len(raw))
            else:
                raise ScannerError(f"Kein Seitenende nach {MAX_BLOCKS} Bloecken")
            _, st = self._bot(WRAP_WRITE10, 10, "out", CMD_RELEASE)
            released = True
            self._poll_status()
            if st != 0:
                log.warning("RELEASE CSW status %d", st)
        finally:
            if not released:
                try:
                    self._bot(WRAP_WRITE10, 10, "out", CMD_RELEASE)
                except Exception:
                    pass
        if len(raw) % LINE_BYTES:
            raise ScannerError(f"Unvollstaendige Zeile: {len(raw)} Byte")
        return bytes(raw)
