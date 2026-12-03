"""
Сваля пакети по списък от `pacman -Sp --print-format '%l'`, като търси всеки файл в няколко
източника (оригиналният сървър често вече не съществува).

    python3 fetch_urls.py bt-urls.txt bt-pkgs/

Източници (по ред; MIRRORS=… в средата ги заменя, разделени с интервал):
  {orig}                                         – адресът от списъка
  https://alaa.ad24.cz/packages/{l}/{name}/{file} – архив на Arch Linux ARM (по име)
  http://mirror.archlinuxarm.org/{arch}/{repo}/{file}
"""
import os
import sys
import urllib.request
from pathlib import Path

DEFAULT = ["{orig}",
           "https://alaa.ad24.cz/packages/{l}/{name}/{file}",
           "http://alaa.ad24.cz/packages/{l}/{name}/{file}",
           "http://mirror.archlinuxarm.org/{arch}/{repo}/{file}"]


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "pacman/5.1.2"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    if data[:200].lstrip().lower().startswith((b"<!doctype", b"<html")):
        raise ValueError("HTML вместо пакет")
    return data


def main():
    urls = [l.strip() for l in Path(sys.argv[1]).read_text().splitlines() if l.strip().startswith("http")]
    out = Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    mirrors = os.environ.get("MIRRORS", "").split() or DEFAULT
    missing = []
    for orig in urls:
        parts = orig.rstrip("/").split("/")
        file, repo, arch = parts[-1], parts[-2], parts[-3]
        name = file.rsplit("-", 3)[0]
        done = False
        for tpl in mirrors:
            url = tpl.format(orig=orig, l=name[0], name=name, file=file, repo=repo, arch=arch)
            try:
                data = get(url)
            except Exception as e:  # noqa: BLE001
                print(f"    × {url.split('//')[1][:70]} – {str(e)[:60]}")
                continue
            (out / file).write_bytes(data)
            try:
                (out / (file + ".sig")).write_bytes(get(url + ".sig"))
            except Exception:  # noqa: BLE001
                pass
            print(f"  ↓ {file} ({len(data) // 1024} KB) от {url.split('/')[2]}")
            done = True
            break
        if not done:
            missing.append(file)
    if missing:
        print("\n!! Не намерих:", *missing, sep="\n   ")
        sys.exit(1)
    print(f"\nВсички {len(urls)} пакета са свалени.")


if __name__ == "__main__":
    main()
