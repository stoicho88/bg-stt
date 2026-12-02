#!/usr/bin/env bash
# Инсталира агента БЕЗ интернет от папката offline/ (създадена с download.sh).
#   ./offline/install.sh            – системни пакети (ако ги има) + venv + Python пакети
#   ./offline/install.sh --service  – и systemd услуга (виж deploy/agent-service.sh)
set -euo pipefail
cd "$(dirname "$0")/.."
AGENT=$(pwd)
OFF="$AGENT/offline"
echo "Пакет: $(cat "$OFF/BUILD" 2>/dev/null || echo '?')  |  тази машина: $(uname -m)"
PKG_ARCH=$(awk '{print $1}' "$OFF/BUILD" 2>/dev/null || true)
case "$(uname -m)" in armv7l) HERE_ARCH=armv7h ;; *) HERE_ARCH=$(uname -m) ;; esac
if [ -n "$PKG_ARCH" ] && [ "$PKG_ARCH" != "$HERE_ARCH" ]; then
  echo "!! Пакетът е за $PKG_ARCH, а това устройство е $(uname -m)."
  echo "   Направи го наново на компютъра с интернет:  ARCH_REPO=$HERE_ARCH ./download.sh"
  exit 1
fi

if ls "$OFF"/pkgs/*.pkg.tar.* >/dev/null 2>&1 && command -v pacman >/dev/null; then
  echo "== Системни пакети (без интернет) – само липсващите или по-старите"
  NEED=()
  for f in "$OFF"/pkgs/*.pkg.tar.*; do
    read -r name ver < <(pacman -Qp "$f" 2>/dev/null) || continue
    have=$(pacman -Q "$name" 2>/dev/null | awk '{print $2}' || true)
    if [ -z "$have" ]; then NEED+=("$f"); echo "  + $name $ver"
    elif [ "$(vercmp "$have" "$ver")" -lt 0 ]; then NEED+=("$f"); echo "  ↑ $name $have → $ver"
    fi                                   # същата или по-нова версия → пропуска (без връщане назад)
  done
  if [ ${#NEED[@]} -gt 0 ]; then
    sudo pacman -U --noconfirm "${NEED[@]}" || {
      echo "!! pacman отказа – обикновено липсва зависимост, която е в базата на Arch."
      echo "   Свали пакета наново с всички библиотеки: ARCH_FULL=1 ./offline/download.sh"; exit 1; }
  else
    echo "  всичко вече е инсталирано"
  fi
fi

PY=$(command -v python3 || command -v python) || { echo "!! Няма Python – пакетът трябва да съдържа python"; exit 1; }
echo "== Python среда ($($PY --version)) – numpy/cffi/websockets от системата, sounddevice от пакета"
rm -rf "$AGENT/venv"
$PY -m venv --system-site-packages --without-pip "$AGENT/venv"
SITE=$("$AGENT/venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
for w in "$OFF"/wheels/*.whl; do       # чист Python пакет = zip → разархивиране, без pip
  "$AGENT/venv/bin/python" -c "import zipfile,sys; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" "$w" "$SITE"
done
"$AGENT/venv/bin/python" -c "import numpy, websockets, sounddevice; print('OK: numpy', numpy.__version__, '| websockets', websockets.__version__, '| sounddevice', sounddevice.__version__)" \
  || { echo "!! Проверката не мина – виж грешката горе"; exit 1; }

[ -f "$AGENT/.env" ] || { cp "$AGENT/.env.example" "$AGENT/.env"; echo "Създаден .env – задай STT_SERVER_URL"; }

if [ "${1:-}" = "--service" ]; then
  shift
  "$AGENT/deploy/agent-service.sh" install "$@"
fi
echo "Готово. Ръчно пускане: $AGENT/venv/bin/python $AGENT/agent.py"
