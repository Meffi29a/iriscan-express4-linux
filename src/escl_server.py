#!/usr/bin/env python3
"""
eSCL-/AirScan-Server fuer den IRIScan Express 4 (laeuft auf dem Raspberry Pi am Scanner).

macOS (Bildaufnahme, Vorschau, "Drucker & Scanner") findet solche Scanner per Bonjour (_uscan._tcp) ohne Treiber.

Start (Beispiel):
    python3 escl_server.py                          # echter Scanner, Port 8095 (oder $ESCL_PORT)
    python3 escl_server.py --fake roh.bin           # Testbetrieb: liefert eine gespeicherte Rohdatei statt zu scannen
    python3 escl_server.py --avahi-service          # gibt die Bonjour-Dienstdatei fuer Avahi aus

Unterstuetzt: 1 Blatt je Auftrag ("Einzug"), 300 dpi Hardware, 100/150/200/300 dpi per Verkleinerung,
Farbe (RGB24) und Graustufen, JPEG und PDF. Die schwarzen Raender des Scanners werden abgeschnitten.
Es gibt keine Anmeldung: nur im vertrauenswuerdigen Heimnetz betreiben.
"""
import argparse
import io
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.append("/usr/lib/python3/dist-packages")       # Pillow vom System (venv hat es nicht)
from PIL import Image, ImageChops, ImageFilter  # noqa: E402

import iriscan  # noqa: E402

log = logging.getLogger("escl")

NS_PWG = "http://www.pwg.org/schemas/2010/12/sm"
NS_SCAN = "http://schemas.hp.com/imaging/escl/2011/05/03"
MAKE_MODEL = "IRIScan Express 4"
RESOLUTIONS = (100, 150, 200, 300)
JOB_MAX_AGE_S = 900


def localname(tag):
    return tag.rsplit("}", 1)[-1]


# ---- Scanner-Zugriff -----------------------------------------------------------------------------------------
class FakeScanner:
    """Testbetrieb ohne Hardware: liefert die Rohdaten eines frueheren Scans."""

    serial = "FAKE0001"

    def __init__(self, path):
        self.raw = open(path, "rb").read()

    def connect(self):
        pass

    def ensure_connected(self):
        pass

    def close(self):
        pass

    def paper_present(self):
        return not os.path.exists("/tmp/iriscan-fake-nopaper")      # Testbetrieb: Datei anlegen = "kein Blatt"

    def button_status(self):
        """Testbetrieb: Taste "druecken" durch Anlegen der Datei /tmp/iriscan-fake-button (kurz) bzw. /tmp/iriscan-fake-button-long (lang)."""
        path = "/tmp/iriscan-fake-button"
        if os.path.exists(path):
            os.remove(path)
            return bytes.fromhex("81030000000001000000000000000000")
        path = path + "-long"
        if os.path.exists(path):
            os.remove(path)
            return bytes.fromhex("c1030000000001000000000000000000")
        return bytes(16)

    def scan(self, progress=None):
        time.sleep(3)
        return self.raw


class State:
    def __init__(self, scanner, moonraker=None):
        self.scanner = scanner
        self.moonraker = moonraker.rstrip("/") if moonraker else None
        self.printer_cache = (0.0, False)
        self.collector = None
        self.lock = threading.Lock()          # ein USB-Zugriff zur Zeit
        self.jobs = {}
        self.jobs_lock = threading.Lock()
        self.uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, "iriscan-express4-" + (getattr(scanner, "serial", None) or "pi")))
        self.paper_cache = (0.0, None)

    def adf_loaded(self):
        """Blattsensor mit kurzem Zwischenspeicher (der Mac fragt den Status oft ab)."""
        t, v = self.paper_cache
        if time.time() - t < 3 and v is not None:
            return v
        if not self.lock.acquire(blocking=False):
            return v if v is not None else False
        try:
            self.scanner.ensure_connected()
            v = bool(self.scanner.paper_present())
        except Exception as e:
            log.warning("Blattsensor nicht lesbar: %s", e)
            self.scanner.close()
            v = False
        finally:
            self.lock.release()
        self.paper_cache = (time.time(), v)
        return v

    def printer_busy(self):
        """Druckerschutz: Moonraker/Klipper meldet einen laufenden Druck -> keine Scans (CPU und USB schonen)."""
        if not self.moonraker:
            return False
        t, v = self.printer_cache
        if time.time() - t < 5:
            return v
        try:
            with urllib.request.urlopen(self.moonraker + "/printer/objects/query?print_stats", timeout=2) as r:
                st = json.load(r)["result"]["status"]["print_stats"]["state"]
            v = st in ("printing", "paused")
        except Exception:
            v = False                      # Moonraker nicht erreichbar: nicht blockieren
        self.printer_cache = (time.time(), v)
        return v

    def busy(self):
        return any(j.state == "Processing" for j in self.jobs.values())


