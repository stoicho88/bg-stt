"""
Управление на Bluetooth през `bluetoothctl` (BlueZ) – само стандартна библиотека, Python 3.7+.
Командите се подават на stdin (работи и със стари версии на bluetoothctl без неинтерактивен режим).

    status()              → {"available", "powered", "devices": [{mac, name, paired, connected, headset}]}
    scan(12)              → [{mac, name}] – намерени (несдвоени) устройства
    pair(mac)             → сдвояване + доверие + свързване (слушалки без PIN – NoInputNoOutput)
    connect / disconnect / remove(mac), power(True|False)
"""
import re
import shutil
import subprocess
import time

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x01\x02\r]")
MAC = r"([0-9A-F]{2}(?::[0-9A-F]{2}){5})"


def available():
    return shutil.which("bluetoothctl") is not None


def run(cmds, timeout=40):
    """cmds: [(команда, секунди изчакване след нея)] → изходът без цветови кодове."""
    p = subprocess.Popen(["bluetoothctl"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, universal_newlines=True)
    try:
        for cmd, wait in cmds:
            p.stdin.write(cmd + "\n")
            p.stdin.flush()
            time.sleep(wait)
        p.stdin.write("quit\n")
        p.stdin.flush()
        out = p.communicate(timeout=timeout)[0]
    except (subprocess.TimeoutExpired, BrokenPipeError):
        p.kill()
        out = p.communicate()[0] or ""
    return ANSI.sub("", out)


def _devices(out):
    found = {}
    for m in re.finditer(r"^.*?Device " + MAC + r" (.*)$", out, re.M | re.I):
        mac, name = m.group(1).upper(), m.group(2).strip()
        if mac not in found or found[mac] == mac.replace(":", "-"):
            found[mac] = name
    return found


def info(mac):
    out = run([("info " + mac, 0.6)])
    def yes(key):
        m = re.search(r"^\s*" + key + r":\s*(\w+)", out, re.M)
        return bool(m and m.group(1).lower() == "yes")
    name = re.search(r"^\s*(?:Alias|Name):\s*(.+)$", out, re.M)
    uuids = re.findall(r"^\s*UUID:\s*(.+?)\s*\(", out, re.M)
    icon = re.search(r"^\s*Icon:\s*(\S+)", out, re.M)
    battery = re.search(r"Battery Percentage:\s*0x[0-9a-f]+\s*\((\d+)\)", out, re.I)
    headset = any(u.startswith(("Headset", "Handsfree")) for u in uuids) or \
        bool(icon and icon.group(1).startswith("audio-headset"))
    return {"mac": mac, "name": name.group(1).strip() if name else mac, "paired": yes("Paired"),
            "trusted": yes("Trusted"), "connected": yes("Connected"), "headset": headset,
            "battery": int(battery.group(1)) if battery else None}


_PAIRED_CMD = None


def paired_devices():
    """BlueZ ≤ 5.64: `paired-devices`; по-нови: `devices Paired`."""
    global _PAIRED_CMD
    for cmd in ([_PAIRED_CMD] if _PAIRED_CMD else ["paired-devices", "devices Paired"]):
        out = run([(cmd, 0.6)])
        if re.search(r"invalid command|unknown command", out, re.I):
            continue
        _PAIRED_CMD = cmd
        return _devices(out)
    return {}


def status():
    if not available():
        return {"available": False, "powered": False, "devices": []}
    out = run([("show", 0.6)])
    powered = bool(re.search(r"^\s*Powered:\s*yes", out, re.M))
    controller = bool(re.search(r"Controller " + MAC, out, re.I))
    devs = [info(mac) for mac in paired_devices()] if controller else []
    return {"available": controller, "powered": powered, "devices": devs}


def power(on=True):
    run([("power " + ("on" if on else "off"), 1.0)])


def scan(seconds=12):
    out = run([("power on", 0.5), ("scan on", seconds), ("scan off", 0.5), ("devices", 0.8)],
              timeout=seconds + 30)
    paired = set(paired_devices())          # сдвоените не се предлагат за сдвояване
    allf = _devices(out)
    return [{"mac": mac, "name": name} for mac, name in allf.items() if mac not in paired]


def pair(mac):
    run([("power on", 0.5), ("agent NoInputNoOutput", 0.5), ("default-agent", 0.5),
         ("pair " + mac, 10), ("trust " + mac, 1.5), ("connect " + mac, 6)], timeout=60)
    return info(mac)


def connect(mac):
    run([("connect " + mac, 6)], timeout=20)
    return info(mac)


def disconnect(mac):
    run([("disconnect " + mac, 3)], timeout=15)


def remove(mac):
    run([("remove " + mac, 2)], timeout=15)
