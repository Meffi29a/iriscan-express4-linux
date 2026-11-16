#!/usr/bin/env bash
# Installation des IRIScan-eSCL-Servers auf Raspberry Pi OS / MainsailOS (Debian).
#
#   sudo ./install/install.sh                 # installieren
#   sudo ./install/install.sh --port 8100     # anderen Port waehlen
#   sudo ./install/install.sh --no-printer-guard
#   sudo ./install/install.sh --pdf-dir /mnt/nas/scans   # Tastenscan: Taste am Scanner -> Seite -> PDF in diesen Ordner
#       weitere Optionen dazu: --page-dir ORDNER (Zwischenablage, Standard /var/lib/iriscan/inbox),
#       --doc-timeout SEKUNDEN (Leerlauf bis das PDF gebaut wird, Standard 90), --notify-url URL (Webhook, z. B. ntfy.sh)
#   ./install/install.sh --dry-run            # nur anzeigen, was passieren wuerde (ohne sudo)
#   sudo ./install/install.sh --uninstall     # alles wieder entfernen
set -euo pipefail

PREFIX=/opt/iriscan
CONF=/etc/default/iriscan-escl
UNIT=/etc/systemd/system/iriscan-escl.service
AVAHI=/etc/avahi/services/iriscan-escl.service
RULES=/etc/udev/rules.d/99-iriscan.rules
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT=""
DRY=0
UNINSTALL=0
GUARD=auto
PDF_DIR=""
PAGE_DIR=""
DOC_TIMEOUT=""
NOTIFY_URL=""

usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --port) PORT="${2:?--port braucht eine Zahl}"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    --no-printer-guard) GUARD=off; shift ;;
    --pdf-dir) PDF_DIR="${2:?--pdf-dir braucht einen Ordner}"; shift 2 ;;
    --page-dir) PAGE_DIR="${2:?--page-dir braucht einen Ordner}"; shift 2 ;;
    --doc-timeout) DOC_TIMEOUT="${2:?--doc-timeout braucht Sekunden}"; shift 2 ;;
    --notify-url) NOTIFY_URL="${2:?--notify-url braucht eine URL}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unbekannte Option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

run() {
  if [ "$DRY" = 1 ]; then echo "[Probelauf] $*"; else "$@"; fi
}
say() { echo "==> $*"; }

if [ "$DRY" = 0 ] && [ "$(id -u)" -ne 0 ]; then
  echo "Bitte mit sudo starten (oder --dry-run fuer einen Probelauf)." >&2
  exit 1
fi

# ---------------------------------------------------------------------------------------------- Deinstallation
if [ "$UNINSTALL" = 1 ]; then
  say "Dienst stoppen und entfernen"
  run systemctl disable --now iriscan-escl 2>/dev/null || true
  run rm -f "$UNIT" "$AVAHI" "$RULES" "$CONF"
  run rm -rf "$PREFIX"
  run systemctl daemon-reload
  run udevadm control --reload-rules
  if id iriscan >/dev/null 2>&1; then run userdel iriscan; fi
  say "Entfernt. Die Pakete (python3-usb, python3-pil, avahi-daemon) bleiben installiert."
  exit 0
fi

# ---------------------------------------------------------------------------------------------- Voraussetzungen
if ! command -v apt-get >/dev/null 2>&1; then
  echo "apt-get nicht gefunden: Das Skript ist fuer Debian/Raspberry Pi OS/MainsailOS gedacht." >&2
  exit 1
fi
for f in src/iriscan.py src/escl_server.py src/scan_cli.py install/99-iriscan.rules install/iriscan-escl.service install/unbind-storage.sh; do
  [ -f "$SRC/$f" ] || { echo "Datei fehlt: $SRC/$f" >&2; exit 1; }
done

say "Pakete pruefen"
missing=()
for p in python3-usb python3-pil avahi-daemon curl; do
  dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p")
