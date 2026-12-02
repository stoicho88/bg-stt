"""
ASR_BACKEND=chrome – разпознаване с вграденото Web Speech API на Google Chrome.

Сървърът пуска Google Chrome (Playwright, без прозорец) с постоянен профил, за да
се пази изтегленият български езиков пакет. За всяка връзка от агент се отваря
скрит таб (static/chrome-worker.html), който получава PCM по WebSocket и връща
partial/final резултати. Командите, числата, базата и звукът работят както с Parakeet.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import uuid
from urllib.parse import urlencode

from config import settings

log = logging.getLogger("chrome")


# Без прозорец: без връзка към екрана (root няма достъп до X → графичният процес пада и Chrome виси)
HEADLESS_ARGS = ["--disable-gpu", "--ozone-platform=headless", "--use-angle=swiftshader"]


def chrome_env(headless: bool) -> dict:
    env = dict(os.environ)
    if headless:
        for k in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS"):
            env.pop(k, None)
    return env


class ChromeBridge:
    def __init__(self) -> None:
        self.pw = None
        self.context = None
        self.workers: dict[str, object] = {}        # sid -> WebSocket към таба
        self.sessions: dict[str, object] = {}       # sid -> Session
        self.pages: dict[str, object] = {}
        self.ready: dict[str, asyncio.Event] = {}
        self.phrases: list[str] = []

    async def start(self, phrases: list[str]) -> None:
        from playwright.async_api import async_playwright

        self.phrases = phrases if settings.chrome_phrases else []
        exe = settings.chrome_path or shutil.which("google-chrome") or shutil.which("google-chrome-stable")
        if not exe:
            raise RuntimeError("Няма Google Chrome (google-chrome). Инсталирай го или задай CHROME_PATH.")
        args = ["--autoplay-policy=no-user-gesture-required", "--use-fake-ui-for-media-stream",
                "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            args.append("--no-sandbox")              # Chrome отказва да тръгне като root без това
        env = chrome_env(settings.chrome_headless)
        if settings.chrome_headless:
            args += HEADLESS_ARGS
        os.makedirs(settings.chrome_profile, exist_ok=True)
        log.info("Пускам Playwright…")
        self.pw = await asyncio.wait_for(async_playwright().start(), 30)
        log.info("Пускам Chrome: %s (headless=%s, профил %s)…", exe, settings.chrome_headless, settings.chrome_profile)
        self.context = await self.pw.chromium.launch_persistent_context(
            settings.chrome_profile, executable_path=exe, headless=settings.chrome_headless,
            args=args, ignore_default_args=["--mute-audio"], env=env, timeout=30000)
        base = f"http://127.0.0.1:{settings.port}"
        try:
            await self.context.grant_permissions(["microphone"], origin=base)
        except Exception as e:  # noqa: BLE001
            log.debug("grant_permissions: %s", e)
        log.info("Chrome пуснат: %s (headless=%s, локално=%s, профил %s, %d фрази)",
                 exe, settings.chrome_headless, settings.chrome_local, settings.chrome_profile, len(self.phrases))

    async def stop(self) -> None:
        try:
            if self.context:
                await self.context.close()
            if self.pw:
                await self.pw.stop()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ сесии
    async def attach(self, session) -> None:
        sid = uuid.uuid4().hex[:12]
        session.sid = sid
        self.sessions[sid] = session
        self.ready[sid] = asyncio.Event()
        q = urlencode({"sid": sid, "lang": settings.chrome_lang, "local": "1" if settings.chrome_local else "0",
                       "phrases": json.dumps(self.phrases, ensure_ascii=False), "boost": settings.chrome_boost})
        page = await self.context.new_page()
        page.on("console", lambda m: log.debug("[%s] console: %s", sid, m.text))
        self.pages[sid] = page
        await page.goto(f"http://127.0.0.1:{settings.port}/chrome-worker.html?{q}")
        try:
            await asyncio.wait_for(self.ready[sid].wait(), 15)
        except asyncio.TimeoutError:
            log.error("[%s] таб на Chrome не се свърза", session.station)

    async def detach(self, session) -> None:
        sid = getattr(session, "sid", None)
        if not sid:
            return
        ws = self.workers.pop(sid, None)
        if ws is not None:
            try:
                await ws.send_text(json.dumps({"cmd": "close"}))
            except Exception:  # noqa: BLE001
                pass
        page = self.pages.pop(sid, None)
        if page is not None:
            try:
                await page.close()
            except Exception:  # noqa: BLE001
                pass
        self.sessions.pop(sid, None)
        self.ready.pop(sid, None)

    def register(self, sid: str, ws) -> object | None:
        if sid not in self.sessions:
            return None
        self.workers[sid] = ws
        self.ready[sid].set()
        return self.sessions[sid]

    async def send_audio(self, session, data: bytes) -> None:
        ws = self.workers.get(getattr(session, "sid", ""))
        if ws is not None:
            try:
                await ws.send_bytes(data)
            except Exception:  # noqa: BLE001
                pass

    async def flush(self, session) -> None:
        ws = self.workers.get(getattr(session, "sid", ""))
        if ws is not None:
            await ws.send_text(json.dumps({"cmd": "flush"}))
