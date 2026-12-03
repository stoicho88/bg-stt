#!/usr/bin/env bash
# Инсталира и настройва Bluetooth слушалки БЕЗ интернет (BlueZ + PulseAudio в системен режим).
# Пуска се като root на устройството:  ./install-bluetooth.sh
# Направи копие на SD картата преди това!
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "Пусни като root"; exit 1; }
echo "Пакет: $(cat BUILD 2>/dev/null || echo 'без пакети – само настройка')  |  устройство: $(uname -m)"

for p in bluez bluez-utils pulseaudio pulseaudio-bluetooth; do
  pacman -Q "$p" >/dev/null 2>&1 || [ -d pkgs ] || { echo "!! Липсва $p – инсталирай го (pacman -S --needed $p) или ползвай пакета с pkgs/"; exit 1; }
done

echo "== Пакети (само липсващите или по-старите – без връщане назад)"
NEED=()
shopt -s nullglob
for f in pkgs/*.pkg.tar.*; do
  case "$f" in *.sig) continue ;; esac
  read -r name ver < <(pacman -Qp "$f" 2>/dev/null) || continue
  have=$(pacman -Q "$name" 2>/dev/null | awk '{print $2}' || true)
  if [ -z "$have" ]; then NEED+=("$f"); echo "  + $name $ver"
  elif [ "$(vercmp "$have" "$ver")" -lt 0 ]; then NEED+=("$f"); echo "  ↑ $name $have → $ver"
  fi
done
if [ ${#NEED[@]} -gt 0 ]; then
  pacman -U --noconfirm "${NEED[@]}"
else
  echo "  всичко вече е инсталирано"
fi

echo "== BlueZ: включване при старт"
if [ -f /etc/bluetooth/main.conf ]; then
  if grep -q '^\[Policy\]' /etc/bluetooth/main.conf; then
    sed -i '/^\[Policy\]/,/^\[/{s/^#\?AutoEnable=.*/AutoEnable=true/}' /etc/bluetooth/main.conf
    grep -q '^AutoEnable=true' /etc/bluetooth/main.conf || sed -i '/^\[Policy\]/a AutoEnable=true' /etc/bluetooth/main.conf
  else
    printf '\n[Policy]\nAutoEnable=true\n' >> /etc/bluetooth/main.conf
  fi
fi
rfkill unblock bluetooth || true

echo "== PulseAudio в системен режим (за агента, който върви като root)"
cp pulse-bt.pa /etc/pulse/bg-stt-bt.pa
grep -q 'bg-stt-bt.pa' /etc/pulse/system.pa || echo '.include /etc/pulse/bg-stt-bt.pa' >> /etc/pulse/system.pa
# локалният сокет без удостоверяване (само за процеси на устройството)
sed -i 's/^load-module module-native-protocol-unix$/load-module module-native-protocol-unix auth-anonymous=1/' /etc/pulse/system.pa
cp pulseaudio-dbus.conf /etc/dbus-1/system.d/bg-stt-pulseaudio-bluetooth.conf
id pulse >/dev/null 2>&1 && usermod -a -G lp,audio pulse 2>/dev/null || true
cp pulseaudio-system.service /etc/systemd/system/
# агентът: да ползва системния PulseAudio
mkdir -p /etc/systemd/system/bg-stt-agent.service.d
cp agent-pulse.conf /etc/systemd/system/bg-stt-agent.service.d/pulse.conf

systemctl daemon-reload
systemctl reload dbus 2>/dev/null || true
systemctl enable --now bluetooth
systemctl enable --now pulseaudio-system
sleep 2
systemctl restart bg-stt-agent 2>/dev/null || true

echo
echo "== Проверка"
systemctl is-active bluetooth pulseaudio-system || true
PULSE_SERVER=unix:/run/pulse/native pactl info 2>/dev/null | grep -E "Server Name|Default" || echo "!! pactl не вижда PulseAudio"
echo "Bluetooth адаптер:"; printf 'show\nquit\n' | bluetoothctl 2>/dev/null | grep -E "Controller|Powered" || true
echo
echo "Готово. Сдвояване на слушалките – от интерфейса (бутон „Търси слушалки“) или ръчно:"
echo "  bluetoothctl  →  scan on  →  pair MAC  →  trust MAC  →  connect MAC"
