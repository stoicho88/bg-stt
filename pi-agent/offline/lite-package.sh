#!/usr/bin/env bash
# Малък пакет с лекия агент (agent_lite.py) – за стари устройства с Python 3.7+.
# Няма зависимости: само стандартната библиотека + parec/paplay (PulseAudio) или arecord/aplay (ALSA).
#   ./lite-package.sh  →  bg-stt-agent-lite.tar.gz
set -euo pipefail
cd "$(dirname "$0")"
AGENT=$(cd .. && pwd)
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
D="$TMP/bg-stt-agent"
mkdir -p "$D/deploy" "$D/frontend"
cp "$AGENT"/{agent_lite.py,alsa_ctypes.py,bt_ctl.py,pulse_select.py,settings.py,.env.example} "$D/"
cp "$AGENT/../deploy/agent-service.sh" "$D/deploy/"
cp "$AGENT/../frontend/"* "$D/frontend/"
tar czf bg-stt-agent-lite.tar.gz -C "$TMP" bg-stt-agent
echo "Готово: $(pwd)/bg-stt-agent-lite.tar.gz ($(du -h bg-stt-agent-lite.tar.gz | cut -f1))"
echo "На устройството:  tar xzf bg-stt-agent-lite.tar.gz && cd bg-stt-agent && nano .env && ./deploy/agent-service.sh install --root"
