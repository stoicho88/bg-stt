"""
Проверка на Chrome двигателя стъпка по стъпка:   python chrome_check.py [--window]
Казва къде спира и дали Chrome има български (локално / облак).
"""
import asyncio
import http.server
import os
import shutil
import sys
import threading

PAGE = b"""<!doctype html><meta charset=utf-8><script>
window.check = async () => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const out = {secure: isSecureContext, api: !!SR, ua: navigator.userAgent};
  if (SR && SR.available) {
    out.local = await SR.available({langs: ["bg-BG"], processLocally: true}).catch(e => "err " + e);
    out.any = await SR.available({langs: ["bg-BG"], processLocally: false}).catch(e => "err " + e);
  } else out.available_api = false;
  out.phrases = !!window.SpeechRecognitionPhrase;
  return out;
};
window.install = async () => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  try { return await SR.install({langs: ["bg-BG"], processLocally: true}); } catch (e) { return "err " + e; }
};
</script>"""


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *a):
        pass


async def main():
    headless = "--window" not in sys.argv
    exe = os.getenv("CHROME_PATH") or shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    print("1. Google Chrome:", exe or "НЯМА – инсталирай google-chrome-stable")
    if not exe:
        return
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"

    print("2. Playwright…", end=" ", flush=True)
    from playwright.async_api import async_playwright
    pw = await asyncio.wait_for(async_playwright().start(), 30)
    print("OK")

    args = ["--autoplay-policy=no-user-gesture-required", "--use-fake-ui-for-media-stream"]
    if os.geteuid() == 0:
        args.append("--no-sandbox")
    env = dict(os.environ)
    if headless:   # без връзка към екрана – иначе root получава „No protocol specified“ и Chrome виси
        args += ["--disable-gpu", "--ozone-platform=headless", "--use-angle=swiftshader"]
        for k in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS"):
            env.pop(k, None)
    elif os.geteuid() == 0:
        print("   (с прозорец като root: ако не тръгне, изпълни първо като обикновения потребител: xhost +si:localuser:root)")
    profile = os.getenv("CHROME_PROFILE", "/var/lib/bg-stt/chrome-profile")
    os.makedirs(profile, exist_ok=True)
    print(f"3. Chrome (headless={headless}, профил {profile})…", end=" ", flush=True)
    ctx = await pw.chromium.launch_persistent_context(profile, executable_path=exe, headless=headless,
                                                      args=args, env=env, timeout=30000)
    print("OK")
    page = await ctx.new_page()
    await page.goto(url)
    r = await page.evaluate("check()")
    ver = r["ua"].split("Chrome/")[-1].split(" ")[0]
    if int(ver.split(".")[0]) < 139:
        print(f"   ⚠ Chrome {ver} е стар: локално разпознаване има от 139, звук от поток – от ~135. "
              "Обнови го или пусни: python install_chrome.py")
    print("4. Версия:", ver, "| сигурна страница:", r["secure"],
          "| SpeechRecognition:", r["api"], "| phrases:", r["phrases"])
    print("5. Български локално:", r.get("local"), "| локално или облак:", r.get("any"))
    if r.get("local") in ("downloadable", "downloading"):
        print("6. Свалям българския пакет…", end=" ", flush=True)
        print(await page.evaluate("install()"))
        r = await page.evaluate("check()")
        print("   Български локално сега:", r.get("local"))
    await ctx.close()
    await pw.stop()
    print("\nРезултат:", "локално разпознаване на български е налично → CHROME_LOCAL=1"
          if r.get("local") == "available" else
          "локално НЕ е налично → опитай с --window, или CHROME_LOCAL=0 (облак)")


asyncio.run(main())
