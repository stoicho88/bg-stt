#!/usr/bin/env bash
# Услуга (systemd) за STT сървъра – пуска се от папката на проекта, с неговата venv.
#   sudo ./deploy/server-service.sh install [--user ИМЕ]   – създава и пуска (по подразбиране като root)
#   sudo ./deploy/server-service.sh uninstall
#   ./deploy/server-service.sh status | logs | restart
set -euo pipefail
NAME=bg-stt-server
UNIT=/etc/systemd/system/$NAME.service
ROOT=$(cd "$(dirname "$0")/.." && pwd)
CMD=${1:-install}; shift || true
RUNAS=root
while [ $# -gt 0 ]; do case "$1" in --user) RUNAS=$2; shift 2 ;; *) echo "Непознато: $1"; exit 1 ;; esac; done

find_python() {
  for p in "$ROOT/venv/bin/python" "$ROOT/server/venv/bin/python"; do
    [ -x "$p" ] && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 10))' && { echo "$p"; return; }
  done
  echo "!! Няма venv с Python 3.10+ в $ROOT/venv (виж README – инсталация на сървъра)" >&2; exit 1
}

case "$CMD" in
install)
  [ "$(id -u)" = 0 ] || { echo "Пусни със sudo"; exit 1; }
  PY=$(find_python)
  "$PY" -c 'import fastapi, uvicorn, numpy' || { echo "!! Във venv липсват пакети (fastapi, uvicorn…)"; exit 1; }
  [ -f "$ROOT/server/.env" ] || { cp "$ROOT/server/.env.example" "$ROOT/server/.env"; echo "Създаден server/.env от примера – прегледай го"; }
  mkdir -p /var/lib/bg-stt && chown "$RUNAS" /var/lib/bg-stt
  cat > "$UNIT" <<UNIT
[Unit]
Description=BG STT сървър (разпознаване на реч)
After=network-online.target
Wants=network-online.target

[Service]
User=$RUNAS
WorkingDirectory=$ROOT/server
ExecStart=$PY app.py
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=3
# Chrome двигателят пуска браузър – по-дълго спиране
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable --now "$NAME"
  sleep 2
  systemctl --no-pager --lines=5 status "$NAME" || true
  echo
  echo "Готово. Лог: journalctl -u $NAME -f   |   проверка: curl localhost:8000/health"
  ;;
uninstall)
  systemctl disable --now "$NAME" 2>/dev/null || true
  rm -f "$UNIT"; systemctl daemon-reload; echo "Премахната."
  ;;
status)  systemctl --no-pager status "$NAME" ;;
logs)    journalctl -u "$NAME" -f ;;
restart) systemctl restart "$NAME" && echo "Рестартиран." ;;
*) echo "Употреба: $0 install|uninstall|status|logs|restart [--user ИМЕ]"; exit 1 ;;
esac
