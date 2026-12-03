"""
Лек агент – САМО стандартната библиотека на Python (3.7+), без numpy/sounddevice/websockets.
За стари устройства (напр. Arch ARM от 2019 г. с Python 3.7) – не се инсталира нищо.

Звук:  запис през `parec` (PulseAudio), `arecord` или директно през libasound (ALSA, ctypes),
       16 kHz моно; сигнали през `paplay`, `aplay` или директно през libasound.
Bluetooth (ако има bluetoothctl): включва адаптера, свързва сдвоените слушалки, превключва ги в
профил с микрофон (PulseAudio) и праща статус; страницата може да търси/сдвоява (bt_* съобщения).
Протоколът към сървъра и към страницата е същият като на agent.py:
  ws://127.0.0.1:8765  ← страницата (status, level, partial, final, command, measurements…)
  ws://СЪРВЪР:8000/ws/stt?station=…  → сървъра

    python3 agent_lite.py
"""
import array
import asyncio
import base64
import hashlib
import json
import logging
import math
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode, urlparse

try:
    import websockets                                 # ако е инсталиран (напр. 11.0.3 – поддържа 3.7)
    from websockets.exceptions import ConnectionClosed as _LibClosed
except ImportError:
    websockets = None

try:
    import audioop                                    # 3.7–3.12
except ImportError:                                   # 3.13+
    audioop = None

sys.path.insert(0, str(Path(__file__).parent))
from pulse_select import bt_headset_profile, pulse_available, pulse_choose, pulse_set_default_sink  # noqa: E402
import bt_ctl  # noqa: E402
import alsa_ctypes  # noqa: E402

# ------------------------------------------------------------------ настройки
try:
    from settings import load_env
    load_env(Path(__file__).with_name(".env"))
except Exception:  # noqa: BLE001
    _env = Path(__file__).with_name(".env")
    if _env.exists():
        for _l in _env.read_text(encoding="utf-8").splitlines():
            _l = _l.strip()
            if _l and not _l.startswith("#") and "=" in _l:
                k, v = _l.split("=", 1)
                os.environ.setdefault(k.strip(), v.split(" #")[0].strip())

SERVER_URL = os.getenv("STT_SERVER_URL", "ws://192.168.1.10:8000/ws/stt")
STT_TOKEN = os.getenv("STT_TOKEN", "")
STATION_ID = os.getenv("STATION_ID", "") or socket.gethostname()
LOCAL_HOST = os.getenv("LOCAL_HOST", "127.0.0.1")
LOCAL_PORT = int(os.getenv("LOCAL_PORT", "8765"))
MODE = os.getenv("MODE", "continuous")
GAIN = float(os.getenv("MIC_GAIN", "1.0"))
MIC_DEVICE = os.getenv("MIC_DEVICE", "").strip()
FEEDBACK = os.getenv("FEEDBACK", "beep").lower()
FEEDBACK_VOLUME = float(os.getenv("FEEDBACK_VOLUME", "0.25"))
BLUETOOTH = os.getenv("BLUETOOTH", "auto").lower()          # auto | off
RATE = 16000
CHUNK = RATE // 10 * 2                                 # 100 ms, int16

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s agent: %(message)s")
log = logging.getLogger("agent")


# =========================================================== минимален WebSocket
class WSClosed(Exception):
    pass


