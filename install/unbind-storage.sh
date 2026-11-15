#!/bin/sh
# Koppelt den Kernel-Treiber usb-storage vom IRIScan Express 4 (0a38:0161) ab, falls er das Interface belegt.
# Wird vor jedem Start des Dienstes als root ausgefuehrt (die udev-Regel allein greift beim Booten nicht zuverlaessig).
for d in /sys/bus/usb/devices/*; do
  [ -f "$d/idVendor" ] || continue
  [ "$(cat "$d/idVendor")" = "0a38" ] && [ "$(cat "$d/idProduct")" = "0161" ] || continue
  for i in "$d":*; do
    [ -e "$i/driver" ] || continue
    if [ "$(basename "$(readlink "$i/driver")")" = "usb-storage" ]; then
      basename "$i" > /sys/bus/usb/drivers/usb-storage/unbind
    fi
  done
done
exit 0