class Job:
    def __init__(self, settings):
        self.id = str(uuid.uuid4())
        self.uuid = str(uuid.uuid4())
        self.settings = settings
        self.created = time.time()
        self.state = "Processing"          # Processing | Completed | Aborted
        self.reason = "JobScanning"
        self.data = None
        self.mime = settings["mime"]
        self.delivered = False
        self.done = threading.Event()


# ---- Bildaufbereitung ----------------------------------------------------------------------------------------
def autocrop(rgb):
    """Schwarze Scannerraender (links, rechts, oben, unten) entfernen. Gibt die Box in Pixeln zurueck oder None.
    Ein Rand zaehlt als schwarz, wenn die mittlere Helligkeit der ganzen Spalte/Zeile niedrig ist."""
    small = rgb.convert("L").reduce(8)
    cols = small.resize((small.width, 1), Image.BOX).point(lambda p: 255 if p > 60 else 0).getbbox()
    rows = small.resize((1, small.height), Image.BOX).point(lambda p: 255 if p > 60 else 0).getbbox()
    if not cols or not rows:
        return None
    x0, x1 = cols[0] * 8, min(rgb.width, cols[2] * 8)
    y0, y1 = rows[1] * 8, min(rgb.height, rows[3] * 8)
    if (x1 - x0) * (y1 - y0) < 0.5 * rgb.width * rgb.height:
        return None
    return (x0, y0, x1, y1)


