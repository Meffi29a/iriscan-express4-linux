#!/usr/bin/env python3
"""
Einzelscan auf der Kommandozeile (ohne Server).

    python3 scan_cli.py seite.jpg                 # 300 dpi Farbe, JPEG
    python3 scan_cli.py seite.pdf --dpi 200 --gray
    python3 scan_cli.py roh.bin --raw             # Rohdaten: Zeilen zu 7776 Byte = R|G|B je 2592

Der Scanner muss frei sein (der eSCL-Dienst darf nicht gleichzeitig scannen: `sudo systemctl stop iriscan-escl`).
"""
import argparse
import logging
import sys

import iriscan


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ausgabe", help="Zieldatei (.jpg oder .pdf; mit --raw beliebig)")
    ap.add_argument("--dpi", type=int, default=300, choices=(100, 150, 200, 300))
    ap.add_argument("--gray", action="store_true", help="Graustufen")
    ap.add_argument("--raw", action="store_true", help="Rohdaten schreiben statt JPEG/PDF")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(message)s")

    sc = iriscan.IriScanner()
    try:
        with sc.session():
            raw = sc.scan(progress=lambda n, b: print(f"\rBlock {n}, {b / 1e6:.1f} MB", end="", file=sys.stderr))
        print(file=sys.stderr)
    except iriscan.NoPaper:
        sys.exit("Kein Blatt im Einzug erkannt.")
    except iriscan.ScannerError as e:
        sys.exit(f"Scanfehler: {e}")

    if a.raw:
        data = raw
    else:
        from escl_server import build_document      # Bildaufbereitung (Pillow) wird mit dem Server geteilt
        mime = "application/pdf" if a.ausgabe.lower().endswith(".pdf") else "image/jpeg"
        data = build_document(raw, {"res": a.dpi, "gray": a.gray, "mime": mime, "region": None})
    with open(a.ausgabe, "wb") as f:
        f.write(data)
    print(f"{a.ausgabe}: {len(data)} Byte")


if __name__ == "__main__":
    main()
