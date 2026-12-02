"""
Сваля преносим „Chrome for Testing“ (последната стабилна версия) в server/vendor/,
без инсталация и без да пипа системния Chrome.

    python install_chrome.py            # последната стабилна
    python install_chrome.py 142        # последната от дадена основна версия

След това: CHROME_PATH=…/vendor/chrome-linux64/chrome в server/.env и python chrome_check.py
"""
import io
import json
import os
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

BASE = "https://googlechromelabs.github.io/chrome-for-testing"
DEST = Path(__file__).with_name("vendor")


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def pick() -> tuple[str, str]:
    if len(sys.argv) > 1:
        major = sys.argv[1]
        data = json.loads(get(f"{BASE}/latest-versions-per-milestone-with-downloads.json"))
        m = data["milestones"].get(major)
        if not m:
            raise SystemExit(f"Няма версия {major}")
        ver, downloads = m["version"], m["downloads"]["chrome"]
    else:
        data = json.loads(get(f"{BASE}/last-known-good-versions-with-downloads.json"))
        st = data["channels"]["Stable"]
        ver, downloads = st["version"], st["downloads"]["chrome"]
    url = next(d["url"] for d in downloads if d["platform"] == "linux64")
    return ver, url


def main() -> None:
    ver, url = pick()
    print(f"Chrome for Testing {ver}\n  {url}")
    DEST.mkdir(exist_ok=True)
    print("Свалям (~170 MB)…", flush=True)
    raw = get(url)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for info in z.infolist():
            path = z.extract(info, DEST)
            mode = info.external_attr >> 16
            if mode:
                os.chmod(path, mode)          # zipfile губи правата за изпълнение
    exe = DEST / "chrome-linux64" / "chrome"
    print(f"Разархивирано: {exe}")
    try:
        out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=20)
        print("Проверка:", (out.stdout or out.stderr).strip())
        if out.returncode != 0:
            print("\n⚠ Не тръгва. Липсващи библиотеки:")
            ldd = subprocess.run(["ldd", str(exe)], capture_output=True, text=True).stdout
            missing = [l.strip() for l in ldd.splitlines() if "not found" in l]
            print("\n".join(missing) or "(ldd не показва липсващи – виж грешката горе)")
            return
    except OSError as e:
        print("⚠ Не тръгва:", e)
        return
    print(f"\nГотово. В server/.env добави:\nCHROME_PATH={exe}\nи провери с:  CHROME_PATH={exe} python chrome_check.py")


if __name__ == "__main__":
    main()
