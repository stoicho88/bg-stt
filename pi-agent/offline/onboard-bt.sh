#!/usr/bin/env bash
# Вграденият Bluetooth на Raspberry Pi – изключване (ползва се само USB донгъл) или връщане.
#
#   ./onboard-bt.sh off      # dtoverlay=pi3-disable-bt в /boot/config.txt + BT_CONTROLLER=usb; нужен е рестарт
#   ./onboard-bt.sh on       # връща вградения (маха реда), BT_CONTROLLER=auto
#   ./onboard-bt.sh status
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Пусни като root"; exit 1; }
CFG=/boot/config.txt
LINE="dtoverlay=pi3-disable-bt"            # име от firmware-а на Pi 3 (по-новите приемат и disable-bt)
ENVS=$(ls /opt/bg-stt-agent/.env /home/*/bg-stt-agent/.env 2>/dev/null || true)
setenv() {
  for e in $ENVS; do
    grep -q "^BT_CONTROLLER=" "$e" && sed -i "s|^BT_CONTROLLER=.*|BT_CONTROLLER=$1|" "$e" || echo "BT_CONTROLLER=$1" >> "$e"
    echo "  $e: BT_CONTROLLER=$1"
  done
}
show() {
  echo "config.txt: $(grep -E '^\s*dtoverlay=(pi3-)?disable-bt' $CFG 2>/dev/null || echo 'вграденият е включен')"
  for h in /sys/class/bluetooth/hci*; do
    [ -e "$h" ] || continue
    case "$(readlink -f "$h/device")" in *usb*) k="USB донгъл" ;; *) k="вграден" ;; esac
    echo "  $(basename "$h"): $k"
  done
  for e in $ENVS; do echo "  $e: $(grep '^BT_CONTROLLER=' "$e" || echo 'BT_CONTROLLER=auto (по подразбиране)')"; done
}
[ -f "$CFG" ] || { echo "Няма $CFG (/boot не е монтиран?)"; exit 1; }
case "${1:-status}" in
off)
  ls /boot/overlays/pi3-disable-bt.dtbo /boot/overlays/disable-bt.dtbo 2>/dev/null | head -1 | grep -q . || \
    echo "!! Внимание: не намирам /boot/overlays/(pi3-)disable-bt.dtbo"
  [ -f /boot/overlays/pi3-disable-bt.dtbo ] || { [ -f /boot/overlays/disable-bt.dtbo ] && LINE="dtoverlay=disable-bt"; }
  if grep -qE '^\s*dtoverlay=(pi3-)?disable-bt' "$CFG"; then
    echo "Вече е изключен в $CFG"
  else
    cp "$CFG" "$CFG.bak-bt"
    printf '\n# bg-stt: само USB Bluetooth донгъл\n%s\n' "$LINE" >> "$CFG"
    echo "Добавено в $CFG: $LINE  (резервно копие: $CFG.bak-bt)"
  fi
  setenv usb
  echo "Рестартирай Pi-то (reboot). След това: ./onboard-bt.sh status – трябва да остане само USB донгъл."
  echo "Слушалките, сдвоени с вградения, се сдвояват наново през донгъла."
  ;;
on)
  sed -i -e '/^# bg-stt: само USB Bluetooth донгъл$/d' -e '/^\s*dtoverlay=\(pi3-\)\?disable-bt\s*$/d' "$CFG"
  setenv auto
  echo "Вграденият Bluetooth ще се върне след рестарт (reboot)."
  ;;
status) show ;;
*) echo "Употреба: $0 off|on|status"; exit 1 ;;
esac
