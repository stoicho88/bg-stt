"""Настройки от environment променливи (или .env файл до app.py)."""
import os
import re
from dataclasses import dataclass
from pathlib import Path

_env = Path(__file__).with_name(".env")
if _env.exists():
    for line in _env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = re.split(r"\s+#", v, maxsplit=1)[0].strip().strip("\"'")   # без коментара след стойността
            os.environ.setdefault(k.strip(), v)


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, default))


def _opt_f(name: str, default: float | None) -> float | None:
    v = os.getenv(name)
    if v is None:
        return default
    return None if v.lower() in ("", "none") else float(v)


@dataclass(frozen=True)
class Settings:
    host: str = os.getenv("STT_HOST", "0.0.0.0")
    port: int = int(os.getenv("STT_PORT", "8000"))
    auth_token: str = os.getenv("STT_TOKEN", "")          # празно = без проверка

    asr_backend: str = os.getenv("ASR_BACKEND", "parakeet")  # parakeet | chrome | dummy
    asr_model: str = os.getenv("ASR_MODEL", "nemo-parakeet-tdt-0.6b-v3")
    asr_model_path: str = os.getenv("ASR_MODEL_PATH", "")    # локална папка (офлайн)
    asr_quant: str = os.getenv("ASR_QUANT", "")              # "" | int8
    device: str = os.getenv("STT_DEVICE", "cuda")            # cuda | cpu
    asr_language: str = os.getenv("ASR_LANGUAGE", "bg")      # bg = само български; празно = свободно

    # ASR_BACKEND=chrome – вграденото разпознаване на Google Chrome
    chrome_path: str = os.getenv("CHROME_PATH", "")                     # празно = google-chrome от PATH
    chrome_lang: str = os.getenv("CHROME_LANG", "bg-BG")
    chrome_local: bool = os.getenv("CHROME_LOCAL", "1") == "1"         # 1 = само на машината; 0 = облакът на Google
    chrome_headless: bool = os.getenv("CHROME_HEADLESS", "1") == "1"
    chrome_profile: str = os.getenv("CHROME_PROFILE", "/var/lib/bg-stt/chrome-profile")
    chrome_phrases: bool = os.getenv("CHROME_PHRASES", "1") == "1"     # подсказва думите на командите
    chrome_boost: str = os.getenv("CHROME_BOOST", "3")

    vad_backend: str = os.getenv("VAD_BACKEND", "silero")    # silero | energy
    vad_threshold: float = _f("VAD_THRESHOLD", 0.6)          # по-високо = по-малко фалшиви от машините
    vad_min_silence_ms: float = _f("VAD_MIN_SILENCE_MS", 600)
    vad_min_speech_ms: float = _f("VAD_MIN_SPEECH_MS", 300)
    vad_pad_ms: float = _f("VAD_PAD_MS", 250)
    max_segment_s: float = _f("MAX_SEGMENT_S", 15)

    partial_interval_s: float = _f("PARTIAL_INTERVAL_S", 0.6)
    partials: bool = os.getenv("PARTIALS", "1") == "1"
    # 0 = към интерфейса НЕ се праща разпознатият текст (без partial, final без текст,
    # непознатото → „Неразпозната команда“). Текстът остава само в лога на сървъра.
    send_text: bool = os.getenv("SEND_TEXT", "0") == "1"

    denoise: bool = os.getenv("DENOISE", "0") == "1"
    denoise_atten_lim_db: float | None = _opt_f("DENOISE_ATTEN_LIM_DB", 30)

    corrections_file: str = os.getenv("CORRECTIONS_FILE", str(Path(__file__).with_name("corrections.json")))
    commands_file: str = os.getenv("COMMANDS_FILE", str(Path(__file__).with_name("commands.json")))
    db_path: str = os.getenv("DB_PATH", "/var/lib/bg-stt/measurements.db")
    save_audio_dir: str = os.getenv("SAVE_AUDIO_DIR", "")   # записва сегментите като WAV (за тестове/дообучение)


settings = Settings()