done
if [ ${#missing[@]} -gt 0 ]; then
  say "Installiere: ${missing[*]}"
  run apt-get update -qq
  run apt-get install -y "${missing[@]}"
fi

# ---------------------------------------------------------------------------------------------- Port
port_free() { ! ss -ltn "( sport = :$1 )" 2>/dev/null | grep -q LISTEN; }
if [ -z "$PORT" ] && [ -f "$CONF" ]; then
  PORT="$(sed -n 's/^ESCL_PORT=//p' "$CONF" | head -1)"      # bei erneuter Installation den Port behalten
fi
if [ -z "$PORT" ]; then
  for p in $(seq 8095 8115); do
    if port_free "$p"; then PORT="$p"; break; fi
  done
fi
[ -n "$PORT" ] || { echo "Kein freier Port zwischen 8095 und 8115 gefunden (--port angeben)." >&2; exit 1; }
say "Port: $PORT (Port 80 belegt Mainsail, 8080 meist die Webcam von Crowsnest)"

# bereits gesetzte Werte einer fruehren Installation behalten, solange keine Option sie ueberschreibt
conf_get() { [ -f "$CONF" ] && sed -n "s/^$1=//p" "$CONF" | head -1 || true; }
[ -n "$PDF_DIR" ]     || PDF_DIR="$(conf_get ESCL_PDF_DIR)"
[ -n "$PAGE_DIR" ]    || PAGE_DIR="$(conf_get ESCL_PAGE_DIR)"
[ -n "$DOC_TIMEOUT" ] || DOC_TIMEOUT="$(conf_get ESCL_DOC_TIMEOUT)"
[ -n "$NOTIFY_URL" ]  || NOTIFY_URL="$(conf_get ESCL_NOTIFY_URL)"
[ -z "$PDF_DIR" ] || [ -n "$PAGE_DIR" ] || PAGE_DIR=/var/lib/iriscan/inbox

# ---------------------------------------------------------------------------------------------- Benutzer und Dateien
if ! id iriscan >/dev/null 2>&1; then
  say "Systembenutzer iriscan anlegen"
  run useradd --system --no-create-home --shell /usr/sbin/nologin iriscan
fi
if [ -n "$PDF_DIR" ]; then
  say "Ordner fuer den Tastenscan: Seiten $PAGE_DIR, PDFs $PDF_DIR"
  run install -d -m 775 -o iriscan -g iriscan "$PAGE_DIR"
  [ -d "$PDF_DIR" ] || run install -d -m 775 -o iriscan -g iriscan "$PDF_DIR"
  if [ "$DRY" = 0 ] && ! runuser -u iriscan -- test -w "$PDF_DIR"; then
    echo "WARNUNG: Der Benutzer iriscan darf in $PDF_DIR nicht schreiben (bei einem NAS: Mount-Optionen uid/gid oder Freigaberechte pruefen)." >&2
  fi
fi
say "Dateien nach $PREFIX"
run install -d -m 755 "$PREFIX"
run install -m 644 "$SRC/src/iriscan.py" "$PREFIX/iriscan.py"
run install -m 755 "$SRC/src/escl_server.py" "$PREFIX/escl_server.py"
run install -m 755 "$SRC/src/scan_cli.py" "$PREFIX/scan_cli.py"
run install -m 755 "$SRC/install/unbind-storage.sh" "$PREFIX/unbind-storage.sh"

# ---------------------------------------------------------------------------------------------- USB-Zugriff
say "udev-Regel (USB-Zugriff, usb-storage abkoppeln)"
run install -m 644 "$SRC/install/99-iriscan.rules" "$RULES"
run udevadm control --reload-rules
# bereits angeschlossenen Scanner neu bewerten (sonst bleiben die alten Rechte, "Access denied" bis zum Umstecken)
run udevadm trigger --subsystem-match=usb --attr-match=idVendor=0a38
if [ -d /sys/bus/usb/drivers/usb-storage ]; then
  for d in /sys/bus/usb/devices/*; do
    [ -f "$d/idVendor" ] || continue
    if [ "$(cat "$d/idVendor")" = "0a38" ] && [ "$(cat "$d/idProduct")" = "0161" ]; then
      for i in "$d":*; do
        [ -e "$i/driver" ] || continue
        if [ "$(basename "$(readlink "$i/driver")")" = "usb-storage" ]; then
          say "usb-storage von $(basename "$i") abkoppeln"
          if [ "$DRY" = 1 ]; then echo "[Probelauf] echo $(basename "$i") > /sys/bus/usb/drivers/usb-storage/unbind"
          else basename "$i" > /sys/bus/usb/drivers/usb-storage/unbind; fi
        fi
      done
    fi
  done
fi

# ---------------------------------------------------------------------------------------------- Konfiguration
MOON=""
if [ "$GUARD" = auto ] && ss -ltn 2>/dev/null | grep -q ':7125 '; then
  MOON="http://127.0.0.1:7125"
  say "Moonraker gefunden: Scans werden waehrend eines Drucks abgelehnt (Druckerschutz)"
fi
say "Konfiguration $CONF"
if [ "$DRY" = 1 ]; then
  echo "[Probelauf] schreibe $CONF: ESCL_PORT=$PORT ESCL_MOONRAKER=$MOON ESCL_PDF_DIR=$PDF_DIR ESCL_PAGE_DIR=$PAGE_DIR ESCL_DOC_TIMEOUT=$DOC_TIMEOUT ESCL_NOTIFY_URL=$NOTIFY_URL"
else
  {
    echo "# Konfiguration des IRIScan-eSCL-Servers (Dienst neu starten: sudo systemctl restart iriscan-escl)"
    echo "ESCL_PORT=$PORT"
    [ -n "$MOON" ] && echo "ESCL_MOONRAKER=$MOON"
    [ -n "$PDF_DIR" ] && echo "ESCL_PDF_DIR=$PDF_DIR"
    [ -n "$PDF_DIR" ] && echo "ESCL_PAGE_DIR=$PAGE_DIR"
    [ -n "$DOC_TIMEOUT" ] && echo "ESCL_DOC_TIMEOUT=$DOC_TIMEOUT"
    [ -n "$NOTIFY_URL" ] && echo "ESCL_NOTIFY_URL=$NOTIFY_URL"
    true
  } > "$CONF"
fi

# ---------------------------------------------------------------------------------------------- Dienst und Bonjour
say "systemd-Dienst"
run install -m 644 "$SRC/install/iriscan-escl.service" "$UNIT"
run systemctl daemon-reload

say "Bonjour-Dienst (_uscan._tcp) fuer macOS"
run systemctl enable --now avahi-daemon
if [ "$DRY" = 1 ]; then
  echo "[Probelauf] python3 $PREFIX/escl_server.py --avahi-service --port $PORT > $AVAHI"
else
  python3 "$PREFIX/escl_server.py" --avahi-service --port "$PORT" > "$AVAHI.tmp"
  install -m 644 "$AVAHI.tmp" "$AVAHI"
  rm -f "$AVAHI.tmp"
fi
run systemctl enable iriscan-escl
run systemctl restart iriscan-escl

# ---------------------------------------------------------------------------------------------- Selbsttest
if [ "$DRY" = 0 ]; then
  say "Selbsttest"
  ok=0
  for _ in $(seq 1 15); do
    if curl -fs -m 3 "http://127.0.0.1:$PORT/eSCL/ScannerStatus" >/tmp/iriscan-status.xml 2>/dev/null; then ok=1; break; fi
    sleep 1
  done
  if [ "$ok" = 1 ]; then
    grep -o '<scan:AdfState>[^<]*' /tmp/iriscan-status.xml | sed 's/<scan:AdfState>/Einzug: /'
    rm -f /tmp/iriscan-status.xml
    echo
    echo "Fertig. Scanner am Pi anschliessen (falls noch nicht), ein Blatt einlegen und am Mac"
    echo "\"Bildaufnahme\" oder \"Drucker & Scanner\" oeffnen: \"IRIScan Express 4 ($(hostname))\"."
    echo "Status:   systemctl status iriscan-escl      Protokoll: journalctl -u iriscan-escl -f"
  else
    echo "Der Dienst antwortet nicht. Protokoll: journalctl -u iriscan-escl -n 50" >&2
    exit 1
  fi
fi
