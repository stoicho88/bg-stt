#!/usr/bin/env bash
# Сглобява ИЗЦЯЛО ОФЛАЙН пакет за Raspberry Pi на Pirintex (Arch ARM 2019, armv7h, Python 3.7):
# лекият агент + Bluetooth (BlueZ 5.50 / PulseAudio 12.2 от Debian buster) + инсталатор.
# Пуска се на компютър с интернет:   ./make-pirintex-package.sh   →  bg-stt-pirintex-offline.tar.gz
set -euo pipefail
cd "$(dirname "$0")"
HERE=$(pwd); AG=$(cd .. && pwd); ROOT=$(cd ../.. && pwd)
PY=python3
for c in "$ROOT/venv/bin/python" python3.13 python3.12 python3.11 python3.10 python3; do
  command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 7))' 2>/dev/null && { PY=$c; break; }
done
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
P="$TMP/bg-stt-pirintex"
mkdir -p "$P/agent/deploy" "$P/agent/frontend" "$P/bluetooth"

echo "== 1. Bluetooth: пакети от Debian buster (armhf)"
"$PY" bt-debian/deb_bundle.py --out "$TMP/bg-bt"
tar czf "$P/bluetooth/opt-bg-bt.tar.gz" -C "$TMP/bg-bt" .
cp bt-debian/{install.sh,deb_bundle.py,bg-bluetooth.service,bg-pulseaudio.service,bg-system.pa,pulseaudio-dbus.conf,agent-pulse.conf} "$P/bluetooth/"

echo "== 2. Агент (лек, Python 3.7, без зависимости)"
cp "$AG"/{agent_lite.py,alsa_ctypes.py,bt_ctl.py,pulse_select.py,settings.py,.env.example} "$P/agent/"
cp "$ROOT/deploy/agent-service.sh" "$P/agent/deploy/"
cp "$ROOT/frontend/"* "$P/agent/frontend/"

echo "== 3. Firmware за USB Bluetooth донгли (TP-Link UB500 / RTL8761BU, ASUS BT400 / BCM20702A1)"
mkdir -p "$P/firmware/rtl_bt" "$P/firmware/brcm"
fw() {   # fw ПЪТ URL… – от /lib/firmware на този компютър или от интернет
  local rel=$1; shift
  for src in "/lib/firmware/$rel" "/usr/lib/firmware/$rel"; do
    [ -f "$src" ] && { cp "$src" "$P/firmware/$rel"; echo "  $rel (локално)"; return; }
  done
  for u in "$@"; do
    curl -sSfL -o "$P/firmware/$rel" "$u" 2>/dev/null && { echo "  $rel ($u)"; return; }
  done
  echo "  !! $rel не е намерен"; rm -f "$P/firmware/$rel"
}
LF=https://raw.githubusercontent.com/endlessm/linux-firmware/master
fw rtl_bt/rtl8761bu_fw.bin "$LF/rtl_bt/rtl8761bu_fw.bin"
fw rtl_bt/rtl8761bu_config.bin "$LF/rtl_bt/rtl8761bu_config.bin"
fw rtl_bt/rtl8761b_fw.bin "$LF/rtl_bt/rtl8761b_fw.bin"
fw rtl_bt/rtl8761b_config.bin "$LF/rtl_bt/rtl8761b_config.bin"
fw brcm/BCM20702A1-0b05-17cb.hcd \
  https://raw.githubusercontent.com/winterheart/broadcom-bt-firmware/master/brcm/BCM20702A1-0b05-17cb.hcd

cp install-all.sh onboard-bt.sh "$P/"
(cd "$ROOT" && git log -1 --format='%h %ci' 2>/dev/null || date) > "$P/VERSION"
tar czf bg-stt-pirintex-offline.tar.gz -C "$TMP" bg-stt-pirintex
echo
echo "Готово: $HERE/bg-stt-pirintex-offline.tar.gz ($(du -h bg-stt-pirintex-offline.tar.gz | cut -f1))"
echo "Копиране:  scp bg-stt-pirintex-offline.tar.gz alarm@IP:~/"
echo "На Pi-то (root):"
echo "  cd /home/alarm && tar xzf bg-stt-pirintex-offline.tar.gz && cd bg-stt-pirintex"
echo "  ./install-all.sh --server ws://IP_НА_СЪРВЪРА:8000/ws/stt --station pi-2"
