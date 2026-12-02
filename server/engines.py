"""
Двигатели: ASR (Parakeet през onnx-asr), VAD (Silero ONNX, стрийминг),
шумопотискане (DeepFilterNet, по избор) и речник за корекции.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import numpy as np

from config import settings

log = logging.getLogger("engines")
SR = 16000


def _providers() -> list[str]:
    if settings.device == "cuda":
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    return ["CPUExecutionProvider"]


# --------------------------------------------------------------------------- ASR
# Българска азбука – всичко друго (латиница, ы, э, ё, і, ї, є, ј, љ…) се блокира в декодера
BG_LETTERS = set("абвгдежзийклмнопрстуфхцчшщъьюяѝ")


def _token_allowed_bg(tok: str) -> bool:
    if tok.startswith("<") and tok.endswith(">"):          # служебни: <blk>, <unk>…
        return True
    return all(ch in BG_LETTERS for ch in tok.lower() if ch.isalpha())


def restrict_vocab_bg(asr) -> int:
    """Маска върху логитите на transducer декодера (Parakeet): само български токени."""
    vocab = getattr(asr, "_vocab", None)
    if not vocab or not hasattr(asr, "_decode"):
        raise RuntimeError("моделът не поддържа маска на речника")
    bias = np.zeros(asr._vocab_size, dtype=np.float32)
    blocked = [i for i, t in vocab.items() if i < len(bias) and not _token_allowed_bg(t)]
    bias[blocked] = -1e4
    orig = asr._decode

    def _decode(prev_tokens, prev_state, encoder_out):
        logits, step, state = orig(prev_tokens, prev_state, encoder_out)
        return logits + bias[: logits.shape[-1]], step, state

    asr._decode = _decode
    return len(blocked)


class ParakeetASR:
    def __init__(self) -> None:
        import onnx_asr

        log.info("Зареждам ASR модел %s (quant=%s, device=%s)…",
                 settings.asr_model, settings.asr_quant, settings.device)
        self.model = onnx_asr.load_model(
            settings.asr_model,
            settings.asr_model_path or None,
            quantization=settings.asr_quant or None,
            providers=_providers(),
        )
        self.kwargs: dict = {}
        lang = settings.asr_language
        if lang and "canary" in settings.asr_model:
            self.kwargs = {"language": lang}                  # Canary има изричен езиков токен
            log.info("Език: %s (езиков токен на Canary)", lang)
        elif lang == "bg":
            n = restrict_vocab_bg(self.model.asr)
            log.info("Език: само български – блокирани %d от %d токена", n, self.model.asr._vocab_size)

    def transcribe(self, audio: np.ndarray) -> str:
        if len(audio) < SR // 10:
            return ""
        return str(self.model.recognize(audio, sample_rate=SR, **self.kwargs)).strip()


class DummyASR:
    """За тестове без модел – връща продължителността на сегмента."""

    def __init__(self) -> None:
        import os
        self.texts = [t.strip() for t in os.getenv("DUMMY_TEXT", "").split("|") if t.strip()]
        self.i = 0

    def transcribe(self, audio: np.ndarray) -> str:
        if self.texts:                      # DUMMY_TEXT="сако горе ляво|подплата долу дясно"
            self.i += 1
            return self.texts[(self.i - 1) % len(self.texts)]
        return f"тест реч {len(audio) / SR:.1f} секунди"


def load_asr():
    if settings.asr_backend == "dummy":
        log.warning("ASR_BACKEND=dummy – реално разпознаване НЯМА")
        return DummyASR()
    return ParakeetASR()


# --------------------------------------------------------------------------- VAD
class SileroModel:
    """Една ONNX сесия, споделена между връзките (състоянието е отделно за всяка)."""

    HOP = 512        # 32 ms при 16 kHz
    CONTEXT = 64

    def __init__(self) -> None:
        import onnx_asr

        vad = onnx_asr.load_vad("silero", providers=["CPUExecutionProvider"])
        self.session = vad._model  # onnxruntime.InferenceSession

    def new_stream(self) -> "SileroStream":
        return SileroStream(self)


class SileroStream:
    def __init__(self, model: SileroModel) -> None:
        self.m = model
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros(model.CONTEXT, dtype=np.float32)
        self.sr = np.array([SR], dtype=np.int64)

    def prob(self, frame: np.ndarray) -> float:
        x = np.concatenate([self.context, frame]).astype(np.float32)[None, :]
        out, self.state = self.m.session.run(
            ["output", "stateN"], {"input": x, "state": self.state, "sr": self.sr})
        self.context = frame[-self.m.CONTEXT:]
        return float(out[0, 0])


class EnergyModel:
    """Резервен VAD по енергия – само за тестове."""

    HOP = 512

    def new_stream(self) -> "EnergyStream":
        return EnergyStream()


class EnergyStream:
    def prob(self, frame: np.ndarray) -> float:
        rms = float(np.sqrt(np.mean(frame ** 2)) + 1e-9)
        return float(np.clip((20 * np.log10(rms) + 50) / 20, 0, 1))  # -50 dBFS→0, -30→1


def load_vad():
    if settings.vad_backend == "energy":
        log.warning("VAD_BACKEND=energy – само за тестове")
        return EnergyModel()
    return SileroModel()


# ---------------------------------------------------------------------- Denoise
class DeepFilterDenoiser:
    def __init__(self) -> None:
        import torch
        import torchaudio
        from df.enhance import enhance, init_df

        self.torch, self.ta, self.enhance = torch, torchaudio, enhance
        self.model, self.state, _ = init_df()
        self.df_sr = self.state.sr()
        log.info("DeepFilterNet зареден (sr=%s, atten_lim=%s dB)", self.df_sr, settings.denoise_atten_lim_db)

    def __call__(self, audio: np.ndarray) -> np.ndarray:
        t = self.torch.from_numpy(audio).unsqueeze(0)
        t = self.ta.functional.resample(t, SR, self.df_sr)
        out = self.enhance(self.model, self.state, t, atten_lim_db=settings.denoise_atten_lim_db)
        out = self.ta.functional.resample(out, self.df_sr, SR)
        return out.squeeze(0).numpy().astype(np.float32)


def load_denoiser():
    if not settings.denoise:
        return None
    try:
        return DeepFilterDenoiser()
    except Exception as e:  # noqa: BLE001
        log.error("DeepFilterNet не може да се зареди (%s) – продължавам без шумопотискане", e)
        return None


# ------------------------------------------------------------------ Corrections
class Corrector:
    """corrections.json: {"replacements": {"грешно": "правилно", ...}}"""

    def __init__(self, path: str) -> None:
        self.rules: list[tuple[re.Pattern, str]] = []
        p = Path(path)
        if not p.exists():
            return
        data = json.loads(p.read_text(encoding="utf-8"))
        for wrong, right in data.get("replacements", {}).items():
            pat = re.compile(r"(?<!\w)" + re.escape(wrong) + r"(?!\w)", re.IGNORECASE)
            self.rules.append((pat, right))
        log.info("Заредени %d корекции от %s", len(self.rules), p)

    def __call__(self, text: str) -> str:
        for pat, right in self.rules:
            text = pat.sub(right, text)
        return text
