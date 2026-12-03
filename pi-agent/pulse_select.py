"""
Избор на микрофон през PulseAudio (`pactl`) – само стандартна библиотека (Python 3.7+).
Ползва се от agent_lite.py. Приоритет: MIC_PRIORITY (по подразбиране bluetooth,usb,jack,internal,other).
"""
import os
import re
import shutil
import subprocess


def _pactl(*args, timeout=3):
    env = dict(os.environ, LC_ALL="C", LANG="C")
    r = subprocess.run(["pactl"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=timeout, env=env)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "pactl failed")
    return r.stdout


def pulse_available():
    if not shutil.which("pactl"):
        return False
    try:
        _pactl("info", timeout=2)
        return True
    except Exception:  # noqa: BLE001
        return False


def parse_sources(text):
    sources = []
    for block in re.split(r"^Source #\d+", text, flags=re.M)[1:]:
        name = re.search(r"^\s*Name:\s*(.+)$", block, re.M)
        if not name:
            continue
        desc = re.search(r"^\s*Description:\s*(.+)$", block, re.M)
        active = re.search(r"^\s*Active Port:\s*(.+)$", block, re.M)
        s = {"name": name.group(1).strip(), "desc": desc.group(1).strip() if desc else "",
             "active_port": active.group(1).strip() if active else "", "ports": {}}
        ports = re.search(r"^\s*Ports:\s*\n((?:\t\t.*\n?)+)", block, re.M)
        if ports:
            for line in ports.group(1).splitlines():
                m = re.match(r"\s*([^:]+):\s*(.*)\((.*)\)\s*$", line)
                if m:
                    s["ports"][m.group(1).strip()] = {"desc": m.group(2).strip(),
                                                      "avail": m.group(3).split(",")[-1].strip()}
        sources.append(s)
    return sources


def classify(s):
    """(вид, порт) или ("", None) ако е неизползваем."""
    name = s["name"].lower()
    if name.endswith(".monitor") or "monitor" in s["desc"].lower():
        return "", None
    if name.startswith("bluez_source."):        # Bluetooth слушалки (профил с микрофон)
        return "bluetooth", None
    if ".usb-" in name or "usb" in name:
        port = s["ports"].get(s["active_port"])
        if port and port["avail"] == "not available":
            return "", None
        return "usb", None
    if "alsa_input" in name:
        for pname, p in s["ports"].items():
            low = pname.lower()
            if ("mic" in low or "headset" in low) and "internal" not in low and p["avail"] == "available":
                return "jack", pname
        for pname, p in s["ports"].items():
            if "internal" in pname.lower() and p["avail"] != "not available":
                return "internal", pname
        if s["ports"] and all(p["avail"] == "not available" for p in s["ports"].values()):
            return "", None
    return "other", None


def _rank(kind):
    raw = re.split(r"\s+#", os.getenv("MIC_PRIORITY", "bluetooth,usb,jack,internal,other"))[0]
    pr = [p.strip().lower() for p in raw.split(",") if p.strip()]
    if "bluetooth" not in pr:               # стар .env без bluetooth – свързаните слушалки са с предимство
        pr.insert(0, "bluetooth")
    return len(pr) - pr.index(kind) if kind in pr else 0


def pulse_choose(manual=""):
    """{'source', 'port', 'label', 'kind', 'key'} на най-добрия микрофон или None."""
    if manual.lower() == "auto":
        manual = ""
    best = None
    for s in parse_sources(_pactl("list", "sources")):
        kind, port = classify(s)
        if not kind or _rank(kind) == 0:
            continue
        if manual and manual.lower() not in (s["name"] + " " + s["desc"]).lower():
            continue
        if best is None or _rank(kind) > best[0]:
            best = (_rank(kind), s, kind, port)
    if best is None:
        return None
    _, s, kind, port = best
    if port:
        try:
            _pactl("set-source-port", s["name"], port)
        except Exception:  # noqa: BLE001
            pass
    return {"source": s["name"], "port": port, "label": s["desc"] or s["name"], "kind": kind,
            "key": "{}:{}".format(s["name"], port or "")}


def pulse_set_default_sink(source):
    """Звукът за обратна връзка – към същата карта като микрофона."""
    card = re.sub(r"^(alsa_input|bluez_source)\.", "", source).rsplit(".", 1)[0]
    try:
        for line in _pactl("list", "short", "sinks").splitlines():
            parts = line.split("\t")
            if len(parts) > 1 and card and card in parts[1]:
                _pactl("set-default-sink", parts[1])
                return parts[1]
    except Exception:  # noqa: BLE001
        pass
    return None


def bt_headset_profile():
    """Bluetooth картите → профил с микрофон (HSP/HFP). Връща имената на картите."""
    cards = []
    try:
        for line in _pactl("list", "short", "cards").splitlines():
            parts = line.split("\t")
            if len(parts) > 1 and parts[1].startswith("bluez_card."):
                cards.append(parts[1])
                for prof in ("headset_head_unit", "handsfree_head_unit"):
                    try:
                        _pactl("set-card-profile", parts[1], prof)
                        break
                    except Exception:  # noqa: BLE001
                        continue
    except Exception:  # noqa: BLE001
        pass
    return cards
