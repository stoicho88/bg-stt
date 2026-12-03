"""
Сваля BlueZ + PulseAudio (+ Bluetooth модула) от Debian 10 buster (armhf) с всички зависимости
и ги разархивира в отделна папка (по подразбиране /opt/bg-bt). Debian buster има същите
glibc 2.28, BlueZ 5.50 и PulseAudio 12.2 като старата Arch ARM система – двоичните файлове пасват.
Системата и pacman не се пипат. Само стандартна библиотека – Python 3.7+.

    python3 deb_bundle.py                         # → /opt/bg-bt
    python3 deb_bundle.py --out /tmp/bg-bt        # друго място (напр. на компютър, после копиране)
"""
import argparse
import hashlib
import io
import lzma
import re
import tarfile
import urllib.request
from pathlib import Path

ARCHIVE = "http://archive.debian.org/debian"
SECURITY = "http://archive.debian.org/debian-security"
TARGETS = ["bluez", "pulseaudio", "pulseaudio-module-bluetooth", "pulseaudio-utils"]
# Не се вземат: glibc (системният 2.28 е същият), системни услуги и инструменти
SKIP = {"libc6", "libc-bin", "dpkg", "debconf", "debconf-2.0", "cdebconf", "adduser", "lsb-base",
        "init-system-helpers", "perl-base", "perl", "passwd", "login", "coreutils", "bash", "dash",
        "sed", "grep", "util-linux", "mount", "systemd", "systemd-sysv", "udev", "kmod", "dbus",
        "dbus-user-session", "default-dbus-session-bus", "dbus-session-bus", "sysvinit-utils",
        "procps", "x11-common", "tzdata", "mime-support", "ucf", "python3", "libpam-systemd",
        "libpam-runtime", "libpam-modules", "libpam-modules-bin", "libpam0g", "rtkit",
        "libasound2", "libasound2-data",
        # ALSA plugin за PulseAudio – не трябва на сървъра на PulseAudio, а влачи ffmpeg/cairo (~25 MB)
        "libasound2-plugins"}


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "bg-stt/1.0"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


def parse_packages(text, base):
    pkgs = {}
    for blk in text.split("\n\n"):
        d = {}
        for line in blk.splitlines():
            if line and not line[0].isspace() and ":" in line:
                k, v = line.split(":", 1)
                d[k] = v.strip()
        if "Package" in d:
            d["_base"] = base
            pkgs[d["Package"]] = d
    return pkgs


def load_index(arch, archive=ARCHIVE, security=SECURITY):
    idx, provides = {}, {}
    for base, dist in ((archive, "buster"), (security, "buster/updates")):
        url = "{}/dists/{}/main/binary-{}/Packages.xz".format(base, dist, arch)
        print("Индекс:", url)
        try:
            pk = parse_packages(lzma.decompress(fetch(url)).decode("utf-8", "replace"), base)
        except Exception as e:  # noqa: BLE001
            print("  (пропускам: {})".format(e))
            continue
        idx.update(pk)            # security е след основния → по-новите версии печелят
    for name, d in idx.items():
        for p in d.get("Provides", "").split(","):
            p = re.split(r"[\s(]", p.strip(), 1)[0]
            if p:
                provides.setdefault(p, name)
    return idx, provides


def deps(d):
    out = []
    for field in ("Pre-Depends", "Depends"):
        for group in d.get(field, "").split(","):
            alts = [re.split(r"[\s(:]", a.strip(), 1)[0] for a in group.split("|") if a.strip()]
            if alts:
                out.append(alts)
    return out


def resolve(idx, provides, targets):
    want, seen, todo = [], set(), [[t] for t in targets]
    while todo:
        alts = todo.pop(0)
        if any(a in SKIP for a in alts):
            continue
        name = next((a for a in alts if a in idx), None) or next((provides[a] for a in alts if a in provides), None)
        if name is None:
            print("  !! няма:", " | ".join(alts))
            continue
        if name in seen or name in SKIP:
            continue
        seen.add(name)
        want.append(idx[name])
        todo += deps(idx[name])
    return want


def extract_deb(raw, out):
    """.deb = ar архив: debian-binary, control.tar.*, data.tar.* → разархивира data.tar.*"""
    if raw[:8] != b"!<arch>\n":
        raise ValueError("не е .deb")
    pos = 8
    while pos < len(raw):
        hdr = raw[pos:pos + 60]
        name = hdr[:16].decode().strip().rstrip("/")
        size = int(hdr[48:58].decode().strip())
        body = raw[pos + 60:pos + 60 + size]
        pos += 60 + size + (size & 1)
        if name.startswith("data.tar"):
            with tarfile.open(fileobj=io.BytesIO(body), mode="r:*") as tf:
                for m in tf.getmembers():
                    if m.name.startswith("/") or ".." in Path(m.name).parts:
                        continue
                    tf.extract(m, out)
            return
    raise ValueError("няма data.tar в .deb")


def main():
    import os
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/opt/bg-bt")
    ap.add_argument("--arch", default="armhf")
    ap.add_argument("--archive", default=os.environ.get("DEB_ARCHIVE", ARCHIVE))
    ap.add_argument("--security", default=os.environ.get("DEB_SECURITY", SECURITY))
    ap.add_argument("pkgs", nargs="*", default=TARGETS)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    idx, provides = load_index(a.arch, a.archive, a.security)
    want = resolve(idx, provides, a.pkgs)
    print("{} пакета от Debian buster ({})".format(len(want), a.arch))
    for d in want:
        raw = fetch("{}/{}".format(d["_base"], d["Filename"]))
        if d.get("SHA256") and hashlib.sha256(raw).hexdigest() != d["SHA256"]:
            raise SystemExit("Грешна контролна сума: " + d["Filename"])
        extract_deb(raw, out)
        print("  ✓ {} {} ({} KB)".format(d["Package"], d["Version"], len(raw) // 1024))
    (out / "PACKAGES").write_text("\n".join("{} {}".format(d["Package"], d["Version"]) for d in want) + "\n")
    print("Готово:", out)


if __name__ == "__main__":
    main()
