#!/usr/bin/env bash
# Сваля ВСИЧКО за агента в една папка и прави архив за инсталация без интернет.
#
#   ./download.sh                 # от всяка машина с интернет (напр. Ubuntu) – за 64-битово Pi (aarch64)
#   ARCH_REPO=armv7h ./download.sh# за 32-битово Pi (uname -m → armv7l)
#   SKIP_ARCH=1 ./download.sh     # без системните пакети (ако на Pi вече ги има)
#
# Резултат: bg-stt-agent-offline.tar.gz → копира се на Pi-то → tar xzf … && cd bg-stt-agent && ./offline/install.sh
set -euo pipefail
cd "$(dirname "$0")"
HERE=$(pwd)
AGENT=$(cd .. && pwd)

# Временна среда с работещ pip (системният pip може да е стар/повреден, а uv среди нямат pip)
PYBIN=""
for c in "${PYTHON:-}" "$AGENT/../venv/bin/python" python3.13 python3.12 python3.11 python3.10 python3; do
  [ -n "$c" ] && command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys, venv; sys.exit(sys.version_info < (3, 8))' 2>/dev/null \
    && { PYBIN=$c; break; }
done
[ -z "$PYBIN" ] && { echo "Няма подходящ Python (3.8+)"; exit 1; }
DLV=$(mktemp -d)
trap 'rm -rf "$DLV"' EXIT
"$PYBIN" -m venv "$DLV" >/dev/null
DPY="$DLV/bin/python"
"$DPY" -m pip install -q --upgrade pip 2>/dev/null || true
echo "Ползвам $("$DPY" --version) за свалянето"

PYVER="${1:-}"
ARCH_REPO="${ARCH_REPO:-aarch64}"
case "$ARCH_REPO" in aarch64) ARCH=aarch64 ;; armv7h) ARCH=armv7l ;; *) ARCH="$ARCH_REPO" ;; esac
ARCH="${PLATFORM:-$ARCH}"

if [ "${SKIP_ARCH:-0}" != "1" ]; then
  echo "== Системни пакети на Arch Linux ARM ($ARCH_REPO): python portaudio libpulse espeak-ng alsa-utils"
  "$DPY" fetch_arch.py --arch "$ARCH_REPO" ${ARCH_MIRROR:+--mirror "$ARCH_MIRROR"} ${ARCH_FULL:+--full}
  [ -z "$PYVER" ] && [ -s pkgs/PYVER ] && PYVER=$(cat pkgs/PYVER)
fi


rm -rf wheels && mkdir -p wheels
echo "== Python: sounddevice (чист Python – за всяка архитектура; numpy/cffi/websockets са пакети на Arch)"
"$DPY" -m pip download sounddevice -d wheels --no-deps --only-binary=:all: -q

echo "== Архив"
OUT="$HERE/bg-stt-agent-offline.tar.gz"
TMP=$(mktemp -d)
mkdir -p "$TMP/bg-stt-agent"
cp -r "$AGENT"/*.py "$AGENT/requirements.txt" "$AGENT/.env.example" "$TMP/bg-stt-agent/"
mkdir -p "$TMP/bg-stt-agent/offline" "$TMP/bg-stt-agent/frontend" "$TMP/bg-stt-agent/deploy"
cp -r wheels install.sh "$TMP/bg-stt-agent/offline/"
[ -d pkgs ] && cp -r pkgs "$TMP/bg-stt-agent/offline/"
cp "$AGENT/../frontend/"* "$TMP/bg-stt-agent/frontend/" 2>/dev/null || true
cp "$AGENT/../deploy/agent-service.sh" "$TMP/bg-stt-agent/deploy/"
echo "$ARCH_REPO python${PYVER:-?} $(date +%F)" > "$TMP/bg-stt-agent/offline/BUILD"
tar czf "$OUT" -C "$TMP" bg-stt-agent && rm -rf "$TMP"
echo
ls wheels | sed 's/^/  /'
[ -d pkgs ] && ls pkgs | sed 's/^/  /'
echo "Готово: $OUT ($(du -h "$OUT" | cut -f1))"
echo "На Pi:  tar xzf bg-stt-agent-offline.tar.gz && cd bg-stt-agent && ./offline/install.sh"
