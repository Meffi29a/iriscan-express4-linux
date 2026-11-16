#!/usr/bin/env python3
"""Kalibrierformat des Scanners lesen (READ(10), Datentyp 0x60, nur lesend).
Der Dienst iriscan-escl muss vorher gestoppt sein. Aufruf: python3 read_calib.py [Datentyp] [Laenge]"""
import sys
sys.path.insert(0, "/opt/iriscan")
sys.path.insert(0, "/usr/lib/python3/dist-packages")
import iriscan

dtc = int(sys.argv[1], 0) if len(sys.argv) > 1 else 0x60
length = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0x20
cdb = bytes([0x28, 0x00, dtc, 0x00, 0x0A, 0x0D]) + length.to_bytes(3, "big") + b"\x00"
s = iriscan.IriScanner()
s.connect()
try:
    _, st = s._bot(iriscan.WRAP_WRITE10, 10, "out", cdb)
    print("CSW:", st)
    s._vendor_read(16, 0x02, 0x01, 0x00)
    data = s._vendor_read(length, 0x02, 0x02, 0x00)
    s._cmd_status()
    print(f"Datentyp {dtc:#04x}, {len(data)} Byte:")
    for i in range(0, len(data), 16):
        print(f"  {i:3d}  {bytes(data[i:i+16]).hex(' ')}")
finally:
    s.close()
