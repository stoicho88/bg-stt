#!/usr/bin/env bash
# Bluetooth слушалки на стара Arch ARM система (Pirintex) – с BlueZ/PulseAudio от Debian 10 (buster).
# Всичко е в /opt/bg-bt; системата и pacman не се пипат. С opt-bg-bt.tar.gz до скрипта – без интернет,
# иначе сваля от archive.debian.org.
#   ./install.sh            – инсталира и пуска
#   ./install.sh uninstall  – премахва напълно
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "Пусни като root"; exit 1; }
B=/opt/bg-bt
# + папката с модулите: там са и помощните им библиотеки (libprotocol-native.so, libbluez5-util.so…)
LIBS="$B/lib/arm-linux-gnueabihf:$B/usr/lib/arm-linux-gnueabihf:$B/usr/lib/arm-linux-gnueabihf/pulseaudio:$B/usr/lib/pulse-12.2/modules"

if [ "${1:-}" = "uninstall" ]; then
  systemctl disable --now bg-pulseaudio bg-bluetooth 2>/dev/null || true
  rm -f /etc/systemd/system/bg-pulseaudio.service /etc/systemd/system/bg-bluetooth.service \
        /etc/systemd/system/bg-stt-agent.service.d/pulse.conf /usr/local/bin/bluetoothctl \
        /etc/dbus-1/system.d/bg-bt-bluetooth.conf /etc/dbus-1/system.d/bg-stt-pulseaudio-bluetooth.conf \
        /etc/dbus-1/system.d/bg-bt-pulseaudio-system.conf
  [ -L /usr/share/pulseaudio/alsa-mixer ] && rm -f /usr/share/pulseaudio/alsa-mixer
  rmdir /usr/share/pulseaudio 2>/dev/null || true
  rm -rf "$B"
  systemctl daemon-reload; systemctl reload dbus 2>/dev/null || true
  systemctl restart bg-stt-agent 2>/dev/null || true
  echo "Премахнато."; exit 0
fi

if [ -f opt-bg-bt.tar.gz ]; then
  echo "== 1. Пакети от Debian buster → $B (от офлайн пакета)"
  mkdir -p "$B" && tar xzf opt-bg-bt.tar.gz -C "$B"
else
  echo "== 1. Пакети от Debian buster → $B (сваляне – нужен е интернет)"
  python3 deb_bundle.py --out "$B"
fi

echo "== 2. Обвивка (библиотеките на Debian само за тези програми)"
cat > "$B/run.sh" <<RUN
#!/bin/sh
export LD_LIBRARY_PATH="$LIBS"
exec "\$@"
RUN
chmod +x "$B/run.sh"
missing=$(for f in "$B/usr/lib/bluetooth/bluetoothd" "$B/usr/bin/bluetoothctl" "$B/usr/bin/pulseaudio" \
    "$B"/usr/lib/pulse-12.2/modules/module-{native-protocol-unix,bluez5-discover,bluez5-device,alsa-card,udev-detect}.so; do
  LD_LIBRARY_PATH="$LIBS" ldd "$f" 2>/dev/null | grep "not found" || true; done | sort -u)
if [ -n "$missing" ]; then echo "!! Липсващи библиотеки:"; echo "$missing"; exit 1; fi
echo "   всички библиотеки са налице"
"$B/run.sh" "$B/usr/bin/bluetoothctl" --version || true
"$B/run.sh" "$B/usr/bin/pulseaudio" --version || true

echo "== 3. bluetoothctl в PATH (за агента)"
cat > /usr/local/bin/bluetoothctl <<W
#!/bin/sh
exec $B/run.sh $B/usr/bin/bluetoothctl "\$@"
W
chmod +x /usr/local/bin/bluetoothctl

echo "== 4. Потребители, D-Bus, настройки"
getent group bluetooth >/dev/null || groupadd -r bluetooth
getent group pulse-access >/dev/null || groupadd -r pulse-access
id pulse >/dev/null 2>&1 || useradd -r -d /var/run/pulse -s /usr/bin/nologin -G audio,bluetooth,lp pulse
usermod -d /var/run/pulse -a -G audio,bluetooth,lp pulse 2>/dev/null || true
cp "$B/etc/dbus-1/system.d/bluetooth.conf" /etc/dbus-1/system.d/bg-bt-bluetooth.conf
[ -f "$B/etc/dbus-1/system.d/pulseaudio-system.conf" ] && \
  cp "$B/etc/dbus-1/system.d/pulseaudio-system.conf" /etc/dbus-1/system.d/bg-bt-pulseaudio-system.conf
