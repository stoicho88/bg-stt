"""
Управление на Bluetooth през `bluetoothctl` (BlueZ) – само стандартна библиотека, Python 3.7+.
Командите се подават на stdin (работи и със стари версии на bluetoothctl без неинтерактивен режим).

    status()              → {"available", "powered", "devices": [{mac, name, paired, connected, headset}]}
    scan(12)              → [{mac, name}] – намерени (несдвоени) устройства
    pair(mac)             → сдвояване + доверие + свързване (слушалки без PIN – NoInputNoOutput)
    connect / disconnect / remove(mac), power(True|False)

Контролер (BT_CONTROLLER): auto (USB донгъл, ако има, иначе вградения) | usb | onboard | hci1 | MAC.
Всички команди минават през `select <MAC>` на избрания контролер.
"""
import os
import re
import shutil
import subprocess
import time

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x01\x02\r]")
MAC = r"([0-9A-F]{2}(?::[0-9A-F]{2}){5})"


def available():
    return shutil.which("bluetoothctl") is not None


def _adapter_mac(hci):
    """MAC на hciN през D-Bus (busctl от systemd или dbus-send)."""
    cmds = [["busctl", "get-property", "org.bluez", "/org/bluez/" + hci, "org.bluez.Adapter1", "Address"],
            ["dbus-send", "--system", "--print-reply", "--dest=org.bluez", "/org/bluez/" + hci,
             "org.freedesktop.DBus.Properties.Get", "string:org.bluez.Adapter1", "string:Address"]]
    for c in cmds:
        if not shutil.which(c[0]):
            continue
        try:
            out = subprocess.run(c, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 universal_newlines=True, timeout=3).stdout
        except Exception:  # noqa: BLE001
            continue
        m = re.search(MAC, out, re.I)
        if m:
            return m.group(1).upper()
    return None


def controllers():
    """[{hci, mac, usb, name}] от /sys/class/bluetooth; usb=True за USB донгъл."""
    out = []
    base = "/sys/class/bluetooth"
    try:
        names = sorted(n for n in os.listdir(base) if re.match(r"^hci\d+$", n))
    except OSError:
        return out
    for hci in names:
        try:
            dev = os.path.realpath(os.path.join(base, hci, "device"))
        except OSError:
            dev = ""
        usb = "/usb" in dev
        out.append({"hci": hci, "mac": _adapter_mac(hci), "usb": usb,
                    "name": "USB донгъл" if usb else "вграден"})
    return out


_SEL = {"t": None, "c": None}


def _strict():
    """BT_CONTROLLER е зададен изрично (не auto) – само той, без резервен контролер."""
    return os.getenv("BT_CONTROLLER", "auto").strip().lower() not in ("", "auto")


def selected():
    """Избраният контролер според BT_CONTROLLER (кеш 10 сек – донгълът може да се включи/извади)."""
    now = time.monotonic()
    if _SEL["t"] is not None and now - _SEL["t"] < 10:
        return _SEL["c"]
    want = os.getenv("BT_CONTROLLER", "auto").strip().lower()
    cs = controllers()               # и без MAC (busctl/dbus-send може да липсват) – при 1 контролер не трябва
    _CS["list"] = cs
    pick = None
    if want in ("", "auto", "usb"):
        pick = next((c for c in cs if c["usb"]), None) or (cs[0] if cs and want != "usb" else None)
    elif want in ("onboard", "internal", "uart"):
        pick = next((c for c in cs if not c["usb"]), None)
    else:
        pick = next((c for c in cs if want in (c["hci"], (c["mac"] or "").lower())), None)
    _SEL.update(t=now, c=pick)
    return pick


def run(cmds, timeout=40):
    """cmds: [(команда, секунди изчакване след нея)] → изходът без цветови кодове."""
    sel = selected()
    if sel is None and _strict():
        return ""                    # изрично usb/hci/MAC, а няма такъв – не пипаме вградения (по подразбиране)
    if sel and sel["mac"] and len(controllers_cache()) > 1:
        cmds = [("select " + sel["mac"], 0.3)] + list(cmds)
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


def controllers_cache():
    if _SEL["t"] is None:
        selected()
    return _CS["list"] if _CS["list"] is not None else []


_CS = {"list": None}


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
        return {"available": False, "powered": False, "devices": [], "controller": None, "controllers": 0}
    if selected() is None and _strict():
        return {"available": False, "powered": False, "devices": [], "controller": None,
                "controllers": len(controllers_cache())}
    out = run([("show", 0.6)])
    powered = bool(re.search(r"^\s*Powered:\s*yes", out, re.M))
    controller = bool(re.search(r"Controller " + MAC, out, re.I))
    devs = [info(mac) for mac in paired_devices()] if controller else []
    sel = selected()
    return {"available": controller, "powered": powered, "devices": devs,
            "controller": {"hci": sel["hci"], "mac": sel["mac"], "usb": sel["usb"], "name": sel["name"]} if sel else None,
            "controllers": len(controllers_cache())}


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
