#!/usr/bin/env bash
# Сваля Bluetooth (BlueZ + PulseAudio + pulseaudio-bluetooth) за СТАРО устройство без интернет,
# от архива на Arch Linux ARM – от датата, която съвпада с инсталираните версии.
#
#   1) на устройството:  pacman -Q > /home/alarm/installed.txt
#   2) тук:              scp alarm@IP:/home/alarm/installed.txt .
#                        ./download-bluetooth.sh installed.txt            # сама намира датата
#                        ./download-bluetooth.sh installed.txt 2019/03/01 # или с дадена дата
#   3) копира се bg-stt-bluetooth-offline.tar.gz на устройството → ./install-bluetooth.sh
set -euo pipefail
cd "$(dirname "$0")"
HERE=$(pwd)
INST=${1:?"подай installed.txt (pacman -Q от устройството)"}
INST=$(realpath "$INST")
DATE=${2:-}
ARCH=${ARCH_REPO:-armv7h}
ARCHIVE=${ARCHIVE:-http://tardis.tiny-vps.com/aarm/repos}

PY=python3
for c in "$HERE/../../venv/bin/python" python3.13 python3.12 python3.11 python3.10 python3; do
  command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null && { PY=$c; break; }
done

if [ -z "$DATE" ]; then
  echo "== Търся датата в архива, която съвпада с устройството (може да отнеме минута)…"
  "$PY" find_snapshot.py "$INST" --arch "$ARCH" --archive "$ARCHIVE" | tee /tmp/bg-stt-snapshot.log >&2
  DATE=$(tail -1 /tmp/bg-stt-snapshot.log)
  [[ "$DATE" =~ ^[0-9]{4}/[0-9]{2}/[0-9]{2}$ ]] || exit 1
fi
echo "== Дата: $DATE"

rm -rf bt-pkgs
"$PY" fetch_arch.py --arch "$ARCH" --mirror "$ARCHIVE/$DATE" --installed "$INST" --out "$HERE/bt-pkgs" \
  bluez bluez-libs bluez-utils pulseaudio pulseaudio-bluetooth

TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
D="$TMP/bg-stt-bluetooth"
mkdir -p "$D"
cp -r bt-pkgs "$D/pkgs"
cp bluetooth/* "$D/"
echo "$ARCH $DATE" > "$D/BUILD"
tar czf bg-stt-bluetooth-offline.tar.gz -C "$TMP" bg-stt-bluetooth
echo
echo "Готово: $HERE/bg-stt-bluetooth-offline.tar.gz ($(du -h bg-stt-bluetooth-offline.tar.gz | cut -f1))"
echo "На устройството:  tar xzf bg-stt-bluetooth-offline.tar.gz && cd bg-stt-bluetooth && ./install-bluetooth.sh"
