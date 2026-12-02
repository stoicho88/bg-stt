"""
Запис и възпроизвеждане директно през libasound.so.2 (ALSA) с ctypes –
без arecord/aplay и без PulseAudio. Само стандартната библиотека (Python 3.7+).

    pcm = AlsaPCM("plughw:1,0", capture=True)    # plughw – ALSA сама преобразува честота/формат
    data = pcm.read(1600)                         # 1600 кадъра = 100 ms при 16 kHz, int16 моно
    pcm.close()
"""
import ctypes
import ctypes.util
import os
import re

SND_PCM_STREAM_PLAYBACK = 0
SND_PCM_STREAM_CAPTURE = 1
SND_PCM_FORMAT_S16_LE = 2
SND_PCM_ACCESS_RW_INTERLEAVED = 3

_lib = None


def lib():
    global _lib
    if _lib is None:
        name = ctypes.util.find_library("asound") or "libasound.so.2"
        _lib = ctypes.CDLL(name)
        _lib.snd_strerror.restype = ctypes.c_char_p
        _lib.snd_pcm_readi.restype = ctypes.c_long
        _lib.snd_pcm_writei.restype = ctypes.c_long
        _lib.snd_pcm_readi.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
        _lib.snd_pcm_writei.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
    return _lib


def available():
    try:
        lib()
        return True
    except OSError:
        return False


class AlsaError(RuntimeError):
    pass


def _check(rc, what):
    if rc < 0:
        raise AlsaError("{}: {}".format(what, lib().snd_strerror(rc).decode(errors="replace")))
    return rc


class AlsaPCM:
    def __init__(self, device="default", capture=True, rate=16000, channels=1, latency_us=100000):
        self.h = ctypes.c_void_p()
        self.capture = capture
        self.channels = channels
        L = lib()
        _check(L.snd_pcm_open(ctypes.byref(self.h), device.encode(),
                              SND_PCM_STREAM_CAPTURE if capture else SND_PCM_STREAM_PLAYBACK, 0),
               "отваряне на " + device)
        try:
            _check(L.snd_pcm_set_params(self.h, SND_PCM_FORMAT_S16_LE, SND_PCM_ACCESS_RW_INTERLEAVED,
                                        channels, rate, 1, latency_us), "настройка на " + device)
        except AlsaError:
            L.snd_pcm_close(self.h)
            raise

    def read(self, frames):
        """Блокиращо четене на точно `frames` кадъра (int16)."""
        buf = ctypes.create_string_buffer(frames * 2 * self.channels)
        got = 0
        while got < frames:
            ptr = ctypes.byref(buf, got * 2 * self.channels)
            n = lib().snd_pcm_readi(self.h, ptr, frames - got)
            if n < 0:
                _check(lib().snd_pcm_recover(self.h, int(n), 1), "четене")   # overrun → възстановяване
                continue
            got += n
        return buf.raw

    def write(self, data):
        frames = len(data) // (2 * self.channels)
        buf = ctypes.create_string_buffer(data, len(data))
        done = 0
        while done < frames:
            n = lib().snd_pcm_writei(self.h, ctypes.byref(buf, done * 2 * self.channels), frames - done)
            if n < 0:
                _check(lib().snd_pcm_recover(self.h, int(n), 1), "писане")
                continue
            done += n
        lib().snd_pcm_drain(self.h)

    def close(self):
        if self.h:
            lib().snd_pcm_close(self.h)
            self.h = ctypes.c_void_p()


# ------------------------------------------------------------- избор на карта
def cards():
    """[{'index', 'id', 'name', 'usb', 'capture', 'playback'}] от /proc/asound."""
    out = []
    try:
        text = open("/proc/asound/cards").read()
    except OSError:
        return out
    for m in re.finditer(r"^\s*(\d+)\s+\[(\S+)\s*\]:\s*(.*)$", text, re.M):
        idx = int(m.group(1))
        d = "/proc/asound/card{}".format(idx)
        try:
            ents = os.listdir(d)
        except OSError:
            ents = []
        out.append({"index": idx, "id": m.group(2), "name": m.group(3).strip(),
                    "usb": os.path.exists(d + "/usbid") or "USB" in m.group(3),
                    "capture": any(re.fullmatch(r"pcm\d+c", e) for e in ents),
                    "playback": any(re.fullmatch(r"pcm\d+p", e) for e in ents)})
    return out


def snapshot():
    try:
        return open("/proc/asound/cards").read()
    except OSError:
        return ""


def choose(manual=""):
    """(устройство за запис, устройство за звук, етикет, вид) – USB с предимство."""
    if manual and manual.lower() != "auto":
        return manual, manual, manual, "other"
    cs = [c for c in cards() if c["capture"]]
    if not cs:
        return None
    pr = [p.strip() for p in os.getenv("MIC_PRIORITY", "usb,jack,internal,other").split(",")]
    cs.sort(key=lambda c: 0 if (c["usb"] and "usb" in pr) else 1)
    c = cs[0]
    kind = "usb" if c["usb"] else "jack"
    if kind not in pr:
        return None
    dev = "plughw:CARD={},DEV=0".format(c["id"])
    out = dev if c["playback"] else "default"
    return dev, out, "{} ({})".format(c["name"], c["id"]), kind
