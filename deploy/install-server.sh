#!/usr/bin/env bash
# Инсталира BG STT сървъра в /opt/bg-stt като systemd услуга.
# Употреба:  sudo ./deploy/install-server.sh [cuda|cpu]
set -euo pipefail

DEVICE="${1:-cuda}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DST=/opt/bg-stt

id stt &>/dev/null || useradd -r -m -d "$DST" -s /usr/sbin/nologin stt
mkdir -p "$DST" /var/lib/bg-stt/segments
cp -r "$SRC/server" "$DST/"
chown -R stt:stt "$DST" /var/lib/bg-stt

sudo -u stt python3 -m venv "$DST/venv"
sudo -u stt "$DST/venv/bin/pip" install -q --upgrade pip
sudo -u stt "$DST/venv/bin/pip" install -q fastapi "uvicorn[standard]" numpy
if [ "$DEVICE" = "cuda" ]; then
  sudo -u stt "$DST/venv/bin/pip" install -q "onnx-asr[gpu,hub]"
else
  sudo -u stt "$DST/venv/bin/pip" install -q "onnx-asr[cpu,hub]"
fi

if [ ! -f "$DST/server/.env" ]; then
  cp "$DST/server/.env.example" "$DST/server/.env"
  sed -i "s/^STT_DEVICE=.*/STT_DEVICE=$DEVICE/" "$DST/server/.env"
  [ "$DEVICE" = "cpu" ] && sed -i "s/^ASR_QUANT=.*/ASR_QUANT=int8/" "$DST/server/.env"
  chown stt:stt "$DST/server/.env"
fi

cp "$SRC/deploy/bg-stt-server.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now bg-stt-server

echo "Готово. Първото пускане сваля модела – следи с: journalctl -u bg-stt-server -f"
echo "Проверка: curl http://localhost:8000/health"