class WS:
    """RFC 6455 – текст, двоични, ping/pong, close. client=True → маскира изходящите рамки."""

    def __init__(self, reader, writer, client):
        self.r, self.w, self.client = reader, writer, client
        self.closed = False
        self._lock = asyncio.Lock()

    async def _send_frame(self, opcode, payload):
        if self.closed:
            raise WSClosed()
        head = bytearray([0x80 | opcode])
        n = len(payload)
        mask_bit = 0x80 if self.client else 0
        if n < 126:
            head.append(mask_bit | n)
        elif n < 65536:
            head.append(mask_bit | 126)
            head += struct.pack("!H", n)
        else:
            head.append(mask_bit | 127)
            head += struct.pack("!Q", n)
        if self.client:
            key = os.urandom(4)
            head += key
            payload = _mask(payload, key)
        async with self._lock:
            try:
                self.w.write(bytes(head) + payload)
                await self.w.drain()
            except (ConnectionError, OSError):
                self.closed = True
                raise WSClosed()

    async def send(self, data):
        if isinstance(data, str):
            await self._send_frame(0x1, data.encode("utf-8"))
        else:
            await self._send_frame(0x2, bytes(data))

    async def recv(self):
        """Връща str или bytes; отговаря сам на ping; при close → WSClosed."""
        buf, first_op = b"", None
        while True:
            try:
                h = await self.r.readexactly(2)
                op, n = h[0] & 0x0F, h[1] & 0x7F
                masked = h[1] & 0x80
                if n == 126:
                    n = struct.unpack("!H", await self.r.readexactly(2))[0]
                elif n == 127:
                    n = struct.unpack("!Q", await self.r.readexactly(8))[0]
                key = await self.r.readexactly(4) if masked else None
                data = await self.r.readexactly(n) if n else b""
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self.closed = True
                raise WSClosed()
            if key:
                data = _mask(data, key)
            if op == 0x8:
                try:
                    await self._send_frame(0x8, data[:2])
                except WSClosed:
                    pass
                self.closed = True
                raise WSClosed()
            if op == 0x9:
                await self._send_frame(0xA, data)
                continue
            if op == 0xA:
                continue
            if op in (0x1, 0x2):
                first_op, buf = op, data
            else:                                       # продължение
                buf += data
            if h[0] & 0x80:                             # FIN
                return buf.decode("utf-8", "replace") if first_op == 0x1 else buf

    async def close(self):
        if not self.closed:
            try:
                await self._send_frame(0x8, struct.pack("!H", 1000))
            except WSClosed:
                pass
        self.closed = True
        try:
            self.w.close()
        except Exception:  # noqa: BLE001
            pass


def _mask(data, key):
    """XOR маскиране без numpy – цялото съобщение като едно голямо число."""
    n = len(data)
    kk = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "little") ^ int.from_bytes(kk, "little")).to_bytes(n, "little")


class LibWS:
    """Същият интерфейс (send/recv/close/WSClosed) върху библиотеката websockets."""

    def __init__(self, ws):
        self.ws = ws

    @property
    def closed(self):
        return self.ws.closed

    async def send(self, data):
        try:
            await self.ws.send(data)
        except _LibClosed:
            raise WSClosed()

    async def recv(self):
        try:
            return await self.ws.recv()
        except _LibClosed:
            raise WSClosed()

    async def close(self):
        try:
            await self.ws.close()
        except Exception:  # noqa: BLE001
            pass


_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


async def ws_connect(url, timeout=10):
    if websockets is not None:
        ws = await asyncio.wait_for(websockets.connect(url, ping_interval=10, ping_timeout=10,
                                                       max_size=2 ** 20, close_timeout=2), timeout)
        return LibWS(ws)
    u = urlparse(url)
    host, port = u.hostname, u.port or 80
    path = u.path + ("?" + u.query if u.query else "")
    r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    w.write(("GET {} HTTP/1.1\r\nHost: {}:{}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
             "Sec-WebSocket-Key: {}\r\nSec-WebSocket-Version: 13\r\n\r\n").format(path, host, port, key).encode())
    await w.drain()
    head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout)
    if b" 101 " not in head.split(b"\r\n", 1)[0]:
        w.close()
        raise ConnectionError("отказана връзка: " + head.split(b"\r\n", 1)[0].decode(errors="replace"))
    return WS(r, w, client=True)


async def ws_accept(reader, writer):
    head = await reader.readuntil(b"\r\n\r\n")
    key = None
    for line in head.decode(errors="replace").split("\r\n"):
        if line.lower().startswith("sec-websocket-key:"):
            key = line.split(":", 1)[1].strip()
    if not key:
        writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        return None
    acc = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
    writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  "Sec-WebSocket-Accept: {}\r\n\r\n").format(acc).encode())
    await writer.drain()
    return WS(reader, writer, client=False)


