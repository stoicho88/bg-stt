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

cp install-all.sh onboard-bt.sh "$P/"
(cd "$ROOT" && git log -1 --format='%h %ci' 2>/dev/null || date) > "$P/VERSION"
tar czf bg-stt-pirintex-offline.tar.gz -C "$TMP" bg-stt-pirintex
echo
echo "Готово: $HERE/bg-stt-pirintex-offline.tar.gz ($(du -h bg-stt-pirintex-offline.tar.gz | cut -f1))"
echo "Копиране:  scp bg-stt-pirintex-offline.tar.gz alarm@IP:~/"
echo "На Pi-то (root):"
echo "  cd /home/alarm && tar xzf bg-stt-pirintex-offline.tar.gz && cd bg-stt-pirintex"
echo "  ./install-all.sh --server ws://IP_НА_СЪРВЪРА:8000/ws/stt --station pi-2"
