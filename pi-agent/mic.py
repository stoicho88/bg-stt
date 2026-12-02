"""
Автоматичен избор на микрофон + ресемплиране.

Режим PulseAudio/PipeWire (ако има `pactl`):
  източниците се четат от `pactl list sources`, избира се най-добрият по MIC_PRIORITY
  (usb > jack > internal > other), задава се като системен по подразбиране и
  потокът се отваря през "pulse"/"default". Така микрофонът остава споделен
  (напр. с Chrome) и се вижда дали в жака има включен микрофон.

Режим чист ALSA (няма pactl):
  избира USB карта, ако има, иначе първата карта с вход; отваря се hw
  устройството на родната му честота и се ресемплира до 16 kHz.

И в двата режима промяна (включен/изваден USB, микрофон в жака) се засича
на всеки ~2 сек и потокът се отваря наново.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field

import numpy as np
import sounddevice as sd

log = logging.getLogger("mic")
TARGET_RATE = 16000


# ------------------------------------------------------------------ Resampler
class Resampler:
    """Ресемплиране на поток на парчета, без пукания между блоковете."""

    def __init__(self, src: int, dst: int = TARGET_RATE, taps: int = 63) -> None:
        self.src, self.dst = int(src), int(dst)
        self.passthrough = self.src == self.dst
        if self.passthrough:
            return
        self.ratio = self.src / self.dst
        cutoff = 0.45 * min(self.src, self.dst) / self.src          # в цикли/семпъл на входа
        n = np.arange(taps) - (taps - 1) / 2
        h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
        self.h = (h / h.sum()).astype(np.float32)
        self.hist = np.zeros(taps - 1, dtype=np.float32)
        self.prev = np.float32(0)
        self.pos = 0.0

    def __call__(self, x: np.ndarray) -> np.ndarray:
        if self.passthrough or len(x) == 0:
            return x
        buf = np.concatenate([self.hist, x])
        y = np.convolve(buf, self.h, mode="valid")                   # len(y) == len(x)
        self.hist = buf[-(len(self.h) - 1):]
        ye = np.concatenate([[self.prev], y])                          # ye[0] = време -1
        n_out = int(np.floor((len(x) - 1 - self.pos) / self.ratio)) + 1
        if n_out <= 0:
            self.pos -= len(x)
            self.prev = y[-1]
            return np.zeros(0, dtype=np.float32)
        times = self.pos + self.ratio * np.arange(n_out)
        out = np.interp(times + 1, np.arange(len(ye)), ye).astype(np.float32)
        self.pos = times[-1] + self.ratio - len(x)
        self.prev = y[-1]
        return out


# -------------------------------------------------------------------- Choice
@dataclass
class MicChoice:
    key: str                 # уникален идентификатор – при промяна се преотваря
    label: str               # за показване
    kind: str                # usb | jack | internal | other
    device: int | str | None # за sounddevice
    rate: int
    channels: int = 1
    extra: dict = field(default_factory=dict)


def _priority() -> list[str]:
    return [p.strip() for p in os.getenv("MIC_PRIORITY", "usb,jack,internal,other").split(",") if p.strip()]


def _rank(kind: str) -> int:
    pr = _priority()
    return len(pr) - pr.index(kind) if kind in pr else 0


# ------------------------------------------------------------- Pulse/PipeWire
def _pactl(*args: str, timeout: float = 3) -> str:
    env = dict(os.environ, LC_ALL="C", LANG="C")
    r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=timeout, env=env)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"pactl {' '.join(args)} failed")
    return r.stdout


def pulse_available() -> bool:
    if not shutil.which("pactl"):
        return False
    try:
        _pactl("info", timeout=2)
        return True
    except Exception:  # noqa: BLE001
        return False


def _parse_sources(text: str) -> list[dict]:
    sources = []
    for block in re.split(r"^Source #\d+", text, flags=re.M)[1:]:
        name = re.search(r"^\s*Name:\s*(.+)$", block, re.M)
        if not name:
            continue
        s = {
            "name": name.group(1).strip(),
            "desc": (re.search(r"^\s*Description:\s*(.+)$", block, re.M) or [None, ""])[1].strip(),
            "active_port": (re.search(r"^\s*Active Port:\s*(.+)$", block, re.M) or [None, ""])[1].strip(),
            "ports": {},
        }
        ports = re.search(r"^\s*Ports:\s*\n((?:\t\t.*\n?)+)", block, re.M)
        if ports:
            for line in ports.group(1).splitlines():
                m = re.match(r"\s*([^:]+):\s*(.*)\((.*)\)\s*$", line)
                if m:
                    avail = m.group(3).split(",")[-1].strip()      # available | not available | availability unknown
                    s["ports"][m.group(1).strip()] = {"desc": m.group(2).strip(), "avail": avail}
        sources.append(s)
    return sources


def _classify(s: dict) -> tuple[str, str | None]:
    """Връща (вид, порт за активиране) или ("", None) ако е неизползваем."""
    name = s["name"].lower()
    if name.endswith(".monitor") or "monitor" in s["desc"].lower():
        return "", None
    if ".usb-" in name or "usb" in name:
        port = s["ports"].get(s["active_port"])
        if port and port["avail"] == "not available":
            return "", None
        return "usb", None
    if "alsa_input" in name:
        # външен микрофон в жака: порт с "mic"/"headset", който не е вграден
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
    if "bluez" in name:
        return "other", None
    return "other", None


def _pulse_device_index() -> int | str | None:
    for want in ("pulse", "pipewire", "default"):
        for i, d in enumerate(sd.query_devices()):
            if d["name"] == want and d["max_input_channels"] > 0:
                return i
    return None


def pulse_choose(manual: str = "") -> MicChoice | None:
    best = None
    for s in _parse_sources(_pactl("list", "sources")):
        kind, port = _classify(s)
        if not kind:
            continue
        if manual and manual.lower() not in (s["name"] + " " + s["desc"]).lower():
            continue
        score = _rank(kind)
        if best is None or score > best[0]:
            best = (score, s, kind, port)
    if best is None:
        return None
    _, s, kind, port = best
    return MicChoice(key=f"pulse:{s['name']}:{port or ''}", label=s["desc"] or s["name"], kind=kind,
                     device=None, rate=TARGET_RATE, extra={"source": s["name"], "port": port})


def pulse_activate(c: MicChoice) -> None:
    src, port = c.extra["source"], c.extra.get("port")
    if port:
        try:
            _pactl("set-source-port", src, port)
        except Exception as e:  # noqa: BLE001
            log.debug("set-source-port: %s", e)
    _pactl("set-default-source", src)
    c.device = _pulse_device_index()
    # звукът за обратна връзка – към същата карта (слушалката на USB или жака)
    if os.getenv("FEEDBACK_SINK", "auto") == "auto":
        card = re.sub(r"^alsa_input\.", "", src).rsplit(".", 1)[0]
        try:
            for line in _pactl("list", "short", "sinks").splitlines():
                parts = line.split("\t")
                if len(parts) > 1 and card and card in parts[1]:
                    _pactl("set-default-sink", parts[1])
                    c.extra["sink"] = parts[1]
                    break
        except Exception as e:  # noqa: BLE001
            log.debug("sink: %s", e)


# ----------------------------------------------------------------- Чист ALSA
def _alsa_cards() -> dict[int, dict]:
    cards = {}
    try:
        for entry in os.listdir("/proc/asound"):
            m = re.fullmatch(r"card(\d+)", entry)
            if m:
                n = int(m.group(1))
                cards[n] = {"usb": os.path.exists(f"/proc/asound/{entry}/usbid")}
    except FileNotFoundError:
        pass
    return cards


def alsa_choose(manual: str = "") -> MicChoice | None:
    cards = _alsa_cards()
    best = None
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] <= 0:
            continue
        if manual:
            if manual.lower() not in d["name"].lower():
                continue
        m = re.search(r"\(hw:(\d+),(\d+)\)", d["name"])
        if not m and not manual:
            continue
        card = int(m.group(1)) if m else -1
        kind = "usb" if cards.get(card, {}).get("usb") else ("jack" if m else "other")
        score = _rank(kind)
        if best is None or score > best[0]:
            best = (score, i, d, kind)
    if best is None:
        return None
    _, i, d, kind = best
    out = None
    m = re.search(r"\(hw:(\d+),", d["name"])
    if m:                                   # изход на същата карта – за звуковите сигнали
        for j, o in enumerate(sd.query_devices()):
            if o["max_output_channels"] > 0 and f"(hw:{m.group(1)}," in o["name"]:
                out = j
                break
    return MicChoice(key=f"alsa:{d['name']}", label=d["name"], kind=kind, device=i,
                     rate=int(d["default_samplerate"]), channels=min(2, int(d["max_input_channels"])),
                     extra={"out_device": out})


# ------------------------------------------------------------------ Selector
class MicSelector:
    def __init__(self) -> None:
        self.manual = os.getenv("MIC_DEVICE", "").strip()
        if self.manual.lower() == "auto":
            self.manual = ""
        self.forced_rate = int(os.getenv("CAPTURE_RATE", "0") or 0)
        self.use_pulse = pulse_available()
        self._alsa_snapshot = _alsa_cards()
        log.info("Избор на микрофон: %s%s", "PulseAudio/PipeWire" if self.use_pulse else "ALSA",
                 f" (ръчно: '{self.manual}')" if self.manual else f" (авто: {','.join(_priority())})")

    def choose(self) -> MicChoice | None:
        """Извиква се при затворен поток."""
        try:
            sd._terminate()
            sd._initialize()            # опресняване на списъка с устройства
        except Exception:  # noqa: BLE001
            pass
        self._alsa_snapshot = _alsa_cards()
        if self.use_pulse:
            c = pulse_choose(self.manual)
            if c:
                pulse_activate(c)
        else:
            c = alsa_choose(self.manual)
        if c and self.forced_rate:
            c.rate = self.forced_rate
        return c

    def changed(self, current: MicChoice) -> bool:
        """Евтина проверка дали има по-добър/друг микрофон (докато потокът върви)."""
        try:
            if self.use_pulse:
                c = pulse_choose(self.manual)
                return c is None or c.key != current.key
            return _alsa_cards() != self._alsa_snapshot
        except Exception as e:  # noqa: BLE001
            log.debug("проверка за промяна: %s", e)
            return False