# =================================================================== звук
def rms(pcm):
    if audioop:
        return audioop.rms(pcm, 2) / 32768.0
    a = array.array("h", pcm)
    return math.sqrt(sum(x * x for x in a[::4]) / max(1, len(a) // 4)) / 32768.0


def gain(pcm, g):
    if g == 1.0:
        return pcm
    if audioop:
        return audioop.mul(pcm, 2, g)
    a = array.array("h", pcm)
    return array.array("h", (max(-32768, min(32767, int(x * g))) for x in a)).tobytes()


def tone(freq, ms, vol, buzz=False):
    n = int(RATE * ms / 1000)
    fade = int(RATE * 0.008)
    a = array.array("h")
    for i in range(n):
        x = math.sin(2 * math.pi * freq * i / RATE)
        if buzz:
            x = (0.6 if x >= 0 else -0.6) + 0.4 * x
        env = min(1.0, i / fade, (n - 1 - i) / fade)
        a.append(int(x * env * vol * 32767))
    return a.tobytes()


def silence(ms):
    return b"\0\0" * int(RATE * ms / 1000)


class Feedback:
    def __init__(self):
        v = FEEDBACK_VOLUME
        self.player = None
        if shutil.which("paplay") and pulse_available():
            self.player = ["paplay", "--raw", "--rate=16000", "--format=s16le", "--channels=1", "--latency-msec=100"]
        elif shutil.which("aplay"):
            self.player = ["aplay", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw"]
        self.sounds = {
            "ok": tone(880, 70, v) + silence(30) + tone(1320, 90, v),
            "complete": tone(880, 70, v) + silence(30) + tone(1175, 70, v) + silence(30) + tone(1568, 140, v),
            "error": tone(220, 120, v * .8, True) + silence(60) + tone(220, 160, v * .8, True),
            "delete": tone(990, 80, v) + silence(30) + tone(660, 140, v),
            "next": tone(740, 300, v),
        }
        self.busy = False
        self.alsa_out = None          # задава се от агента, когато записът е през ALSA
        if not self.player and alsa_ctypes.available():
            self.alsa_out = "default"
        log.info("Обратна връзка: %s (%s)", FEEDBACK,
                 self.player[0] if self.player else ("ALSA" if self.alsa_out else "няма плейър"))

    def _alsa_play(self, data):
        pcm = alsa_ctypes.AlsaPCM(self.alsa_out, capture=False)
        try:
            pcm.write(data)
        finally:
            pcm.close()

    def play(self, name):
        if FEEDBACK == "off" or self.busy or not (self.player or self.alsa_out):
            return
        self.busy = True

        async def run():
            try:
                if not self.player:
                    await asyncio.get_running_loop().run_in_executor(
                        None, self._alsa_play, self.sounds[name] + silence(50))
                    return
                p = await asyncio.create_subprocess_exec(*self.player, stdin=subprocess.PIPE,
                                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                await p.communicate(self.sounds[name] + silence(50))
            except Exception as e:  # noqa: BLE001
                log.warning("Звук: %s", e)
            finally:
                self.busy = False
        asyncio.ensure_future(run())

    def on_message(self, m):
        t = m.get("type")
        if t == "command" and m.get("id") is None and m.get("label"):
            self.play("error")
        elif t == "measurements":
            ev = m.get("event")
            if ev == "set":
                self.play("complete" if m.get("complete") else "ok")
            elif ev == "delete":
                self.play("delete")
            elif ev == "delete_empty":
                self.play("error")
            elif ev == "next":
                self.play("next")


# ================================================================== агент
class Agent:
    def __init__(self):
        self.clients = set()
        self.audio_q = asyncio.Queue(maxsize=30)
        self.server = None
        self.mic_ok = False
        self.mic_name, self.mic_kind = "", ""
        self.muted = False
        self.ptt = False
        self.fb = Feedback()
        self.use_pulse = False
        self._pulse_checked = 0.0
        self._refresh_pulse(force=True)
        self.rec_proc = None
        self.last_level = 0.0
        self.bt_enabled = BLUETOOTH != "off" and bt_ctl.available()
        self.bt = {"available": False, "powered": False, "devices": [], "busy": ""}
        self.bt_lock = None                 # asyncio.Lock – създава се в цикъла
        self.bt_last_connect = {}

    @property
    def sending(self):
        if self.muted or self.server is None:
            return False
        return self.ptt if MODE == "ptt" else True

    def status(self):
        return {"type": "status", "server": "connected" if self.server else "disconnected",
                "mic": "ok" if self.mic_ok else "error", "mode": MODE, "sending": self.sending,
                "mic_name": self.mic_name, "mic_kind": self.mic_kind,
                "bt": dict(self.bt, enabled=self.bt_enabled)}

    async def broadcast(self, msg):
        data = msg if isinstance(msg, str) else json.dumps(msg, ensure_ascii=False)
        for c in list(self.clients):
            try:
                await c.send(data)
            except WSClosed:
                self.clients.discard(c)

    # ------------------------------------------------------------ микрофон
    def _refresh_pulse(self, force=False):
        """PulseAudio може да тръгне след агента (boot, рестарт) – проверяваме пак на ~5 сек."""
        if self.use_pulse:
            return True
        now = time.monotonic()
        if not force and now - self._pulse_checked < 5:
            return False
        self._pulse_checked = now
        ok = pulse_available() and bool(
            shutil.which("parec") or shutil.which("parecord") or shutil.which("pacat"))
        if ok:
            self.use_pulse = True
            if not force:
                log.info("PulseAudio вече е достъпен – превключвам към него")
            if shutil.which("paplay"):
                self.fb.player = ["paplay", "--raw", "--rate=16000", "--format=s16le",
                                  "--channels=1", "--latency-msec=100"]
        return ok

    def _recorder(self):
        """(команда, етикет, вид, ключ) – parec (PulseAudio) или arecord (ALSA)."""
        self._refresh_pulse()
        c = pulse_choose(MIC_DEVICE) if self.use_pulse else None
        if self.use_pulse and c is None and not shutil.which("arecord") and alsa_ctypes.available():
            if not getattr(self, "_warned_pulse", False):
                log.warning("PulseAudio не вижда микрофон – записвам директно през ALSA")
                self._warned_pulse = True
        elif self.use_pulse:
            if c is None:
                raise RuntimeError("PulseAudio не вижда микрофон")
            pulse_set_default_sink(c["source"])
            rec = shutil.which("parec") or shutil.which("parecord") or shutil.which("pacat")
            if not rec:
                raise RuntimeError("няма parec (пакет libpulse/pulseaudio)")
            cmd = [rec, "--raw", "--format=s16le", "--rate=16000", "--channels=1",
                   "--latency-msec=50", "--device=" + c["source"]]
            if os.path.basename(rec) == "pacat":
                cmd.insert(1, "--record")
            return cmd, c["label"], c["kind"], c["key"]
        if shutil.which("arecord"):
            dev = ["-D", MIC_DEVICE] if MIC_DEVICE else []
            return (["arecord", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw"] + dev,
                    MIC_DEVICE or "ALSA по подразбиране", "other", "alsa:" + MIC_DEVICE)
        if alsa_ctypes.available():
            c = alsa_ctypes.choose(MIC_DEVICE)
            if c is None:
                raise RuntimeError("ALSA не вижда карта с микрофон (/proc/asound/cards)")
            dev_in, dev_out, label, kind = c
            return ("alsa", dev_in, dev_out), label, kind, "alsa-lib:" + dev_in
        raise RuntimeError("няма PulseAudio (parec), arecord, нито libasound")

    async def mic_loop(self):
        while True:
            try:
                cmd, label, kind, key = self._recorder()
                loop = asyncio.get_running_loop()
                alsa_pcm = None
                if cmd[0] == "alsa":
                    alsa_pcm = await loop.run_in_executor(None, lambda: alsa_ctypes.AlsaPCM(cmd[1], capture=True))
                    self.fb.player = None              # без PulseAudio paplay не работи → сигналите през ALSA
                    self.fb.alsa_out = cmd[2]
                    snap = alsa_ctypes.snapshot()
                    label = label + " – ALSA"
                else:
                    self.rec_proc = await asyncio.create_subprocess_exec(
                        *cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.mic_ok, self.mic_name, self.mic_kind = True, label, kind
                log.info("Микрофон [%s]: %s", kind, label)
                await self.broadcast(self.status())
                next_check = time.monotonic() + 2
                try:
                    while True:
                        try:
                            if alsa_pcm is not None:
                                pcm = await asyncio.wait_for(loop.run_in_executor(None, alsa_pcm.read, CHUNK // 2), 3)
                            else:
                                pcm = await asyncio.wait_for(self.rec_proc.stdout.readexactly(CHUNK), 3)
                        except asyncio.TimeoutError:
                            log.warning("Няма звук от микрофона 3 сек – рестартирам")
                            break
                        except asyncio.IncompleteReadError:
                            err = (await self.rec_proc.stderr.read()).decode(errors="replace").strip()
                            log.warning("Записът спря: %s", err or "процесът приключи")
                            break
                        except alsa_ctypes.AlsaError as e:
                            log.warning("Записът спря: %s", e)
                            break
                        self._on_pcm(gain(pcm, GAIN))
                        if time.monotonic() >= next_check:
                            next_check = time.monotonic() + 2
                            if alsa_pcm is not None:
                                if alsa_ctypes.snapshot() != snap:          # USB включен/изваден
                                    log.info("Промяна в звуковите карти – превключвам")
                                    break
                                if self._refresh_pulse():                   # напр. свързани BT слушалки
                                    c = await loop.run_in_executor(None, pulse_choose, MIC_DEVICE)
                                    if c is not None:
                                        log.info("PulseAudio вече вижда микрофон (%s) – превключвам", c["label"])
                                        break
                            elif self.use_pulse:
                                c = await loop.run_in_executor(None, pulse_choose, MIC_DEVICE)
                                if c is None or c["key"] != key:
                                    log.info("Промяна в микрофоните – превключвам")
                                    break
                finally:
                    if alsa_pcm is not None:
                        alsa_pcm.close()
                await self.to_server({"type": "flush"})
            except Exception as e:  # noqa: BLE001
                log.error("Микрофон: %s", e)
            if self.rec_proc and self.rec_proc.returncode is None:
                self.rec_proc.kill()
            self.mic_ok = False
            await self.broadcast(self.status())
            await asyncio.sleep(2)

    def _on_pcm(self, pcm):
        now = time.monotonic()
        if now - self.last_level >= 0.1:
            self.last_level = now
            asyncio.ensure_future(self.broadcast({"type": "level", "rms": round(rms(pcm), 4)}))
        if not self.sending:
            return
        if self.audio_q.full():
            self.audio_q.get_nowait()
        self.audio_q.put_nowait(pcm)

    # ------------------------------------------------------------ Bluetooth
    async def _bt(self, fn, *args):
        """Блокираща bluetoothctl операция в отделна нишка, една по една."""
        async with self.bt_lock:
            return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

    async def bt_refresh(self):
        st = await self._bt(bt_ctl.status)
        st["busy"] = self.bt.get("busy", "")
        changed = st != self.bt
        self.bt = st
        if changed:
            await self.broadcast(self.status())
        return st

    async def bt_loop(self):
        if not self.bt_enabled:
            return
        log.info("Bluetooth: управление през bluetoothctl")
        while True:
            try:
                st = await self.bt_refresh()
                if st["available"] and not st["powered"]:
                    log.info("Bluetooth: включвам адаптера")
                    await self._bt(bt_ctl.power, True)
                for d in st["devices"]:
                    if d["connected"] and d["headset"] and self.use_pulse:
                        await asyncio.get_running_loop().run_in_executor(None, bt_headset_profile)
                    elif d["paired"] and d["headset"] and not d["connected"]:
                        last = self.bt_last_connect.get(d["mac"], 0)
                        if time.monotonic() - last > 20:            # автоматично свързване
                            self.bt_last_connect[d["mac"]] = time.monotonic()
                            log.info("Bluetooth: свързвам %s (%s)", d["name"], d["mac"])
                            await self._bt(bt_ctl.connect, d["mac"])
            except Exception as e:  # noqa: BLE001
                log.warning("Bluetooth: %s", e)
            await asyncio.sleep(8)

    async def bt_command(self, m):
        t, mac = m.get("type"), (m.get("mac") or "").upper()
        if not self.bt_enabled:
            await self.broadcast({"type": "bt_error", "message": "Bluetooth не е наличен (няма bluetoothctl)"})
            return
        labels = {"bt_scan": "търся…", "bt_pair": "сдвоявам…", "bt_connect": "свързвам…",
                  "bt_disconnect": "прекъсвам…", "bt_remove": "премахвам…", "bt_power": "…"}
        self.bt["busy"] = labels.get(t, "")
        await self.broadcast(self.status())
        try:
            if t == "bt_scan":
                found = await self._bt(bt_ctl.scan, int(m.get("seconds") or 12))
                await self.broadcast({"type": "bt_scan", "devices": found})
            elif t == "bt_pair" and mac:
                d = await self._bt(bt_ctl.pair, mac)
                if not d["paired"]:
                    await self.broadcast({"type": "bt_error", "message": "Сдвояването не успя – слушалките в режим на сдвояване ли са?"})
            elif t == "bt_connect" and mac:
                await self._bt(bt_ctl.connect, mac)
            elif t == "bt_disconnect" and mac:
                await self._bt(bt_ctl.disconnect, mac)
            elif t == "bt_remove" and mac:
                await self._bt(bt_ctl.remove, mac)
            elif t == "bt_power":
                await self._bt(bt_ctl.power, bool(m.get("on", True)))
        except Exception as e:  # noqa: BLE001
            await self.broadcast({"type": "bt_error", "message": str(e)})
        finally:
            self.bt["busy"] = ""
            await self.bt_refresh()
            await self.broadcast(self.status())

    # -------------------------------------------------------------- сървър
    async def server_loop(self):
        q = {"station": STATION_ID}
        if STT_TOKEN:
            q["token"] = STT_TOKEN
        url = SERVER_URL + ("&" if "?" in SERVER_URL else "?") + urlencode(q)
        backoff = 1
        while True:
            ws = None
            try:
                ws = await ws_connect(url)
                log.info("Свързан със сървъра %s като '%s'", SERVER_URL, STATION_ID)
                self.server, backoff = ws, 1
                await self.broadcast(self.status())
                while not self.audio_q.empty():
                    self.audio_q.get_nowait()
                sender = asyncio.ensure_future(self._send_audio(ws))
                # библиотеката websockets праща ping сама; собствената реализация – тук
                pinger = asyncio.ensure_future(self._ping(ws)) if isinstance(ws, WS) else None
                try:
                    while True:
                        msg = await ws.recv()
                        if isinstance(msg, str):
                            await self.broadcast(msg)
                            try:
                                self.fb.on_message(json.loads(msg))
                            except ValueError:
                                pass
                finally:
                    sender.cancel()
                    if pinger:
                        pinger.cancel()
            except (WSClosed, ConnectionError, OSError, asyncio.TimeoutError) as e:
                log.warning("Сървърът не е достъпен (%s), нов опит след %ss", e or "затворена връзка", backoff)
            if ws:
                await ws.close()
            self.server = None
            await self.broadcast(self.status())
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10)

    async def _send_audio(self, ws):
        while True:
            await ws.send(await self.audio_q.get())

    async def _ping(self, ws):
        while True:
            await asyncio.sleep(10)
            await ws._send_frame(0x9, b"")

    async def to_server(self, obj):
        if self.server is not None:
            try:
                await self.server.send(json.dumps(obj))
            except WSClosed:
                pass

    # ------------------------------------------------------- локален WebSocket
    async def local_handler(self, reader, writer):          # собствената реализация
        try:
            ws = await ws_accept(reader, writer)
        except Exception:  # noqa: BLE001
            writer.close()
            return
        if ws is not None:
            await self.local_ws(ws)

    async def local_lib_handler(self, ws, path=None):       # библиотеката websockets
        await self.local_ws(LibWS(ws))

    async def local_ws(self, ws):
        self.clients.add(ws)
        try:
            await ws.send(json.dumps(self.status(), ensure_ascii=False))
            await self.to_server({"type": "state"})      # страницата веднага получава текущото изделие
            while True:
                raw = await ws.recv()
                try:
                    m = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                t = m.get("type")
                if t == "ptt":
                    pressed = bool(m.get("pressed"))
                    if self.ptt and not pressed:
                        await asyncio.sleep(0.25)
                        self.ptt = False
                        await self.to_server({"type": "flush"})
                    else:
                        self.ptt = pressed
                elif t == "mute":
                    self.muted = True
                    await self.to_server({"type": "flush"})
                elif t == "unmute":
                    self.muted = False
                elif t in ("flush", "state", "next", "delete", "move", "select", "pause", "resume"):
                    await self.to_server({"type": t})
                elif t and t.startswith("bt_"):
                    asyncio.ensure_future(self.bt_command(m))       # не блокира страницата
                    continue
                await self.broadcast(self.status())
        except WSClosed:
            pass
        finally:
            self.clients.discard(ws)
            await ws.close()

    async def run(self):
        if websockets is not None:
            srv = await websockets.serve(self.local_lib_handler, LOCAL_HOST, LOCAL_PORT)
            ws_impl = "websockets " + websockets.__version__
        else:
            srv = await asyncio.start_server(self.local_handler, LOCAL_HOST, LOCAL_PORT)
            ws_impl = "вградена реализация"
        log.info("Лек агент (Python %s, %s) – локален WebSocket ws://%s:%s, режим %s, звук: %s",
                 sys.version.split()[0], ws_impl, LOCAL_HOST, LOCAL_PORT, MODE,
                 "PulseAudio" if self.use_pulse else ("arecord" if shutil.which("arecord") else "ALSA (libasound)"))
        self.bt_lock = asyncio.Lock()
        try:
            await asyncio.gather(self.mic_loop(), self.server_loop(), self.bt_loop())
        finally:
            srv.close()


async def main():
    # Agent() се създава ВЪТРЕ в цикъла: на Python 3.7–3.9 asyncio.Queue/Lock се обвързват
    # с цикъла при създаване – извън него изпращането към сървъра виси завинаги.
    await Agent().run()


if __name__ == "__main__":
    random.seed()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
