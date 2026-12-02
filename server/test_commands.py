"""Тестове за разпознаване на команди и числа:  python test_commands.py
Добавяй тук реални редове от лога, които не са разпознати правилно."""
from pathlib import Path

from commands import CommandMatcher

CASES = [
    # (разпознат текст, очаквана команда, очаквана стойност)
    ("Подплата горе, четвернайст, цяло и три.", "podplata_gore", 14.3),   # от реалния лог
    ("Подплата гора, четирнадца, цялои три.", "podplata_gore", 14.3),
    ("Подплата гора, четвернайст, цяло и три.", "podplata_gore", 14.3),
    ("Сако горе 12,5 см", "sako_gore", 12.5),
    ("сако горе 12.5", "sako_gore", 12.5),
    ("подплата горе 12 5", "podplata_gore", 12.5),
    ("подплата долу дванайсет и половина", "podplata_dolu", 12.5),
    ("Подплатата отгоре дванайсет цяло пет", "podplata_gore", 12.5),
    ("сако долу дванайсет и пет", "sako_dolu", 12.5),
    ("сако доло двайсет и пет", "sako_dolu", 25),
    ("сако долу двайсе и три", "sako_dolu", 23),
    ("подплата горе 12 сантиметра и 5 милиметра", "podplata_gore", 12.5),
    ("сако горе дванайсет, не, тринайсет", "sako_gore", 13),
    ("подплата горе седемдесет и пет и половина", "podplata_gore", 75.5),
    ("сако горе нула цяло пет", "sako_gore", 0.5),
    ("Подплата долу четиринайсе", "podplata_dolu", 14),
    ("Сако горе, петнайст цяло и пет.", "sako_gore", 15.5),
    ("Сако долу, деветнайс цяло и седем.", "sako_dolu", 19.7),
    ("Сако горе тринайс и пет.", "sako_gore", 13.5),
    ("сако горе шеснайс и половина", "sako_gore", 16.5),
    ("сако горе пед", "sako_gore", 5),
    ("sako gore dvanaiset i polovina", "sako_gore", 12.5),
    ("Горе сакото, осем сантиметра", "sako_gore", 8),
    ("Изтрий.", "delete", None),
    ("Из три.", "delete", None),
    ("Грешка!", "delete", None),
    ("Отказ.", "delete", None),
    ("Следващо.", "next", None),
    ("сако горе", None, None),             # липсва число
    ("подплата долу 150", None, 150),      # извън диапазона
    ("добро утро", None, None),
]

if __name__ == "__main__":
    m = CommandMatcher(str(Path(__file__).with_name("commands.json")))
    bad = 0
    for text, cid, val in CASES:
        r = m.match(text)
        ok = r.id == cid and (val is None or (r.value is not None and abs(r.value - val) < 1e-6))
        bad += not ok
        print(("✓" if ok else "✗"), f"{text:45} → {r.id} {r.value} {r.reason}")
    print(f"\n{len(CASES) - bad}/{len(CASES)} минават")
    raise SystemExit(1 if bad else 0)
