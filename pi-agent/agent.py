"""
Pi агент: микрофон → STT сървър → локален WebSocket за kiosk страницата.

Страницата се свързва към ws://127.0.0.1:8765 (localhost → без HTTPS).

  страница → агент
    {"type": "ptt", "pressed": true|false}   – натисни-и-говори (MODE=ptt)
    {"type": "mute"} / {"type": "unmute"}    – спира/пуска изпращането
    {"type": "flush"}                        – приключи изречението веднага
  агент → страница
    всичко от сървъра (partial, final, speech, error) +
    {"type": "status", "server": "connected|disconnected", "mic": "ok|error",
     "mode": "continuous|ptt", "sending": bool}
    {"type": "level", "rms": 0.012}          – ниво на микрофона (~10/сек)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

import numpy as np
import sounddevice as sd
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

# ------------------------------------------------------------------ настройки
_env = Path(__file__).with_name(".env")
if _env.exists():
    for _l in _env.read_text(encoding="utf-8").splitlines():
        if _l.strip() and not _l.startswith("#") and "=" in _l:
            k, v = _l.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

SERVER_URL = os.getenv("STT_SERVER_URL", "ws://192.168.1.10:8000/ws/stt")
STT_TOKEN = os.getenv("STT_TOKEN", "")
LOCAL_HOST = os.getenv("LOCAL_HOST", "127.0.0.1")
LOCAL_PORT = int(os.getenv("LOCAL_PORT", "8765"))
MIC_DEVICE = os.getenv("MIC_DEVICE", "")          # част от името; празно = по подразбиране
CAPTURE_RATE = int(os.getenv("CAPTURE_RATE", "16000"))
MODE = os.getenv("MODE", "continuous")            # continuous | ptt
GAIN = float(os.getenv("MIC_GAIN", "1.0"))
TARGET_RATE = 16000
BLOCK_MS = 100

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s agent: %(message)s")
log = logging.getLogger("agent")


class Agent:
    def __init__(self) -> None:
        self.clients: set = set()
        self.audio_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=30)
        self.server_ws = None
        self.mic_ok = False
        self.muted = False
        self.ptt_pressed = False
        self.last_block = 0.0
        self.loop: asyncio.AbstractEventLoop | None = None

    # ---------------------------------------------------------------- статус
    @property
    def sending(self) -> bool:
        if self.muted or self.server_ws is None:
            return False
        return self.ptt_pressed if MODE == "ptt" else True

    def status(self) -> dict:
        return {"type": "status", "server": "connected" if self.server_ws else "disconnected",
                "mic": "ok" if self.mic_ok else "error", "mode": MODE, "sending": self.sending}

    async def broadcast(self, msg: dict | str) -> None:
        data = msg if isinstance(msg, str) else json.dumps(msg, ensure_ascii=False)
        for c in list(self.clients):
            try:
                await c.send(data)
            except ConnectionClosed:
                self.clients.discard(c)

    # ------------------------------------------------------------- микрофон
    def _find_device(self):
        if not MIC_DEVICE:
            return None
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0 and MIC_DEVICE.lower() in d["name"].lower():
                return i
        log.warning("Микрофон '%s' не е намерен, ползвам този по подразбиране", MIC_DEVICE)
        return None

    def _callback(self, indata, frames, t, status) -> None:  # нишка на PortAudio
        if status:
            log.debug("audio status: %s", status)
        self.last_block = time.monotonic()
        block = indata[:, 0].copy()
        self.loop.call_soon_threadsafe(self._enqueue, block)

    def _enqueue(self, block: np.ndarray) -> None:
        x = block.astype(np.float32) / 32768.0
        if CAPTURE_RATE != TARGET_RATE:
            from scipy.signal import resample_poly
            x = resample_poly(x, TARGET_RATE, CAPTURE_RATE).astype(np.float32)
        if GAIN != 1.0:
            x = np.clip(x * GAIN, -1, 1)
        rms = float(np.sqrt(np.mean(x ** 2)))
        asyncio.ensure_future(self.broadcast({"type": "level", "rms": round(rms, 4)}))
        if not self.sending:
            return
        if self.audio_q.full():          # реално време: старото се изхвърля
            self.audio_q.get_nowait()
        self.audio_q.put_nowait((x * 32767).astype("<i2").tobytes())

    async def mic_loop(self) -> None:
        while True:
            try:
                dev = self._find_device()
                with sd.InputStream(samplerate=CAPTURE_RATE, channels=1, dtype="int16",
                                    blocksize=CAPTURE_RATE * BLOCK_MS // 1000,
                                    device=dev, callback=self._callback):
                    log.info("Микрофон: %s", sd.query_devices(dev, "input")["name"])
                    self.last_block = time.monotonic()
                    self.mic_ok = True
                    await self.broadcast(self.status())
                    while time.monotonic() - self.last_block < 3:   # watchdog: USB изваден
                        await asyncio.sleep(0.5)
                    log.warning("Няма звук от микрофона 3 сек – рестартирам")
            except Exception as e:  # noqa: BLE001
                log.error("Микрофон грешка: %s", e)
            self.mic_ok = False
            await self.broadcast(self.status())
            await asyncio.sleep(3)
            try:
                sd._terminate(); sd._initialize()   # преоткриване на USB устройства
            except Exception:  # noqa: BLE001
                pass

    # --------------------------------------------------------------- сървър
    async def server_loop(self) -> None:
        url = SERVER_URL + (f"?token={STT_TOKEN}" if STT_TOKEN else "")
        backoff = 1
        while True:
            try:
                async with connect(url, ping_interval=10, ping_timeout=10, max_size=2**20) as ws:
                    log.info("Свързан със сървъра %s", SERVER_URL)
                    self.server_ws, backoff = ws, 1
                    await self.broadcast(self.status())
                    sender = asyncio.create_task(self._send_audio(ws))
                    try:
                        async for msg in ws:
                            if isinstance(msg, str):
                                await self.broadcast(msg)
                    finally:
                        sender.cancel()
            except Exception as e:  # noqa: BLE001
                log.warning("Сървърът не е достъпен (%s), нов опит след %ss", e, backoff)
            self.server_ws = None
            await self.broadcast(self.status())
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10)

    async def _send_audio(self, ws) -> None:
        while not self.audio_q.empty():
            self.audio_q.get_nowait()
        while True:
            await ws.send(await self.audio_q.get())

    async def to_server(self, obj: dict) -> None:
        if self.server_ws is not None:
            try:
                await self.server_ws.send(json.dumps(obj))
            except ConnectionClosed:
                pass

    # ------------------------------------------------------ локален WebSocket
    async def local_handler(self, ws) -> None:
        self.clients.add(ws)
        await ws.send(json.dumps(self.status()))
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue
                t = msg.get("type")
                if t == "ptt":
                    pressed = bool(msg.get("pressed"))
                    if self.ptt_pressed and not pressed:
                        await asyncio.sleep(0.25)        # опашката на думата
                        self.ptt_pressed = False
                        await self.to_server({"type": "flush"})
                    else:
                        self.ptt_pressed = pressed
                elif t == "mute":
                    self.muted = True
                    await self.to_server({"type": "flush"})
                elif t == "unmute":
                    self.muted = False
                elif t == "flush":
                    await self.to_server({"type": "flush"})
                await self.broadcast(self.status())
        finally:
            self.clients.discard(ws)

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        async with serve(self.local_handler, LOCAL_HOST, LOCAL_PORT):
            log.info("Локален WebSocket: ws://%s:%s (режим %s)", LOCAL_HOST, LOCAL_PORT, MODE)
            await asyncio.gather(self.mic_loop(), self.server_loop())


if __name__ == "__main__":
    try:
        asyncio.run(Agent().run())
    except KeyboardInterrupt:
        pass