def _whiten_plane(plane):
    """Papierhintergrund einer Ebene (Modus L) auf Weiss ziehen: Hintergrundhelligkeit schaetzen und herausrechnen."""
    f = 8
    small = plane.reduce(f)
    # Schrift ist dunkler als das Papier: Maximum-Filter entfernt sie aus der Schaetzung, Glaetten gleicht Rauschen aus
    bg = small.filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(3))
    bg = bg.resize(plane.size, Image.BILINEAR)
    # additiv: Hintergrund auf 255 anheben, Kontrast der Schrift bleibt erhalten
    out = ImageChops.add(plane, ImageChops.invert(bg))
    # restliches helles Grau ebenfalls auf Weiss, damit es nicht als Rauschen im JPEG bleibt
    lut = [min(255, v * 255 // 235) for v in range(256)]
    return out.point(lut)


def whiten(img):
    if img.mode == "L":
        return _whiten_plane(img)
    return Image.merge("RGB", [_whiten_plane(c) for c in img.split()])


def build_document(raw, st):
    line = iriscan.LINE_BYTES
    pw = iriscan.PLANE_PIXELS
    rows = len(raw) // line
    im = Image.frombytes("L", (line, rows), raw)
    rgb = Image.merge("RGB", (im.crop((0, 0, pw, rows)), im.crop((pw, 0, 2 * pw, rows)), im.crop((2 * pw, 0, 3 * pw, rows))))
    box = autocrop(rgb)
    if box:
        rgb = rgb.crop(box)
    region = st.get("region")
    if region:
        x, y, w, h = region
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(rgb.width, x + w), min(rgb.height, y + h)
        if x1 - x0 > 16 and y1 - y0 > 16:
            rgb = rgb.crop((x0, y0, x1, y1))
    img = rgb.convert("L") if st["gray"] else rgb
    res = st["res"]
    if res < 300:
        img = img.resize((max(1, img.width * res // 300), max(1, img.height * res // 300)), Image.LANCZOS)
    if st.get("whiten"):
        img = whiten(img)
    out = io.BytesIO()
    if st["mime"] == "application/pdf":
        img.save(out, "PDF", resolution=float(res))
    else:
        img.save(out, "JPEG", quality=st.get("quality", 90), dpi=(res, res), optimize=True)
    return out.getvalue()


# ---- eSCL-XML ------------------------------------------------------------------------------------------------
def capabilities_xml(state):
    res = "".join(
        f"<scan:DiscreteResolution><scan:XResolution>{r}</scan:XResolution><scan:YResolution>{r}</scan:YResolution></scan:DiscreteResolution>"
        for r in RESOLUTIONS
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<scan:ScannerCapabilities xmlns:pwg="{NS_PWG}" xmlns:scan="{NS_SCAN}">
 <pwg:Version>2.6</pwg:Version>
 <pwg:MakeAndModel>{MAKE_MODEL}</pwg:MakeAndModel>
 <pwg:SerialNumber>{getattr(state.scanner, 'serial', None) or 'unbekannt'}</pwg:SerialNumber>
 <scan:Manufacturer>IRIS</scan:Manufacturer>
 <scan:UUID>{state.uuid}</scan:UUID>
 <scan:Adf>
  <scan:AdfSimplexInputCaps>
   <scan:MinWidth>16</scan:MinWidth><scan:MaxWidth>2480</scan:MaxWidth>
   <scan:MinHeight>16</scan:MinHeight><scan:MaxHeight>3508</scan:MaxHeight>
   <scan:MaxScanRegions>1</scan:MaxScanRegions>
   <scan:SettingProfiles>
    <scan:SettingProfile>
     <scan:ColorModes><scan:ColorMode>RGB24</scan:ColorMode><scan:ColorMode>Grayscale8</scan:ColorMode></scan:ColorModes>
     <scan:DocumentFormats>
      <pwg:DocumentFormat>image/jpeg</pwg:DocumentFormat><scan:DocumentFormatExt>image/jpeg</scan:DocumentFormatExt>
      <pwg:DocumentFormat>application/pdf</pwg:DocumentFormat><scan:DocumentFormatExt>application/pdf</scan:DocumentFormatExt>
     </scan:DocumentFormats>
     <scan:SupportedResolutions><scan:DiscreteResolutions>{res}</scan:DiscreteResolutions></scan:SupportedResolutions>
    </scan:SettingProfile>
   </scan:SettingProfiles>
   <scan:SupportedIntents><scan:Intent>Document</scan:Intent><scan:Intent>Photo</scan:Intent></scan:SupportedIntents>
  </scan:AdfSimplexInputCaps>
  <scan:FeederCapacity>1</scan:FeederCapacity>
  <scan:AdfOptions><scan:AdfOption>DetectPaperLoaded</scan:AdfOption></scan:AdfOptions>
 </scan:Adf>
</scan:ScannerCapabilities>
"""


def status_xml(state):
    busy = state.busy()
    loaded = True if busy else state.adf_loaded()
    jobs = ""
    for j in list(state.jobs.values()):
        jobs += (
            f"<scan:JobInfo><pwg:JobUri>/eSCL/ScanJobs/{j.id}</pwg:JobUri><pwg:JobUuid>{j.uuid}</pwg:JobUuid>"
            f"<scan:Age>{int(time.time() - j.created)}</scan:Age>"
            f"<pwg:ImagesCompleted>{1 if j.state == 'Completed' else 0}</pwg:ImagesCompleted>"
            f"<pwg:ImagesToTransfer>{0 if j.delivered else (1 if j.state == 'Completed' else 0)}</pwg:ImagesToTransfer>"
            f"<pwg:JobState>{j.state}</pwg:JobState>"
            f"<pwg:JobStateReasons><pwg:JobStateReason>{j.reason}</pwg:JobStateReason></pwg:JobStateReasons></scan:JobInfo>"
        )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<scan:ScannerStatus xmlns:pwg="{NS_PWG}" xmlns:scan="{NS_SCAN}">
 <pwg:Version>2.6</pwg:Version>
 <pwg:State>{'Processing' if busy else 'Idle'}</pwg:State>
 <scan:AdfState>{'ScannerAdfLoaded' if loaded else 'ScannerAdfEmpty'}</scan:AdfState>
 <scan:Jobs>{jobs}</scan:Jobs>
</scan:ScannerStatus>
"""


def parse_settings(body):
    st = {"res": 300, "gray": False, "mime": "image/jpeg", "region": None}
    if not body:
        return st
    root = ET.fromstring(body)
    reg = {}
    for el in root.iter():
        n = localname(el.tag)
        t = (el.text or "").strip()
        if n == "XResolution" and t.isdigit():
            st["res"] = int(t)
        elif n == "ColorMode":
            st["gray"] = t.lower().startswith("gray")
        elif n in ("DocumentFormat", "DocumentFormatExt") and t:
            if t in ("image/jpeg", "application/pdf"):
                st["mime"] = t
        elif n in ("Width", "Height", "XOffset", "YOffset") and t.isdigit():
            reg[n] = int(t)
    if all(k in reg for k in ("Width", "Height", "XOffset", "YOffset")):
        st["region"] = (reg["XOffset"], reg["YOffset"], reg["Width"], reg["Height"])
    st["res"] = min(RESOLUTIONS, key=lambda r: abs(r - min(st["res"], 300)))
    return st


# ---- HTTP ----------------------------------------------------------------------------------------------------
def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "IRIScanESCL/1.0"

        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

        def _send(self, code, body=b"", ctype="text/xml", headers=None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            p = self.path.split("?")[0].rstrip("/")
            if p in ("/eSCL/ScannerCapabilities", "/eSCL/ScannerCapabilities/"):
                return self._send(200, capabilities_xml(state))
            if p == "/eSCL/ScannerStatus":
                return self._send(200, status_xml(state))
            parts = p.split("/")
            if len(parts) == 5 and parts[1] == "eSCL" and parts[2] == "ScanJobs" and parts[4] == "NextDocument":
                return self._next_document(parts[3])
            if p == "" or p == "/":
                return self._send(200, f"{MAKE_MODEL} eSCL-Server. Siehe /eSCL/ScannerCapabilities", "text/plain")
            self._send(404, "nicht gefunden", "text/plain")

        def _next_document(self, job_id):
            job = state.jobs.get(job_id)
            if job is None:
                return self._send(404, "Auftrag unbekannt", "text/plain")
            job.done.wait(timeout=240)
            if job.state == "Aborted":
                return self._send(500, "Scan fehlgeschlagen: " + job.reason, "text/plain")
            if job.state != "Completed" or job.data is None:
                return self._send(503, "noch nicht fertig", "text/plain", {"Retry-After": "2"})
            if job.delivered:
                return self._send(404, "keine weitere Seite", "text/plain")
            job.delivered = True
            log.info("Seite ausgeliefert: %d Byte %s", len(job.data), job.mime)
            self._send(200, job.data, job.mime, {"Content-Location": f"/eSCL/ScanJobs/{job.id}/1"})

        def do_POST(self):
            p = self.path.split("?")[0].rstrip("/")
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            if p != "/eSCL/ScanJobs":
                return self._send(404, "nicht gefunden", "text/plain")
            try:
                settings = parse_settings(body)
            except ET.ParseError:
                return self._send(400, "ungueltiges XML", "text/plain")
            if state.printer_busy():
                log.warning("Auftrag abgelehnt: Drucker druckt")
                return self._send(503, "Der Drucker druckt gerade, bitte spaeter scannen", "text/plain", {"Retry-After": "60"})
            if not state.lock.acquire(blocking=False):
                return self._send(503, "Scanner ist beschaeftigt", "text/plain", {"Retry-After": "5"})
            try:
                state.scanner.ensure_connected()
                if not state.scanner.paper_present():
                    state.lock.release()
                    state.paper_cache = (time.time(), False)
                    return self._send(409, "Kein Blatt im Einzug", "text/plain")
            except Exception as e:
                try:
                    state.scanner.close()
                finally:
                    state.lock.release()
                log.error("Scanner nicht bereit: %s", e)
                return self._send(503, f"Scanner nicht bereit: {e}", "text/plain", {"Retry-After": "10"})
            job = Job(settings)
            with state.jobs_lock:
                state.jobs[job.id] = job
            threading.Thread(target=run_job, args=(state, job), daemon=True).start()
            host = self.headers.get("Host") or f"{self.server.server_address[0]}:{self.server.server_address[1]}"
            loc = f"http://{host}/eSCL/ScanJobs/{job.id}"
            log.info("Auftrag %s: %s", job.id, settings)
            self._send(201, b"", "text/plain", {"Location": loc})

        def do_DELETE(self):
            parts = self.path.split("?")[0].rstrip("/").split("/")
            if len(parts) == 4 and parts[2] == "ScanJobs":
                with state.jobs_lock:
                    state.jobs.pop(parts[3], None)
                return self._send(200, b"", "text/plain")
            self._send(404, "nicht gefunden", "text/plain")

    return Handler


def run_job(state, job):
    """Laeuft in einem eigenen Thread; haelt den USB-Zugriff (state.lock ist beim Start schon belegt)."""
    released = False

    def release(close=False):
        nonlocal released
        if released:
            return
        released = True
        try:
            if close:
                state.scanner.close()          # nach Fehlern neu verbinden; sonst bleibt die Verbindung offen
        finally:
            state.lock.release()

    try:
        raw = state.scanner.scan()
        release()
        log.info("Rohdaten: %d Byte (%d Zeilen)", len(raw), len(raw) // iriscan.LINE_BYTES)
        job.data = build_document(raw, job.settings)
        job.state, job.reason = "Completed", "JobCompletedSuccessfully"
    except Exception as e:
        log.error("Scan fehlgeschlagen: %s", e)
        release(close=True)
        job.state, job.reason = "Aborted", "AbortedBySystem"
    finally:
        state.paper_cache = (0.0, None)
        job.done.set()


def jpegs_to_pdf(jpeg_paths, out_path, default_dpi=300):
    """Mehrseitiges PDF aus JPEG-Dateien. Die JPEG-Daten werden unveraendert eingebettet (keine Neukodierung, kein Qualitaetsverlust)."""
    n = len(jpeg_paths)
    buf = io.BytesIO()
    offsets = {}

    def obj(num, body):
        offsets[num] = buf.tell()
        buf.write(f"{num} 0 obj\n".encode() + body + b"\nendobj\n")

    buf.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    obj(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{3 + 3 * i} 0 R" for i in range(n))
    obj(2, f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    for i, path in enumerate(jpeg_paths):
        with open(path, "rb") as f:
            data = f.read()
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            dpi = im.info.get("dpi", (default_dpi, default_dpi))[0] or default_dpi
            cs = "/DeviceGray" if im.mode == "L" else "/DeviceRGB"
        wp, hp = w * 72.0 / dpi, h * 72.0 / dpi
        page, content, image = 3 + 3 * i, 4 + 3 * i, 5 + 3 * i
        obj(page, (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {wp:.2f} {hp:.2f}] "
                   f"/Resources << /XObject << /Im0 {image} 0 R >> >> /Contents {content} 0 R >>").encode())
        stream = f"q {wp:.2f} 0 0 {hp:.2f} 0 0 cm /Im0 Do Q".encode()
        obj(content, f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
        obj(image, (f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace {cs} "
                    f"/BitsPerComponent 8 /Filter /DCTDecode /Length {len(data)} >>\nstream\n").encode() + data + b"\nendstream")
    xref = buf.tell()
    total = 3 + 3 * n
    buf.write(f"xref\n0 {total}\n".encode() + b"0000000000 65535 f \n")
    for num in range(1, total):
        buf.write(f"{offsets[num]:010d} 00000 n \n".encode())
    buf.write(f"trailer\n<< /Size {total} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    tmp = out_path + ".part"
    with open(tmp, "wb") as f:
        f.write(buf.getvalue())
    os.replace(tmp, out_path)            # das PDF erscheint erst fertig im Zielordner (wichtig fuer NAS/Sync)


def notify(cfg, event, text, **extra):
    """Rueckmeldung ueber Ereignisse, da die Tastenfarbe nicht steuerbar ist: Webhook (ntfy.sh, Home Assistant ...) und/oder Befehl.
    Ereignisse: page_saved, document_finished, no_paper, error."""
    url, cmd = cfg.get("notify_url"), cfg.get("notify_cmd")

    def work():
        if url:
            try:
                req = urllib.request.Request(url, data=text.encode("utf-8"), method="POST",
                                             headers={"Title": "IRIScan", "Tags": event})
                urllib.request.urlopen(req, timeout=5).read()
            except Exception as e:
                log.warning("Benachrichtigung (URL) fehlgeschlagen: %s", e)
        if cmd:
            try:
                env = dict(os.environ, ESCL_EVENT=event, ESCL_TEXT=text, **{f"ESCL_{k.upper()}": str(v) for k, v in extra.items()})
                subprocess.run(cmd, shell=True, env=env, timeout=30, check=False)
            except Exception as e:
                log.warning("Benachrichtigung (Befehl) fehlgeschlagen: %s", e)

    if url or cmd:
        threading.Thread(target=work, daemon=True).start()


class Collector:
    """Sammelt die per Taste gescannten Seiten als JPEG im Ordner page_dir und baut das mehrseitige PDF in pdf_dir, sobald
    (a) die Taste ohne eingelegtes Blatt gedrueckt wird, (b) die Taste lang gedrueckt wird oder (c) cfg["timeout"] Sekunden keine neue Seite kam.
    Danach werden die JPEG-Dateien geloescht."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.doc = None                 # (Dokument-Kennung, [Seitenpfade])
        self.last = 0.0
        self.retry_at = 0.0
        os.makedirs(cfg["page_dir"], exist_ok=True)

    def recover(self):
        """Nach einem Neustart: uebrig gebliebene Seiten wieder aufnehmen."""
        groups = {}
        for name in sorted(os.listdir(self.cfg["page_dir"])):
            m = re.match(r"doc_(\d{8}_\d{6})_p(\d{3})\.jpg$", name)
            if m:
                groups.setdefault(m.group(1), []).append(os.path.join(self.cfg["page_dir"], name))
        with self.lock:
            for doc_id, pages in sorted(groups.items()):
                log.info("Uebrig gebliebenes Dokument %s mit %d Seite(n) gefunden", doc_id, len(pages))
                self.doc = (doc_id, pages)
                self.last = max(os.path.getmtime(p) for p in pages)
                if time.time() - self.last > self.cfg["timeout"]:
                    self._finish("Neustart")

    def add_page(self, jpeg):
        with self.lock:
            if self.doc is None:
                self.doc = (time.strftime("%Y%m%d_%H%M%S"), [])
            doc_id, pages = self.doc
            path = os.path.join(self.cfg["page_dir"], f"doc_{doc_id}_p{len(pages) + 1:03d}.jpg")
            with open(path + ".part", "wb") as f:
                f.write(jpeg)
            os.replace(path + ".part", path)
            pages.append(path)
            self.last = time.time()
            self.retry_at = 0.0
            return len(pages)

    def tick(self):
        """Regelmaessig aufrufen: schliesst das Dokument nach der Leerlaufzeit ab."""
        with self.lock:
            if self.doc and self.doc[1] and time.time() - self.last >= self.cfg["timeout"] and time.time() >= self.retry_at:
                self._finish("Leerlauf")

    def has_open_document(self):
        with self.lock:
            return bool(self.doc and self.doc[1])

    def finish_now(self, reason="Ende"):
        with self.lock:
            if self.doc and self.doc[1]:
                self._finish(reason)

    def _finish(self, reason):
        doc_id, pages = self.doc
        out = os.path.join(self.cfg["pdf_dir"], f"scan_{doc_id}.pdf")
        try:
            os.makedirs(self.cfg["pdf_dir"], exist_ok=True)
            jpegs_to_pdf(pages, out, self.cfg["dpi"])
            if os.path.getsize(out) < 100:
                raise OSError("PDF ist leer")
        except Exception as e:
            self.retry_at = time.time() + 30
            log.error("PDF konnte nicht erstellt werden (%s), neuer Versuch in 30 s; die JPEG-Seiten bleiben erhalten: %s", reason, e)
            notify(self.cfg, "error", f"PDF konnte nicht gespeichert werden: {e}")
            return
        for p in pages:
            try:
                os.remove(p)
            except OSError as e:
                log.warning("JPEG nicht geloescht: %s (%s)", p, e)
        self.doc = None
        log.info("PDF fertig (%s): %s mit %d Seite(n), JPEG-Dateien geloescht", reason, out, len(pages))
        notify(self.cfg, "document_finished", f"PDF fertig: {len(pages)} Seite(n)", path=out, pages=len(pages))


def button_loop(state, cfg):
    """Fragt die Taste des Scanners ab. Bei Druck: Blatt scannen und als Seite des laufenden Dokuments ablegen."""
    col = state.collector
    settings = {"res": cfg["dpi"], "gray": cfg["gray"], "mime": "image/jpeg", "region": None,
                "whiten": cfg["whiten"], "quality": cfg["quality"]}
    wait = 0.2
    while True:
        time.sleep(wait)
        wait = 0.2
        col.tick()
        if not state.lock.acquire(blocking=False):
            continue                       # ein eSCL-Auftrag scannt gerade
        released = False
        try:
            state.scanner.ensure_connected()
            pressed, func, idx, long_press = iriscan.IriScanner.parse_button(state.scanner.button_status())
            if not pressed:
                continue
            log.info("Taste gedrueckt (%s, Funktion %d, Taste %d)", "lang" if long_press else "kurz", func, idx)
            if long_press:
                if col.has_open_document():
                    log.info("Langer Tastendruck: Mehrseitenmodus beendet, Dokument wird abgeschlossen")
                    col.finish_now("langer Tastendruck")
                else:
                    log.info("Langer Tastendruck ohne offenes Dokument: nichts zu tun")
                continue
            if state.printer_busy():
                log.warning("Taste ignoriert: Drucker druckt")
                notify(cfg, "error", "Scan abgelehnt: Der Drucker druckt gerade")
                continue
            if not state.scanner.paper_present():
                if col.has_open_document():
                    log.info("Taste ohne Blatt: Mehrseitenmodus beendet, Dokument wird abgeschlossen")
                    col.finish_now("Taste ohne Blatt")
                else:
                    log.warning("Taste gedrueckt, aber kein Blatt im Einzug")
                    notify(cfg, "no_paper", "Kein Blatt im Einzug erkannt")
                continue
            raw = state.scanner.scan()
            state.lock.release()
            released = True
            n = col.add_page(build_document(raw, settings))
            log.info("Seite %d gespeichert (PDF wird nach %d s ohne neue Seite erstellt)", n, cfg["timeout"])
            notify(cfg, "page_saved", f"Seite {n} gescannt", pages=n)
        except Exception as e:
            log.error("Tastenscan/Abfrage fehlgeschlagen: %s", e)
            if not released:
                try:
                    state.scanner.close()
                except Exception:
                    pass
            notify(cfg, "error", f"Scanfehler: {e}")
            wait = 2.0                     # kurze Pause, dann neu verbinden
        finally:
            if not released:
                state.lock.release()


def cleaner(state):
    while True:
        time.sleep(60)
        now = time.time()
        with state.jobs_lock:
            for k in [k for k, j in state.jobs.items() if now - j.created > JOB_MAX_AGE_S and j.state != "Processing"]:
                state.jobs.pop(k, None)


def avahi_service(port, uid):
    return f"""<?xml version="1.0" standalone='no'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name replace-wildcards="yes">{MAKE_MODEL} (%h)</name>
  <service>
    <type>_uscan._tcp</type>
    <port>{port}</port>
    <txt-record>txtvers=1</txt-record>
    <txt-record>vers=2.6</txt-record>
    <txt-record>ty={MAKE_MODEL}</txt-record>
    <txt-record>rs=eSCL</txt-record>
    <txt-record>pdl=image/jpeg,application/pdf</txt-record>
    <txt-record>cs=color,grayscale</txt-record>
    <txt-record>is=adf</txt-record>
    <txt-record>duplex=F</txt-record>
    <txt-record>UUID={uid}</txt-record>
  </service>
</service-group>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=int(os.environ.get("ESCL_PORT", "8095")))
    ap.add_argument("--moonraker", default=os.environ.get("ESCL_MOONRAKER"), metavar="URL",
                    help="Moonraker-URL (z. B. http://127.0.0.1:7125): bei laufendem Druck werden Scans abgelehnt")
    ap.add_argument("--fake", metavar="ROHDATEI", help="Testbetrieb ohne Scanner")
    ap.add_argument("--avahi-service", action="store_true", help="Avahi-Dienstdatei ausgeben und beenden")
    ap.add_argument("--pdf-dir", default=os.environ.get("ESCL_PDF_DIR"), metavar="ORDNER",
                    help="Scan per Taste: fertige PDFs kommen hierhin (z. B. NAS-Verzeichnis); schaltet den Tastenscan ein")
    ap.add_argument("--page-dir", default=os.environ.get("ESCL_PAGE_DIR", "/var/lib/iriscan/inbox"), metavar="ORDNER",
                    help="Zwischenablage fuer die JPEG-Seiten (werden nach dem PDF geloescht)")
    ap.add_argument("--doc-timeout", type=int, default=int(os.environ.get("ESCL_DOC_TIMEOUT", "90")), metavar="SEKUNDEN",
                    help="Leerlaufzeit nach der letzten Seite, nach der das PDF erstellt wird")
    ap.add_argument("--button-dpi", type=int, default=int(os.environ.get("ESCL_BUTTON_DPI", "200")), choices=RESOLUTIONS)
    ap.add_argument("--button-color", action="store_true", default=os.environ.get("ESCL_BUTTON_COLOR") == "1",
                    help="Tastenscan in Farbe (Standard: Graustufen)")
    ap.add_argument("--no-whiten", action="store_true", default=os.environ.get("ESCL_BUTTON_WHITEN") == "0",
                    help="Papierhintergrund beim Tastenscan nicht auf Weiss ziehen")
    ap.add_argument("--button-quality", type=int, default=int(os.environ.get("ESCL_BUTTON_QUALITY", "75")), metavar="1-95",
                    help="JPEG-Qualitaet der Tastenscan-Seiten (Standard 75)")
    ap.add_argument("--notify-url", default=os.environ.get("ESCL_NOTIFY_URL"), help="Webhook, bekommt den Text per POST (ntfy.sh, Home Assistant ...)")
    ap.add_argument("--notify-cmd", default=os.environ.get("ESCL_NOTIFY_CMD"),
                    help="Shell-Befehl; Umgebung: ESCL_EVENT, ESCL_TEXT (z. B. fuer eine LED am GPIO)")
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.debug else logging.INFO, format="%(asctime)s %(name)s %(message)s")

    scanner = FakeScanner(a.fake) if a.fake else iriscan.IriScanner()
    state = State(scanner, a.moonraker)
    if a.avahi_service:
        print(avahi_service(a.port, state.uuid))
        return
    threading.Thread(target=cleaner, args=(state,), daemon=True).start()
    if a.pdf_dir:
        cfg = {"pdf_dir": a.pdf_dir, "page_dir": a.page_dir, "timeout": a.doc_timeout, "dpi": a.button_dpi,
               "gray": not a.button_color, "whiten": not a.no_whiten, "quality": a.button_quality, "notify_url": a.notify_url, "notify_cmd": a.notify_cmd}
        state.collector = Collector(cfg)
        state.collector.recover()
        threading.Thread(target=button_loop, args=(state, cfg), daemon=True).start()
        log.info("Tastenscan aktiv: Seiten in %s, PDFs in %s (PDF nach %d s Leerlauf, %d dpi, %s, Hintergrund %s, JPEG-Qualitaet %d)", a.page_dir, a.pdf_dir,
                 a.doc_timeout, a.button_dpi, "Farbe" if a.button_color else "Graustufen",
                 "wird weiss" if not a.no_whiten else "unveraendert", a.button_quality)

        def on_term(signum, frame):
            log.info("Beendet (Signal %d): offenes Dokument wird abgeschlossen", signum)
            state.collector.finish_now("Beenden")
            os._exit(0)
        signal.signal(signal.SIGTERM, on_term)
    srv = ThreadingHTTPServer(("0.0.0.0", a.port), make_handler(state))
    log.info("eSCL-Server auf Port %d (%s)%s", a.port, "Testbetrieb" if a.fake else "echter Scanner",
             f", Druckerschutz ueber {a.moonraker}" if a.moonraker else "")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
