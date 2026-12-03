"""
BG STT сървър – стрийминг транскрипция на български през WebSocket.

Протокол  ws://HOST:8000/ws/stt[?token=...&station=ИМЕ]   (station = работно място; по подразбиране IP)
  клиент → сървър
    binary : PCM int16 little-endian, 16 kHz, mono (произволни парчета, напр. 100 ms)
    text   : {"type": "flush"}  – приключи текущия сегмент веднага (напр. пуснат PTT бутон)
             {"type": "reset"}  – изхвърли текущия сегмент без резултат
             {"type": "state"}  – изпрати текущото изделие (measurements, event "init")
             {"type": "next"}   – ново изделие (само ако текущото има записи)
             {"type": "delete"} – изтрий последния запис (като гласовото „изтрий“)
  сървър → клиент
    {"type": "ready"}
  Двигатели (ASR_BACKEND): parakeet (локален модел + Silero VAD) | chrome (Google Chrome Web Speech) | dummy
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
        self.chrome = None
        self.correct = Corrector(settings.corrections_file)
        self.commands = CommandMatcher(settings.commands_file)
        self.store = Storage(settings.db_path) if self.commands.enabled else None
        # един worker → GPU/CPU заявките се сериализират, без борба за паметта
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="asr")
        if settings.asr_backend == "chrome":
            from chrome_asr import ChromeBridge
            self.chrome = ChromeBridge()
            self.asr = self.vad = self.denoise = None
            return
        self.asr = load_asr()
        self.vad = load_vad()
        self.denoise = load_denoiser()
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
    if ENG.chrome is not None:
        # Chrome отваря страница от този сървър → пускаме го, след като uvicorn вече слуша
        asyncio.get_running_loop().call_later(0.5, lambda: asyncio.ensure_future(_start_chrome()))
    log.info("Готов на %s:%s (двигател: %s)", settings.host, settings.port, settings.asr_backend)
    yield
    if ENG.chrome is not None:
        await ENG.chrome.stop()
    ENG.pool.shutdown(wait=False)


CHROME_READY = asyncio.Event()


async def _start_chrome() -> None:
    log.info("Стартирам Chrome двигателя…")
    try:
        await ENG.chrome.start(ENG.commands.phrases())
        CHROME_READY.set()
    except BaseException as e:  # noqa: BLE001
        log.error("Chrome не може да се пусне: %r – провери с: python chrome_check.py", e)


app = FastAPI(title="BG STT", lifespan=lifespan)
STATIC = Path(__file__).with_name("static")


@app.get("/chrome-worker.html")
async def chrome_worker_page():
    from fastapi.responses import FileResponse
    return FileResponse(STATIC / "chrome-worker.html")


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
CURSORS: dict[str, str | None] = {}   # станция → маркирана стойност (ключ на команда)
PAUSED: dict[str, bool] = {}          # станция → на пауза (командите не се изпълняват, освен „продължи“)


class Session:
    def __init__(self, ws: WebSocket, peer: str = "?", station: str = "") -> None:
        self.ws, self.peer, self.station = ws, peer, station or peer.split(":")[0]
        self.seg = Segmenter(ENG.vad.new_stream(), ENG.vad.HOP) if ENG.vad is not None else None
        self.sid = ""
        self.speech_end = time.monotonic()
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
                await self.deliver_final(seg_id, text, round(len(audio) / SR, 2), time.monotonic() - t_end)
            except Exception as e:  # noqa: BLE001
                log.exception("ASR грешка")
                await self.send({"type": "error", "message": str(e)})

    async def deliver_final(self, seg_id: int, text: str, duration: float, latency: float) -> None:
        cmd = ENG.commands.match(text) if text else None
        if PAUSED.get(self.station) and ENG.store is not None:
            if cmd is not None and cmd.id == "resume":
                await self.send({"type": "command", "seg": seg_id, **self._cmd_out(cmd)})
                await self._apply(cmd)
            log.info("[%s] (пауза) %r → %s", self.station, text, "продължи" if cmd and cmd.id == "resume" else "пренебрегнато")
            return
        latency = round(latency, 3)
        await self.send({"type": "final", "seg": seg_id, "text": text if settings.send_text else "",
                         "duration": duration, "latency": latency, "command": cmd.id if cmd else None})
        if cmd is not None:
            await self.send({"type": "command", "seg": seg_id, **self._cmd_out(cmd)})
            await self._apply(cmd)
        log.info("[%s] %r → %s %s(%.2f) %.0f ms", self.station, text,
                 cmd.id if cmd and cmd.id else "—",
                 f"{cmd.label} " if cmd and cmd.id else (f"[{cmd.reason}] " if cmd else ""),
                 cmd.score if cmd else 0, latency * 1000)

    @staticmethod
    def _cmd_out(cmd) -> dict:
        d = cmd.as_dict()
        if settings.send_text:
            return d
        d["text"], d["slots"] = "", {}
        if not d["id"]:
            # позната команда с грешно/липсващо число – причината остава; иначе само „Неразпозната команда“
            known = cmd.reason and not cmd.reason.startswith("не разпознах")
            d["label"] = "Неразпозната команда"
            d["reason"] = cmd.reason if known else ""
        return d

    # ---- резултати от таба на Chrome
    async def on_chrome(self, m: dict) -> None:
        t = m.get("type")
        if t == "speech":
            if m.get("active"):
                self.seg_id += 1
            else:
                self.speech_end = time.monotonic()
            await self.send({"type": "speech", "active": bool(m.get("active")), "seg": self.seg_id})
        elif t == "partial" and settings.send_text:
            await self.send({"type": "partial", "seg": self.seg_id, "text": ENG.correct(m.get("text", ""))})
        elif t == "final":
            text = ENG.correct(m.get("text", ""))
            if text:
                await self.deliver_final(self.seg_id, text, 0.0, max(0.0, time.monotonic() - self.speech_end))
        elif t == "error":
            log.warning("[%s] Chrome: %s", self.station, m.get("error"))
            await self.send({"type": "error", "message": "chrome: " + str(m.get("error"))})
        elif t == "status":
            log.info("[%s] Chrome: %s", self.station, m.get("status"))

    # ---- измервания: всеки запис е нов ред в базата (в реда на въвеждане)
    @property
    def cursor(self) -> str | None:
        c = CURSORS.get(self.station)
        return c if c in ENG.commands.order else (ENG.commands.order[0] if ENG.commands.order else None)

    @cursor.setter
    def cursor(self, key: str | None) -> None:
        CURSORS[self.station] = key

    def state(self, event: str, key: str | None = None) -> dict:
        st = ENG.store
        return ENG.commands.state(st.current_values(self.station), st.garment(self.station), event, key,
                                  st.entries(self.station), self.station, self.cursor,
                                  PAUSED.get(self.station, False))

    async def _pause(self, on: bool) -> None:
        PAUSED[self.station] = on
        log.info("[%s] %s", self.station, "пауза" if on else "продължава")
        await self.send(self.state("pause" if on else "resume"))

    def _set(self, key: str, value: float, text: str) -> None:
        st = ENG.store
        st.add(self.station, key, ENG.commands.labels.get(key, key), value, text)
        self.cursor = ENG.commands.after_set(key, st.current_values(self.station))

    async def _apply(self, cmd) -> None:
        if not cmd.id or ENG.store is None:
            return
        st, key = ENG.store, None
        if cmd.id == "delete":
            row = st.delete_last(self.station)
            event = "delete" if row else "delete_empty"
            key = row["key"] if row else None
            if row:
                self.cursor = row["key"]                     # маркерът – на изтритата стойност
                log.info("[%s] изтрит запис #%d %s %s", self.station, row["id"], row["label"], row["value"])
        elif cmd.id == "next":
            g = st.next_garment(self.station)
            self.cursor = None                               # → първата стойност
            event = "next"
            log.info("[%s] ново изделие №%d", self.station, g)
        elif cmd.id in ("pause", "resume"):
            await self._pause(cmd.id == "pause")
            return
        elif cmd.id in ("forward", "back"):
            self.cursor = ENG.commands.move(self.cursor, 1 if cmd.id == "forward" else -1)
            key, event = self.cursor, "move"
            log.info("[%s] маркер → %s", self.station, ENG.commands.labels.get(key, key))
        elif cmd.id == "value" and cmd.value is not None:
            key, event = self.cursor, "set"
            if key is None:
                return
            self._set(key, cmd.value, cmd.text)
            log.info("[%s] %s = %s (маркер)", self.station, ENG.commands.labels.get(key, key), cmd.value)
        elif cmd.value is not None:
            key, event = cmd.id, "set"
            self._set(cmd.id, cmd.value, cmd.text)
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
            if seg_id > self.closed_upto and seg_id == self.seg_id and text and settings.send_text:
                await self.send({"type": "partial", "seg": seg_id, "text": text})
        finally:
            self.partial_busy = False

    async def on_audio(self, data: bytes) -> None:
        if ENG.chrome is not None:
            await ENG.chrome.send_audio(self, data)
            return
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
        if (settings.partials and settings.send_text and self.seg.active and not self.partial_busy
                and now - self.last_partial >= settings.partial_interval_s
                and len(self.seg.frames) * self.seg.hop >= SR // 2):
            self.partial_busy, self.last_partial = True, now
            asyncio.create_task(self._partial(self.seg.audio(), self.seg_id))

    async def on_control(self, msg: dict) -> None:
        t = msg.get("type")
        # управление на изделието от страницата (диалогът) – работи и с двата двигателя
        if t in ("state", "next", "delete", "move", "select", "pause", "resume") and ENG.store is not None:
            if t in ("pause", "resume"):                   # бутон Пауза / Продължи на страницата
                await self._pause(t == "pause")
            elif t == "state":
                await self.send(self.state("init"))
            elif t == "next":
                g = ENG.store.next_garment(self.station, only_if_used=True)
                self.cursor = None
                PAUSED[self.station] = False                 # нов диалог/изделие – без пауза
                log.info("[%s] изделие №%d (от страницата)", self.station, g)
                await self.send(self.state("next"))
            elif t == "move":                                # {"type":"move","dir":1|-1}
                self.cursor = ENG.commands.move(self.cursor, 1 if int(msg.get("dir", 1)) >= 0 else -1)
                await self.send(self.state("move", self.cursor))
            elif t == "select":                              # {"type":"select","key":"sako_gore"} – клик върху клетка
                if msg.get("key") in ENG.commands.order:
                    self.cursor = msg["key"]
                await self.send(self.state("move", self.cursor))
            else:
                row = ENG.store.delete_last(self.station)
                if row:
                    self.cursor = row["key"]
                await self.send(self.state("delete" if row else "delete_empty", row["key"] if row else None))
            return
        if ENG.chrome is not None:
            if t == "flush":
                await ENG.chrome.flush(self)
            return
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
        if ENG.chrome is not None:
            await ENG.chrome.detach(self)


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
    w.writerow(["№", "час", "работно място", "изделие", "позиция", "стойност см", "чух", "състояние"])
    for r in rows:
        state = "изтрит" if r["deleted"] else ("заменен" if r.get("replaced") else "")
        w.writerow([r["id"], r["ts"], r["station"], r["garment"], r["label"],
                    str(r["value"]).replace(".", ","), r["text"], state])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=measurements.csv"})


@app.websocket("/ws/chrome-worker")
async def ws_chrome_worker(ws: WebSocket):
    if ENG.chrome is None or (ws.client and ws.client.host not in ("127.0.0.1", "::1")):
        await ws.close(code=4403)
        return
    await ws.accept()
    session = ENG.chrome.register(ws.query_params.get("sid", ""), ws)
    if session is None:
        await ws.close(code=4404)
        return
    try:
        while True:
            msg = await ws.receive_text()
            try:
                await session.on_chrome(json.loads(msg))
            except Exception:  # noqa: BLE001
                log.exception("chrome съобщение")
    except WebSocketDisconnect:
        pass


@app.websocket("/ws/stt")
async def ws_stt(ws: WebSocket):
    if settings.auth_token and ws.query_params.get("token") != settings.auth_token:
        await ws.close(code=4401)
        return
    await ws.accept()
    peer = f"{ws.client.host}:{ws.client.port}" if ws.client else "?"
    s = Session(ws, peer, ws.query_params.get("station", ""))
    log.info("Връзка от %s (работно място: %s)", peer, s.station)
    if ENG.chrome is not None:
        try:
            await asyncio.wait_for(CHROME_READY.wait(), 60)
            await ENG.chrome.attach(s)
        except asyncio.TimeoutError:
            log.error("Chrome не е готов след 60 сек – виж грешката при „Стартирам Chrome двигателя“")
            await s.send({"type": "error", "message": "chrome: не е готов"})
        except Exception as e:  # noqa: BLE001
            log.error("Chrome таб: %r", e)
            await s.send({"type": "error", "message": f"chrome: {e!r}"})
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

    # Playwright (Chrome) засича с uvloop → в режим chrome стандартният asyncio
    loop = "asyncio" if settings.asr_backend == "chrome" else "auto"
    uvicorn.run(app, host=settings.host, port=settings.port, ws_max_size=2**20, loop=loop)
