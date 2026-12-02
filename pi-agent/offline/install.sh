#!/usr/bin/env bash
# Инсталира агента БЕЗ интернет от папката offline/ (създадена с download.sh).
#   ./offline/install.sh            – системни пакети (ако ги има) + venv + Python пакети
#   ./offline/install.sh --service  – и systemd услуга (виж deploy/agent-service.sh)
set -euo pipefail
cd "$(dirname "$0")/.."
AGENT=$(pwd)
OFF="$AGENT/offline"
echo "Пакет: $(cat "$OFF/BUILD" 2>/dev/null || echo '?')  |  тази машина: $(uname -m)"

if ls "$OFF"/pkgs/*.pkg.tar.* >/dev/null 2>&1 && command -v pacman >/dev/null; then
  echo "== Системни пакети (без интернет) – само липсващите или по-старите"
  NEED=()
  for f in "$OFF"/pkgs/*.pkg.tar.*; do
    read -r name ver < <(pacman -Qp "$f" 2>/dev/null) || continue
    have=$(pacman -Q "$name" 2>/dev/null | awk '{print $2}')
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

PY=$(command -v python3 || command -v python)
PYVER=$($PY -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')
BUILT=$(awk '{print $2}' "$OFF/BUILD" 2>/dev/null | sed 's/python//')
if [ -n "$BUILT" ] && [ "$BUILT" != "$PYVER" ]; then
  echo "!! Пакетите са за Python $BUILT, а тук е $PYVER – свали ги отново: ./download.sh $PYVER"; exit 1
fi

echo "== Python среда ($PY $PYVER)"
$PY -m venv "$AGENT/venv"
"$AGENT/venv/bin/python" -m pip install --no-index --find-links "$OFF/wheels" --upgrade pip >/dev/null 2>&1 || true
"$AGENT/venv/bin/python" -m pip install --no-index --find-links "$OFF/wheels" -r "$AGENT/requirements.txt"
"$AGENT/venv/bin/python" -c "import numpy, sounddevice, websockets; print('OK: numpy', numpy.__version__, '| sounddevice', sounddevice.__version__, '| websockets', websockets.__version__)"

[ -f "$AGENT/.env" ] || { cp "$AGENT/.env.example" "$AGENT/.env"; echo "Създаден .env – задай STT_SERVER_URL"; }

if [ "${1:-}" = "--service" ]; then
  shift
  "$AGENT/deploy/agent-service.sh" install "$@"
fi
echo "Готово. Ръчно пускане: $AGENT/venv/bin/python $AGENT/agent.py"
