"""
Намира датата в архива на Arch Linux ARM, на която версиите съвпадат с инсталираните на
устройството. На Pi-то: `pacman -Q > installed.txt` → копира се тук.

    python3 find_snapshot.py installed.txt                     # armv7h, 2018-01 … 2020-12
    python3 find_snapshot.py installed.txt --from 2019-01 --to 2019-06 --arch armv7h

Печата най-добрата дата (ГГГГ/ММ/ДД) на последния ред.
"""
import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fetch_arch import fetch, open_db, parse_db  # noqa: E402

ARCHIVE = "http://tardis.tiny-vps.com/aarm/repos"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("installed")
    ap.add_argument("--arch", default="armv7h")
    ap.add_argument("--from", dest="start", default="2018-01")
    ap.add_argument("--to", dest="end", default="2020-12")
    ap.add_argument("--archive", default=ARCHIVE)
    ap.add_argument("--step-days", type=int, default=7)
    a = ap.parse_args()

    have = {}
    for line in Path(a.installed).read_text().splitlines():
        parts = line.split()
        if len(parts) == 2:
            have[parts[0]] = parts[1]
    cache = {}
    errors = []

    def score(day):
        date = day.strftime("%Y/%m/%d")
        if date not in cache:
            try:
                pkgs = parse_db(open_db(fetch(f"{a.archive}/{date}/{a.arch}/core/core.db")), "core")
            except Exception as e:  # noqa: BLE001 – липсваща дата в архива
                cache[date] = None
                errors.append(f"{date}: {e}")
                if len(errors) <= 3:
                    print(f"  {date}: {e}", flush=True)
                return None
            common = [p for p in pkgs if p["name"] in have]
            cache[date] = (sum(1 for p in common if have[p["name"]] == p["version"]), len(common))
            print(f"  {date}: {cache[date][0]}/{cache[date][1]} съвпадат", flush=True)
        return cache[date]

    def search(days):
        found = None
        for day in days:
            r = score(day)
            if r and (found is None or r[0] >= found[1]):
                found = (day, r[0], r[1])
        return found

    start = dt.date.fromisoformat(a.start + "-01")
    end = dt.date.fromisoformat(a.end + "-28")
    print(f"Сравнявам {len(have)} пакета с core на {a.arch} (през {a.step_days} дни, после ден по ден) …")
    days = {start + dt.timedelta(days=i) for i in range(0, (end - start).days + 1, a.step_days)}
    y, m = start.year, start.month                 # + 1-во и 15-о число на всеки месец
    while dt.date(y, m, 1) <= end:
        days |= {dt.date(y, m, 1), dt.date(y, m, 15)}
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    coarse = search(sorted(d for d in days if d <= end))
    best = coarse
    if coarse and a.step_days > 1:
        fine = search(coarse[0] + dt.timedelta(days=i) for i in range(-a.step_days, a.step_days + 1))
        if fine and fine[1] >= coarse[1]:
            best = fine
    if best:
        best = (best[0].strftime("%Y/%m/%d"), best[1], best[2])
    if not best:
        raise SystemExit("Архивът не отговаря. Първа грешка: " + (errors[0] if errors else "?") +
                         "\nПровери: curl -I " + a.archive + "/2019/03/01/" + a.arch + "/core/core.db")
    print(f"\nНай-добра дата: {best[0]} ({best[1]}/{best[2]} пакета от core съвпадат)")
    print(best[0])


if __name__ == "__main__":
    main()
