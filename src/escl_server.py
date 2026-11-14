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
import sys
import threading
import time
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.append("/usr/lib/python3/dist-packages")       # Pillow vom System (venv hat es nicht)
from PIL import Image  # noqa: E402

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

    def close(self):
        pass

    def paper_present(self):
        return True

    def scan(self, progress=None):
        time.sleep(3)
        return self.raw


class State:
    def __init__(self, scanner, moonraker=None):
        self.scanner = scanner
        self.moonraker = moonraker.rstrip("/") if moonraker else None
        self.printer_cache = (0.0, False)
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
            self.scanner.connect()
            v = bool(self.scanner.paper_present())
        except Exception as e:
            log.warning("Blattsensor nicht lesbar: %s", e)
            v = False
        finally:
            try:
                self.scanner.close()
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
    """Schwarze Scannerraender entfernen. Gibt die Box in Pixeln zurueck oder None."""
    small = rgb.convert("L").reduce(8)
    bbox = small.point(lambda p: 255 if p > 40 else 0).getbbox()
    if not bbox:
        return None
    x0, y0, x1, y1 = (bbox[0] * 8, bbox[1] * 8, min(rgb.width, bbox[2] * 8), min(rgb.height, bbox[3] * 8))
    if (x1 - x0) * (y1 - y0) < 0.5 * rgb.width * rgb.height:
        return None
    return (x0, y0, x1, y1)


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
    out = io.BytesIO()
    if st["mime"] == "application/pdf":
        img.save(out, "PDF", resolution=float(res))
    else:
        img.save(out, "JPEG", quality=90, dpi=(res, res))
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
                state.scanner.connect()
                if not state.scanner.paper_present():
                    state.scanner.close()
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

    def release():
        nonlocal released
        if released:
            return
        released = True
        try:
            state.scanner.close()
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
        release()
        job.state, job.reason = "Aborted", "AbortedBySystem"
    finally:
        state.paper_cache = (0.0, None)
        job.done.set()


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
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.debug else logging.INFO, format="%(asctime)s %(name)s %(message)s")

    scanner = FakeScanner(a.fake) if a.fake else iriscan.IriScanner()
    state = State(scanner, a.moonraker)
    if a.avahi_service:
        print(avahi_service(a.port, state.uuid))
        return
    threading.Thread(target=cleaner, args=(state,), daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", a.port), make_handler(state))
    log.info("eSCL-Server auf Port %d (%s)%s", a.port, "Testbetrieb" if a.fake else "echter Scanner",
             f", Druckerschutz ueber {a.moonraker}" if a.moonraker else "")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
