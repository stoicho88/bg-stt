"""
BG STT сървър – стрийминг транскрипция на български през WebSocket.

Протокол  ws://HOST:8000/ws/stt[?token=...&station=ИМЕ]   (station = работно място; по подразбиране IP)
  клиент → сървър
    binary : PCM int16 little-endian, 16 kHz, mono (произволни парчета, напр. 100 ms)
    text   : {"type": "flush"}  – приключи текущия сегмент веднага (напр. пуснат PTT бутон)
             {"type": "reset"}  – изхвърли текущия сегмент без резултат
  сървър → клиент
    {"type": "ready"}
    {"type": "speech",  "active": true|false, "seg": N}
    {"type": "partial", "seg": N, "text": "..."}
    {"type": "final",   "seg": N, "text": "...", "duration": 2.1, "latency": 0.18, "command": id|null}
    {"type": "command", "seg": N, "id": "sako_gore"|"delete"|"next"|null, "label": "Сако горе – 12,5 см",
                        "value": 12.5, "unit": "см", "score": 0.92, "text": "...", "slots": {...},
                        "reason": ""}   (id=null → не е валидна команда, причината е в reason)
    {"type": "measurements", "station": "pi-1", "garment": 1, "event": "init|set|delete|delete_empty|next",
     "key": "sako_gore", "entries": [{"seq": 1, "ts": "14:05:12", "label": "Сако горе", "value": 12.5}, ...],
     "values": {"sako_gore": {"label": "Сако горе", "value": 12.5}, ...},
     "diffs": [{"id": "gore", "label": "...", "value": 1.5, "text": "+1,5 см"}, ...], "complete": false}
    {"type": "error",   "message": "..."}
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from commands import CommandMatcher
from config import settings
from engines import SR, Corrector, load_asr, load_denoiser, load_vad
from storage import Storage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("stt")


class Engines:
    def __init__(self) -> None:
        self.asr = load_asr()
        self.vad = load_vad()
        self.denoise = load_denoiser()
        self.correct = Corrector(settings.corrections_file)
        self.commands = CommandMatcher(settings.commands_file)
        self.store = Storage(settings.db_path) if self.commands.enabled else None
        # един worker → GPU/CPU заявките се сериализират, без борба за паметта
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="asr")
        self.transcribe(np.zeros(SR, dtype=np.float32))  # загрявка

    def transcribe(self, audio: np.ndarray) -> str:
        if self.denoise is not None:
            audio = self.denoise(audio)
        return self.correct(self.asr.transcribe(audio))

    async def run(self, audio: np.ndarray) -> str:
        return await asyncio.get_running_loop().run_in_executor(self.pool, self.transcribe, audio)


ENG: Engines | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global ENG
    ENG = Engines()
    log.info("Готов на %s:%s", settings.host, settings.port)
    yield
    ENG.pool.shutdown(wait=False)


app = FastAPI(title="BG STT", lifespan=lifespan)


# --------------------------------------------------------------------- Segmenter
class Segmenter:
    """Режe непрекъснатия поток на сегменти реч според VAD вероятностите."""

    def __init__(self, vad_stream, hop: int) -> None:
        self.vad, self.hop = vad_stream, hop
        ms = lambda v: max(1, int(v * SR / 1000 / hop))  # noqa: E731
        self.min_silence = ms(settings.vad_min_silence_ms)
        self.min_speech = ms(settings.vad_min_speech_ms)
        self.pad = ms(settings.vad_pad_ms)
        self.max_frames = int(settings.max_segment_s * SR / hop)
        self.thr = settings.vad_threshold
        self.neg_thr = max(0.05, self.thr - 0.15)

        self.pending = np.zeros(0, dtype=np.float32)
        self.preroll: list[np.ndarray] = []
        self.frames: list[np.ndarray] = []
        self.active = False
        self.silence = 0
        self.speech = 0

    def audio(self) -> np.ndarray:
        return np.concatenate(self.frames) if self.frames else np.zeros(0, dtype=np.float32)

    def _close(self) -> np.ndarray | None:
        audio = self.audio() if self.speech >= self.min_speech else None
        self.frames, self.active, self.silence, self.speech = [], False, 0, 0
        return audio

    def flush(self) -> np.ndarray | None:
        return self._close() if self.active else None

    def reset(self) -> None:
        self.frames, self.active, self.silence, self.speech = [], False, 0, 0
        self.preroll = []

    def push(self, samples: np.ndarray) -> list[tuple[str, np.ndarray | None]]:
        """Връща събития: ("start", None) | ("end", audio|None) | ("cut", audio)."""
        events: list[tuple[str, np.ndarray | None]] = []
        buf = np.concatenate([self.pending, samples])
        n = len(buf) // self.hop
        self.pending = buf[n * self.hop:]
        for i in range(n):
            f = buf[i * self.hop:(i + 1) * self.hop]
            p = self.vad.prob(f)
            if not self.active:
                self.preroll.append(f)
                if len(self.preroll) > self.pad:
                    self.preroll.pop(0)
                if p >= self.thr:
                    self.active, self.silence, self.speech = True, 0, 1
                    self.frames, self.preroll = list(self.preroll), []
                    events.append(("start", None))
                continue
            self.frames.append(f)
            if p >= self.neg_thr:
                self.silence = 0
                self.speech += 1
            else:
                self.silence += 1
            if self.silence >= self.min_silence:
                # махаме част от тишината в края, оставяме pad
                keep = len(self.frames) - max(0, self.silence - self.pad)
                self.frames = self.frames[:keep]
                events.append(("end", self._close()))
            elif len(self.frames) >= self.max_frames:
                audio = self.audio()
                self.frames, self.speech = [], 0
                events.append(("cut", audio))
        return events


# ----------------------------------------------------------------------- Session
class Session:
    def __init__(self, ws: WebSocket, peer: str = "?", station: str = "") -> None:
        self.ws, self.peer, self.station = ws, peer, station or peer.split(":")[0]
        self.seg = Segmenter(ENG.vad.new_stream(), ENG.vad.HOP)
        self.seg_id = 0
        self.closed_upto = 0          # последен финализиран сегмент
        self.partial_busy = False
        self.last_partial = 0.0
        self.finals: asyncio.Queue = asyncio.Queue()
        self.worker = asyncio.create_task(self._final_worker())

    async def send(self, obj: dict) -> None:
        try:
            await self.ws.send_text(json.dumps(obj, ensure_ascii=False))
        except Exception:  # noqa: BLE001 – клиентът е затворил
            pass

    # ---- финални резултати – строго по ред
    async def _final_worker(self) -> None:
        while True:
            seg_id, audio, t_end = await self.finals.get()
            try:
                text = await ENG.run(audio)
                save_segment(audio, text)
                cmd = ENG.commands.match(text) if text else None
                latency = round(time.monotonic() - t_end, 3)
                await self.send({"type": "final", "seg": seg_id, "text": text,
                                 "duration": round(len(audio) / SR, 2), "latency": latency,
                                 "command": cmd.id if cmd else None})
                if cmd is not None:
                    await self.send({"type": "command", "seg": seg_id, **cmd.as_dict()})
                    await self._apply(cmd)
                log.info("[%s] %r → %s %s(%.2f) %.0f ms", self.peer, text,
                         cmd.id if cmd and cmd.id else "—",
                         f"{cmd.label} " if cmd and cmd.id else (f"[{cmd.reason}] " if cmd else ""),
                         cmd.score if cmd else 0, latency * 1000)
            except Exception as e:  # noqa: BLE001
                log.exception("ASR грешка")
                await self.send({"type": "error", "message": str(e)})

    # ---- измервания: всеки запис е нов ред в базата (в реда на въвеждане)
    def state(self, event: str, key: str | None = None) -> dict:
        st = ENG.store
        return ENG.commands.state(st.current_values(self.station), st.garment(self.station), event, key,
                                  st.entries(self.station), self.station)

    async def _apply(self, cmd) -> None:
        if not cmd.id or ENG.store is None:
            return
        st, key = ENG.store, None
        if cmd.id == "delete":
            row = st.delete_last(self.station)
            event = "delete" if row else "delete_empty"
            key = row["key"] if row else None
            if row:
                log.info("[%s] изтрит запис #%d %s %s", self.station, row["id"], row["label"], row["value"])
        elif cmd.id == "next":
            g = st.next_garment(self.station)
            event = "next"
            log.info("[%s] ново изделие №%d", self.station, g)
        elif cmd.value is not None:
            key, event = cmd.id, "set"
            st.add(self.station, cmd.id, cmd.label.split(" – ")[0], cmd.value, cmd.text)
        else:
            return
        state = self.state(event, key)
        await self.send(state)
        if event == "set" and any(d["value"] is not None for d in state["diffs"]):
            log.info("[%s] изделие %d: %s", self.station, state["garment"],
                     ", ".join(f"{d['id']}={d['text']}" for d in state["diffs"] if d["text"]))

    def _finalize(self, audio: np.ndarray | None, seg_id: int) -> None:
        self.closed_upto = max(self.closed_upto, seg_id)
        if audio is not None and len(audio):
            self.finals.put_nowait((seg_id, audio, time.monotonic()))

    # ---- междинни резултати – пропускат се, ако машината е заета
    async def _partial(self, audio: np.ndarray, seg_id: int) -> None:
        try:
            text = await ENG.run(audio)
            if seg_id > self.closed_upto and seg_id == self.seg_id and text:
                await self.send({"type": "partial", "seg": seg_id, "text": text})
        finally:
            self.partial_busy = False

    async def on_audio(self, data: bytes) -> None:
        samples = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
        for kind, audio in self.seg.push(samples):
            if kind == "start":
                self.seg_id += 1
                await self.send({"type": "speech", "active": True, "seg": self.seg_id})
            elif kind == "end":
                self._finalize(audio, self.seg_id)
                await self.send({"type": "speech", "active": False, "seg": self.seg_id})
            elif kind == "cut":
                self._finalize(audio, self.seg_id)
                self.seg_id += 1
        now = time.monotonic()
        if (settings.partials and self.seg.active and not self.partial_busy
                and now - self.last_partial >= settings.partial_interval_s
                and len(self.seg.frames) * self.seg.hop >= SR // 2):
            self.partial_busy, self.last_partial = True, now
            asyncio.create_task(self._partial(self.seg.audio(), self.seg_id))

    async def on_control(self, msg: dict) -> None:
        t = msg.get("type")
        if t == "flush":
            was_active = self.seg.active
            self._finalize(self.seg.flush(), self.seg_id)
            if was_active:
                await self.send({"type": "speech", "active": False, "seg": self.seg_id})
        elif t == "reset":
            self.seg.reset()
            self.closed_upto = self.seg_id

    async def close(self) -> None:
        self.worker.cancel()


def save_segment(audio: np.ndarray, text: str) -> None:
    if not settings.save_audio_dir:
        return
    d = Path(settings.save_audio_dir)
    d.mkdir(parents=True, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    with wave.open(str(d / f"{name}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    (d / f"{name}.txt").write_text(text, encoding="utf-8")


# ------------------------------------------------------------------------ Routes
@app.get("/health")
async def health():
    return {"ok": ENG is not None, "asr": settings.asr_backend, "model": settings.asr_model,
            "device": settings.device, "denoise": ENG is not None and ENG.denoise is not None}


@app.get("/entries")
async def entries(station: str | None = None, deleted: bool = False, limit: int = 1000):
    """Записите в реда на въвеждане (JSON)."""
    if ENG.store is None:
        return []
    return ENG.store.export(station, deleted, limit)


@app.get("/export.csv")
async def export_csv(station: str | None = None, deleted: bool = False):
    """Всички записи като CSV (за Excel): ; разделител, десетична запетая."""
    import csv
    import io

    from fastapi.responses import Response

    rows = ENG.store.export(station, deleted) if ENG.store else []
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["№", "час", "работно място", "изделие", "позиция", "стойност см", "чух", "изтрит"])
    for r in rows:
        w.writerow([r["id"], r["ts"], r["station"], r["garment"], r["label"],
                    str(r["value"]).replace(".", ","), r["text"], "да" if r["deleted"] else ""])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=measurements.csv"})


@app.websocket("/ws/stt")
async def ws_stt(ws: WebSocket):
    if settings.auth_token and ws.query_params.get("token") != settings.auth_token:
        await ws.close(code=4401)
        return
    await ws.accept()
    peer = f"{ws.client.host}:{ws.client.port}" if ws.client else "?"
    s = Session(ws, peer, ws.query_params.get("station", ""))
    log.info("Връзка от %s (работно място: %s)", peer, s.station)
    await s.send({"type": "ready"})
    if ENG.store is not None:
        await s.send(s.state("init"))
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes"):
                await s.on_audio(msg["bytes"])
            elif msg.get("text"):
                try:
                    await s.on_control(json.loads(msg["text"]))
                except json.JSONDecodeError:
                    pass
    except WebSocketDisconnect:
        pass
    finally:
        await s.close()
        log.info("Затворена връзка %s", peer)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=settings.host, port=settings.port, ws_max_size=2**20)