cp pulseaudio-dbus.conf /etc/dbus-1/system.d/bg-stt-pulseaudio-bluetooth.conf
mkdir -p /etc/bluetooth /var/lib/bluetooth
[ -f /etc/bluetooth/main.conf ] || cp "$B/etc/bluetooth/main.conf" /etc/bluetooth/main.conf
grep -q '^AutoEnable=true' /etc/bluetooth/main.conf || {
  grep -q '^\[Policy\]' /etc/bluetooth/main.conf && sed -i '/^\[Policy\]/a AutoEnable=true' /etc/bluetooth/main.conf \
    || printf '\n[Policy]\nAutoEnable=true\n' >> /etc/bluetooth/main.conf; }
sed "s|@B@|$B|g" bg-system.pa > "$B/bg-system.pa"
# профилите на звуковите карти – PulseAudio ги търси на компилирания път /usr/share/pulseaudio
if [ ! -e /usr/share/pulseaudio/alsa-mixer ]; then
  mkdir -p /usr/share/pulseaudio
  ln -s "$B/usr/share/pulseaudio/alsa-mixer" /usr/share/pulseaudio/alsa-mixer
fi
# вграденият Bluetooth изключен (onboard-bt.sh off / dtoverlay=disable-bt) → включваме само USB донглите
if grep -qE '^\s*dtoverlay=(pi3-)?disable-bt' /boot/config.txt 2>/dev/null; then
  for r in /sys/class/rfkill/rfkill*; do
    [ "$(cat "$r/type" 2>/dev/null)" = bluetooth ] || continue
    case "$(readlink -f "$r/device/device" 2>/dev/null)" in
      *usb*) echo 0 > "$r/soft" 2>/dev/null || true ;;
      *)     echo 1 > "$r/soft" 2>/dev/null || true ;;
    esac
  done
  echo "Вграденият Bluetooth е изключен (dtoverlay) – ползва се само USB донгъл"
else
  rfkill unblock bluetooth || true
fi

echo "== 5. Услуги"
sed "s|@B@|$B|g" bg-bluetooth.service > /etc/systemd/system/bg-bluetooth.service
sed "s|@B@|$B|g" bg-pulseaudio.service > /etc/systemd/system/bg-pulseaudio.service
mkdir -p /etc/systemd/system/bg-stt-agent.service.d
cp agent-pulse.conf /etc/systemd/system/bg-stt-agent.service.d/pulse.conf
systemctl daemon-reload
systemctl reload dbus 2>/dev/null || true
systemctl stop bg-stt-agent 2>/dev/null || true     # да не държи USB картата, докато PulseAudio я отваря
systemctl enable --now bg-bluetooth
sleep 2
systemctl enable --now bg-pulseaudio
systemctl restart bg-pulseaudio
sleep 5
systemctl restart bg-stt-agent 2>/dev/null || true

echo; echo "== Проверка"
systemctl is-active bg-bluetooth bg-pulseaudio || true
echo "Микрофони в PulseAudio:"
PULSE_SERVER=unix:/run/pulse/native pactl list short sources 2>/dev/null | grep -v monitor || echo "!! няма"
printf 'show\nquit\n' | bluetoothctl 2>/dev/null | grep -E "Controller|Powered" || echo "!! bluetoothctl не вижда адаптера"
PULSE_SERVER=unix:/run/pulse/native pactl info 2>/dev/null | grep -E "Server (Name|Version)" || echo "!! PulseAudio не отговаря"
echo
echo "Готово. Лог: journalctl -u bg-bluetooth -u bg-pulseaudio -n 50"
echo "Сдвояване – от интерфейса („Търси слушалки“) или: bluetoothctl → scan on → pair MAC → trust MAC → connect MAC"
echo "Премахване: ./install.sh uninstall"
