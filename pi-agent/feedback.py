"""
Звукова обратна връзка в слушалката.

FEEDBACK=beep    – кратки сигнали (по подразбиране)
FEEDBACK=speech  – сигнал + изговаряне на стойността (espeak-ng, глас bg)
FEEDBACK=off     – без звук

Сигнали:
  записано            – два кратки възходящи тона
  всички 4 мерки      – три възходящи тона
  невалидно (число…)  – нисък двоен „бъз“
  изтрито             – два низходящи тона
  ново изделие        – дълъг среден тон
"""
from __future__ import annotations

import io
import logging
import os
import re
import shutil
import subprocess
import threading
import wave

import numpy as np
import sounddevice as sd

log = logging.getLogger("feedback")
SR = 48000


def _tone(freq: float, ms: int, vol: float, shape: str = "sine") -> np.ndarray:
    t = np.arange(int(SR * ms / 1000)) / SR
    x = np.sin(2 * np.pi * freq * t)
    if shape == "buzz":
        x = np.sign(x) * 0.6 + 0.4 * x
    env = np.minimum(1, np.minimum(t, t[::-1]) / 0.008)          # 8 ms плавно начало/край – без пукане
    return (x * env * vol).astype(np.float32)


def _seq(*parts) -> np.ndarray:
    out = []
    for p in parts:
        out.append(p if isinstance(p, np.ndarray) else np.zeros(int(SR * p / 1000), dtype=np.float32))
    return np.concatenate(out)


_U = ["нула", "едно", "две", "три", "четири", "пет", "шест", "седем", "осем", "девет"]
_T = ["десет", "единайсет", "дванайсет", "тринайсет", "четиринайсет", "петнайсет",
      "шестнайсет", "седемнайсет", "осемнайсет", "деветнайсет"]
_D = {2: "двайсет", 3: "трийсет", 4: "четирийсет", 5: "петдесет", 6: "шейсет",
      7: "седемдесет", 8: "осемдесет", 9: "деветдесет"}


def _int_words(n: int) -> str:
    if n < 10:
        return _U[n]
    if n < 20:
        return _T[n - 10]
    if n < 100:
        d, u = divmod(n, 10)
        return _D[d] + ("" if u == 0 else " и " + _U[u])
    if n == 100:
        return "сто"
    return str(n)


def number_words(v: float) -> str:
    """12.5 → „дванайсет и половина“, 8 → „осем“, 3.2 → „три цяло две“."""
    whole = int(v)
    frac = round(v - whole, 1)
    if frac == 0:
        return _int_words(whole)
    if frac == 0.5:
        return _int_words(whole) + " и половина"
    return _int_words(whole) + " цяло " + _U[int(round(frac * 10))]


class Feedback:
    def __init__(self) -> None:
        self.mode = os.getenv("FEEDBACK", "beep").lower()
        self.vol = float(os.getenv("FEEDBACK_VOLUME", "0.25"))
        self.voice = os.getenv("FEEDBACK_VOICE", "bg")
        self.device = None                    # задава се от агента според микрофона
        self.espeak = shutil.which("espeak-ng") or shutil.which("espeak")
        if self.mode == "speech" and not self.espeak:
            log.warning("FEEDBACK=speech, но няма espeak-ng – само сигнали (pacman -S espeak-ng / apt install espeak-ng)")
        v = self.vol
        self.sounds = {
            "ok": _seq(_tone(880, 70, v), 30, _tone(1320, 90, v)),
            "complete": _seq(_tone(880, 70, v), 30, _tone(1175, 70, v), 30, _tone(1568, 140, v)),
            "error": _seq(_tone(220, 120, v * 0.8, "buzz"), 60, _tone(220, 160, v * 0.8, "buzz")),
            "delete": _seq(_tone(990, 80, v), 30, _tone(660, 140, v)),
            "next": _tone(740, 300, v),
        }
        self._lock = threading.Lock()
        # PulseAudio/PipeWire: paplay (без PortAudio → без underrun съобщения); иначе sounddevice
        self.paplay = shutil.which("paplay") if os.getenv("FEEDBACK_PLAYER", "auto") != "sounddevice" else None
        log.info("Обратна връзка: %s (сила %.2f)", self.mode, self.vol)

    # ---------------------------------------------------------------- изход
    def _out(self, audio: np.ndarray, rate: int) -> None:
        """Блокиращо пускане (извиква се от нишка, под self._lock)."""
        audio = np.concatenate([audio.astype(np.float32), np.zeros(rate // 20, np.float32)])  # 50 ms опашка
        if self.paplay and self.device is None:
            pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
            subprocess.run([self.paplay, "--raw", f"--rate={rate}", "--format=s16le", "--channels=1",
                            "--latency-msec=100"], input=pcm, timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            sd.play(audio, rate, device=self.device, blocking=True, latency="high")

    def _play(self, audio: np.ndarray, rate: int = SR) -> None:
        def run():
            with self._lock:
                try:
                    self._out(audio, rate)
                except Exception as e:  # noqa: BLE001
                    log.warning("Звук: %s", e)
        threading.Thread(target=run, daemon=True).start()

    def _speak(self, text: str, prefix: str = "ok") -> None:
        def run():
            try:
                wav = subprocess.run([self.espeak, "-v", self.voice, "-s", "165", "--stdout", text],
                                     capture_output=True, timeout=5).stdout
                with wave.open(io.BytesIO(wav)) as w:
                    rate = w.getframerate()
                    x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768
                beep = self.sounds[prefix]
                with self._lock:          # сигналът и говорът – един след друг, всеки в родната си честота
                    self._out(beep, SR)
                    self._out(x * min(1.0, self.vol * 3), rate)
            except Exception as e:  # noqa: BLE001
                log.warning("Говор: %s", e)
                self._play(self.sounds[prefix])
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------- от съобщенията
    def on_message(self, msg: dict) -> None:
        if self.mode == "off":
            return
        t = msg.get("type")
        if t == "command":
            # невалидна позната команда (липсва/грешно число) → грешка; обикновен говор → тишина
            if msg.get("id") is None and msg.get("label"):
                if self.mode == "speech" and self.espeak and msg.get("reason"):
                    reason = re.sub(r"\d+(?:,\d)?", lambda m: number_words(float(m.group().replace(",", "."))),
                                    msg["reason"].replace("–", " до "))
                    self._speak(reason, "error")
                else:
                    self._play(self.sounds["error"])
        elif t == "measurements":
            ev = msg.get("event")
            if ev == "set":
                kind = "complete" if msg.get("complete") else "ok"
                if self.mode == "speech" and self.espeak:
                    e = (msg.get("entries") or [{}])[-1]
                    self._speak(f"{e.get('label', '')}, {number_words(float(e.get('value', 0)))}", kind)
                else:
                    self._play(self.sounds[kind])
            elif ev == "delete":
                self._speak("изтрито", "delete") if self.mode == "speech" and self.espeak else self._play(self.sounds["delete"])
            elif ev == "delete_empty":
                self._play(self.sounds["error"])
            elif ev == "next":
                if self.mode == "speech" and self.espeak:
                    self._speak(f"изделие {msg.get('garment')}", "next")
                else:
                    self._play(self.sounds["next"])
