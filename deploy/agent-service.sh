#!/usr/bin/env bash
# Услуга (systemd) за агента на клиента (Pi или компютър).
# Сам избира: agent.py (venv, Python 3.10+) или agent_lite.py (системен python3 3.7+, без пакети).
# Агентът трябва да е в звуковата сесия (PipeWire/PulseAudio) на потребителя, който е влязъл
# (kiosk потребителят). Затова услугата върви като ТОЗИ потребител.
#
#   ./deploy/agent-service.sh install              – като текущия потребител (без sudo)
#   sudo ./deploy/agent-service.sh install --user kiosk  – за друг потребител (напр. от root)
#   sudo ./deploy/agent-service.sh install --root  – като root (само без PipeWire/PulseAudio – чист ALSA)
#   ./deploy/agent-service.sh uninstall | status | logs | restart  [--user ИМЕ]
set -euo pipefail
NAME=bg-stt-agent
ROOT=$(cd "$(dirname "$0")/.." && pwd)
CMD=${1:-install}; shift || true
TARGET=""; ASROOT=0
while [ $# -gt 0 ]; do case "$1" in --user) TARGET=$2; shift 2 ;; --root) ASROOT=1; shift ;; *) echo "Непознато: $1"; exit 1 ;; esac; done

# папката на агента: репото (pi-agent/) или разархивиран офлайн пакет (самата папка)
if [ -f "$ROOT/pi-agent/agent.py" ]; then AGENT="$ROOT/pi-agent"; else AGENT="$ROOT"; fi
# Пълен агент (agent.py) – venv с Python 3.10+ и numpy/sounddevice;
# иначе лекият (agent_lite.py) – системният python3 3.7+, само стандартната библиотека.
pick_runner() {
  for p in "$AGENT/venv/bin/python" "$ROOT/venv/bin/python"; do
    if [ -x "$p" ] && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null \
       && "$p" -c 'import numpy, sounddevice, websockets' 2>/dev/null; then
      PY=$p; SCRIPT=agent.py; return
    fi
  done
  if [ -f "$AGENT/agent_lite.py" ]; then
    for p in python3 python; do
      if command -v $p >/dev/null && $p -c 'import sys; sys.exit(sys.version_info < (3, 7))' 2>/dev/null; then
        PY=$(command -v $p); SCRIPT=agent_lite.py; return
      fi
    done
  fi
  echo "!! Няма нито venv за agent.py, нито python3 3.7+ за agent_lite.py" >&2; exit 1
}

if [ "$ASROOT" = 1 ]; then
  MODE=system; RUNAS=root; UNIT=/etc/systemd/system/$NAME.service
elif [ "$(id -u)" = 0 ]; then
  RUNAS=${TARGET:-${SUDO_USER:-}}
  [ -n "$RUNAS" ] && [ "$RUNAS" != root ] || { echo "Като root задай потребителя: --user ИМЕ (или --root)"; exit 1; }
  MODE=system; UNIT=/etc/systemd/system/$NAME.service
else
  MODE=user; RUNAS=$(id -un); UNIT=$HOME/.config/systemd/user/$NAME.service
fi
SC="systemctl"; [ "$MODE" = user ] && SC="systemctl --user"
JC="journalctl -u $NAME"; [ "$MODE" = user ] && JC="journalctl --user -u $NAME"

case "$CMD" in
install)
  pick_runner
  echo "Агент: $SCRIPT с $PY ($($PY --version 2>&1))"
  if [ "$SCRIPT" = agent_lite.py ]; then
    command -v parec >/dev/null || command -v arecord >/dev/null || ls /usr/lib/libasound.so.2* >/dev/null 2>&1 || \
      echo "!! Внимание: няма parec, arecord, нито libasound – агентът няма да може да записва"
  fi
  [ -f "$AGENT/.env" ] || { cp "$AGENT/.env.example" "$AGENT/.env"; echo "Създаден .env – задай STT_SERVER_URL в $AGENT/.env"; }
  mkdir -p "$(dirname "$UNIT")"
  if [ "$MODE" = user ]; then
    cat > "$UNIT" <<UNIT
[Unit]
Description=BG STT агент (микрофон → сървър)
After=pipewire.service pipewire-pulse.service pulseaudio.service

[Service]
WorkingDirectory=$AGENT
ExecStart=$PY $SCRIPT
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
UNIT
  else
    UIDN=$(id -u "$RUNAS")
    AUDIO_ENV=""
    # къде е PulseAudio: сесията на потребителя или системен (system-wide) режим
    if [ -S "/run/user/$UIDN/pulse/native" ] || [ "$RUNAS" != root ]; then
      AUDIO_ENV="Environment=XDG_RUNTIME_DIR=/run/user/$UIDN
Environment=PULSE_SERVER=unix:/run/user/$UIDN/pulse/native"
    elif [ -S /run/pulse/native ] || [ -S /var/run/pulse/native ]; then
      AUDIO_ENV="Environment=PULSE_SERVER=unix:/run/pulse/native"
    fi
    [ -n "$AUDIO_ENV" ] && echo "PulseAudio: $(echo "$AUDIO_ENV" | grep PULSE_SERVER | cut -d= -f3)"
    cat > "$UNIT" <<UNIT
[Unit]
Description=BG STT агент (микрофон → сървър)
# без network-online: на някои системи чака ~2 мин; агентът сам се свързва наново
After=network.target sound.target

[Service]
User=$RUNAS
WorkingDirectory=$AGENT
ExecStart=$PY $SCRIPT
Environment=PYTHONUNBUFFERED=1
$AUDIO_ENV
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
  fi
  $SC daemon-reload
  $SC enable --now "$NAME"
  # без това потребителската услуга спира, когато потребителят излезе
  if [ "$RUNAS" != root ]; then
    loginctl enable-linger "$RUNAS" 2>/dev/null || sudo loginctl enable-linger "$RUNAS" 2>/dev/null || \
      echo "(за автостарт без вход: sudo loginctl enable-linger $RUNAS)"
  fi
  sleep 2
  $SC --no-pager --lines=5 status "$NAME" || true
  echo; echo "Готово ($MODE, потребител $RUNAS). Лог: $JC -f"
  ;;
uninstall)
  $SC disable --now "$NAME" 2>/dev/null || true
  rm -f "$UNIT"; $SC daemon-reload; echo "Премахната."
  ;;
status)  $SC --no-pager status "$NAME" ;;
logs)    $JC -f ;;
restart) $SC restart "$NAME" && echo "Рестартиран." ;;
*) echo "Употреба: $0 install|uninstall|status|logs|restart [--user ИМЕ | --root]"; exit 1 ;;
esac
