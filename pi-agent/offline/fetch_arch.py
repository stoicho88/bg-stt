"""
Сваля системните пакети на Arch Linux ARM (с всички зависимости) в offline/pkgs/
БЕЗ pacman – работи от всяка машина с интернет (напр. Ubuntu).

    python3 fetch_arch.py                          # python portaudio libpulse espeak-ng alsa-utils
    python3 fetch_arch.py --arch armv7h            # за 32-битово Pi
    python3 fetch_arch.py --full                   # и базовите библиотеки (glibc…) – по-голям архив
    python3 fetch_arch.py python portaudio         # само изброените

Чете базите на хранилищата (core, extra, alarm), намира зависимостите рекурсивно
и сваля .pkg.tar.* файловете. Записва версията на Python в pkgs/PYVER – по нея
download.sh сваля съвместимите Python пакети.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

DEFAULT_PKGS = ["python", "python-numpy", "python-cffi", "python-websockets",
                "portaudio", "libpulse", "espeak-ng", "alsa-utils"]
REPOS = ["core", "extra", "community", "alarm"]   # community – до 2023 г.
# Има ги във всяка инсталация на Arch – пропускат се по подразбиране (--full ги включва)
BASE = {"filesystem", "glibc", "gcc-libs", "bash", "sh", "coreutils", "systemd", "systemd-libs",
        "util-linux", "util-linux-libs", "linux-api-headers", "tzdata", "iana-etc", "pacman",
        "shadow", "pam", "dbus", "dbus-broker", "kmod", "libcap", "audit", "libseccomp",
        "openssl", "zlib", "xz", "bzip2", "zstd", "lz4", "ncurses", "readline", "libxcrypt",
        "acl", "attr", "gmp", "libgcrypt", "libgpg-error", "expat", "krb5", "e2fsprogs",
        "keyutils", "libtirpc", "libelf", "pcre2", "icu", "libidn2",
        "libunistring", "libnghttp2", "libnghttp3", "libpsl", "libssh2", "curl", "gnutls", "nettle",
        "p11-kit", "libtasn1", "ca-certificates", "ca-certificates-mozilla", "ca-certificates-utils",
        "brotli", "libedit"} - set(DEFAULT_PKGS)
# Когато зависимост се предоставя от няколко пакета – кой да се вземе
PREFER = {"jack": "pipewire-jack", "libjack.so": "pipewire-jack", "sh": "bash",
          "libpulse.so": "libpulse", "pulse-native-provider": "pipewire-pulse",
          "cblas": "cblas", "lapack": "lapack", "blas": "blas"}


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as r:
        return r.read()


def open_db(raw: bytes) -> tarfile.TarFile:
    head = raw[:200].lstrip().lower()
    if head.startswith((b"<!doctype", b"<html", b"<?xml")) or b"<title" in head:
        title = re.search(rb"<title>(.*?)</title>", raw[:4000], re.I | re.S)
        raise ValueError("сървърът върна HTML страница вместо база"
                         + (f" („{title.group(1).decode(errors='replace').strip()[:80]}“)" if title else "")
                         + f", {len(raw)} байта")
    if raw[:4] == b"\x28\xb5\x2f\xfd":                     # zstd
        try:
            import zstandard
            raw = zstandard.ZstdDecompressor().decompress(raw, max_output_size=512 << 20)
        except ImportError:
            if not shutil.which("zstd"):
                raise SystemExit("Базата е zstd – инсталирай: pip install zstandard (или apt install zstd)")
            raw = subprocess.run(["zstd", "-dc"], input=raw, capture_output=True, check=True).stdout
    return tarfile.open(fileobj=io.BytesIO(raw), mode="r:*")


def parse_db(tf: tarfile.TarFile, repo: str) -> list[dict]:
    pkgs = []
    for m in tf.getmembers():
        if not m.name.endswith("/desc"):
            continue
        text = tf.extractfile(m).read().decode("utf-8", "replace")
        d, key = {}, None
        for line in text.splitlines():
            if line.startswith("%") and line.endswith("%"):
                key = line.strip("%")
                d[key] = []
            elif line and key:
                d[key].append(line)
        pkgs.append({"name": d["NAME"][0], "version": d["VERSION"][0], "filename": d["FILENAME"][0],
                     "depends": d.get("DEPENDS", []), "provides": d.get("PROVIDES", []),
                     "sha256": (d.get("SHA256SUM") or [""])[0], "size": int((d.get("CSIZE") or ["0"])[0]),
                     "repo": repo})
    return pkgs


def bare(dep: str) -> str:
    return re.split(r"[<>=:]", dep, maxsplit=1)[0].strip()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pkgs", nargs="*", default=DEFAULT_PKGS)
    ap.add_argument("--arch", default="aarch64")
    ap.add_argument("--mirror", default="http://mirror.archlinuxarm.org")
    ap.add_argument("--full", action="store_true", help="включи и базовите библиотеки")
    ap.add_argument("--out", default=str(Path(__file__).with_name("pkgs")))
    ap.add_argument("--db-dir", default="", help="(за тестове) локални .db файлове вместо сваляне")
    ap.add_argument("--installed", default="", help="изход от `pacman -Q` на устройството – тези пакети не се свалят")
    ap.add_argument("--repos", default=",".join(REPOS))
    a = ap.parse_args()

    by_name: dict[str, dict] = {}
    providers: dict[str, list[str]] = {}
    installed = set()
    if a.installed:
        installed = {l.split()[0] for l in Path(a.installed).read_text().splitlines() if l.strip()}
        print(f"Инсталирани на устройството: {len(installed)} пакета – тях не ги свалям")
    for repo in a.repos.split(","):
        try:
            raw = (Path(a.db_dir) / f"{repo}.db").read_bytes() if a.db_dir else \
                fetch(f"{a.mirror}/{a.arch}/{repo}/{repo}.db")
        except Exception as e:  # noqa: BLE001
            print(f"  ({repo}: {e})")
            continue
        for p in parse_db(open_db(raw), repo):
            by_name.setdefault(p["name"], p)
            for pr in p["provides"]:
                providers.setdefault(bare(pr), []).append(p["name"])
        print(f"База {repo}: OK")
    if not by_name:
        raise SystemExit("Не успях да прочета нито една база – провери интернет/огледалото (--mirror)")

    def resolve(dep: str) -> str | None:
        n = bare(dep)
        if n in by_name:
            return n
        if n in PREFER and PREFER[n] in by_name:
            return PREFER[n]
        cands = providers.get(n, [])
        return cands[0] if cands else None

    want, todo, missing = [], list(a.pkgs), []
    seen: set[str] = set()
    while todo:
        dep = todo.pop(0)
        name = resolve(dep)
        if name is None:
            missing.append(dep)
            continue
        if name in seen:
            continue
        seen.add(name)
        if name not in a.pkgs and (name in installed or (not a.full and not installed and name in BASE)):
            continue
        want.append(by_name[name])
        todo += by_name[name]["depends"]
    if missing:
        print("!! Не намерих:", ", ".join(sorted(set(missing))))

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    total = sum(p["size"] for p in want)
    print(f"{len(want)} пакета, {total / 1e6:.1f} MB")
    for p in want:
        dest = out / p["filename"]
        if dest.exists() and (not p["sha256"] or hashlib.sha256(dest.read_bytes()).hexdigest() == p["sha256"]):
            print(f"  ✓ {p['filename']} (вече е тук)")
            continue
        data = fetch(f"{a.mirror}/{a.arch}/{p['repo']}/{p['filename']}")
        if p["sha256"] and hashlib.sha256(data).hexdigest() != p["sha256"]:
            raise SystemExit(f"Грешна контролна сума: {p['filename']}")
        dest.write_bytes(data)
        print(f"  ↓ {p['filename']} ({len(data) / 1e6:.1f} MB)")
    py = by_name.get("python")
    if py:
        m = re.match(r"(\d+\.\d+)", py["version"])
        (out / "PYVER").write_text(m.group(1) if m else "")
        print(f"Python в Arch: {py['version']} → Python пакетите ще се свалят за {m.group(1) if m else '?'}")


if __name__ == "__main__":
    main()
