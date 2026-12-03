#!/usr/bin/env bash
# Инсталация БЕЗ интернет на Raspberry Pi (Pirintex, Arch ARM 2019): Bluetooth + агент като услуга.
#
#   ./install-all.sh --server ws://192.168.2.214:8000/ws/stt --station pi-2
#   ./install-all.sh --server … --station … --no-bluetooth     # само агентът (USB микрофон през ALSA)
#   ./install-all.sh … --usb-bt          # само USB Bluetooth донгъл (изключва вградения; нужен е рестарт)
#   ./install-all.sh … --feedback beep                          # звукови сигнали (по подразбиране: off)
#   ./install-all.sh uninstall                                   # премахва всичко
set -euo pipefail
cd "$(dirname "$0")"
HERE=$(pwd)
[ "$(id -u)" = 0 ] || { echo "Пусни като root"; exit 1; }
AGENT_DIR=/opt/bg-stt-agent
SERVER=""; STATION=""; BT=1; FEEDBACK=off; USBBT=0
while [ $# -gt 0 ]; do
  case "$1" in
    --server) SERVER=$2; shift 2 ;;
    --station) STATION=$2; shift 2 ;;
    --no-bluetooth) BT=0; shift ;;
    --usb-bt) USBBT=1; shift ;;
    --feedback) FEEDBACK=$2; shift 2 ;;
    uninstall)
      [ -x "$AGENT_DIR/deploy/agent-service.sh" ] && "$AGENT_DIR/deploy/agent-service.sh" uninstall --root || true
      (cd bluetooth && ./install.sh uninstall) || true
      rm -rf "$AGENT_DIR"; echo "Всичко е премахнато."; exit 0 ;;
    *) echo "Непознато: $1"; exit 1 ;;
  esac
done
echo "bg-stt офлайн пакет $(cat VERSION 2>/dev/null)  |  $(uname -m)  |  Python $(python3 -V 2>&1 | cut -d' ' -f2)"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 7))' || { echo "!! Нужен е python3 3.7+"; exit 1; }

echo; echo "######## Агент → $AGENT_DIR"
mkdir -p "$AGENT_DIR"
[ -f "$AGENT_DIR/.env" ] && cp "$AGENT_DIR/.env" /tmp/bg-stt-agent.env.bak
cp -r agent/. "$AGENT_DIR/"
if [ -f /tmp/bg-stt-agent.env.bak ]; then
  cp /tmp/bg-stt-agent.env.bak "$AGENT_DIR/.env"; echo "Запазен съществуващият .env"
else
  cp "$AGENT_DIR/.env.example" "$AGENT_DIR/.env"
fi
setenv() { grep -q "^$1=" "$AGENT_DIR/.env" && sed -i "s|^$1=.*|$1=$2|" "$AGENT_DIR/.env" || echo "$1=$2" >> "$AGENT_DIR/.env"; }
[ -n "$SERVER" ] && setenv STT_SERVER_URL "$SERVER"
[ -n "$STATION" ] && setenv STATION_ID "$STATION"
setenv FEEDBACK "$FEEDBACK"
grep -E "^(STT_SERVER_URL|STATION_ID|FEEDBACK)=" "$AGENT_DIR/.env"

if [ "$BT" = 1 ] && [ -d firmware ]; then
  echo; echo "######## Firmware за USB Bluetooth донгли → /usr/lib/firmware"
  (cd firmware && find . -type f | while read -r f; do
     install -D -m 644 "$f" "/usr/lib/firmware/${f#./}"; echo "  ${f#./}"; done)
fi
if [ "$BT" = 1 ]; then
  echo; echo "######## Bluetooth (BlueZ + PulseAudio от Debian, /opt/bg-bt)"
  (cd bluetooth && ./install.sh)
  [ "$USBBT" = 1 ] && "$HERE/onboard-bt.sh" off
else
  setenv BLUETOOTH off
fi

echo; echo "######## Услуга на агента"
"$AGENT_DIR/deploy/agent-service.sh" install --root
sleep 4

echo; echo "######## Проверка"
for s in bg-stt-agent $( [ "$BT" = 1 ] && echo bg-bluetooth bg-pulseaudio ); do
  printf '  %-15s %s\n' "$s" "$(systemctl is-active "$s")"
done
journalctl -u bg-stt-agent -n 8 --no-pager -o cat 2>/dev/null | grep -E "Лек агент|Микрофон|Свързан|Bluetooth|не е достъпен" || true
echo
echo "Готово. Лог на агента: journalctl -u bg-stt-agent -f"
[ "$USBBT" = 1 ] && echo "!! Вграденият Bluetooth е изключен – рестартирай (reboot), за да остане само донгълът."
echo "Промяна на настройките: nano $AGENT_DIR/.env && systemctl restart bg-stt-agent"
