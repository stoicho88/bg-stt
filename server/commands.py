"""
Свеждане на разпознатия текст до команда + стойност.

Пример: „сакото горе дванайсет и половина“ → sako_gore, 12.5 см

Команда = комбинация от „слотове“ (изделие + позиция). За всеки слот се търси
най-близката дума в текста по Levenshtein, затова:
  - редът на думите няма значение,
  - формите се покриват от вариантите („горния“, „отгоре“…),
  - грешките в разпознаването се прощават („подплтата“).
Числото се разчита от цифри („12,5“) или думи („дванайсет и половина“,
„дванайсет цяло пет“, „дванайсет и пет“, „двайсет и пет“, „12 сантиметра и 5 милиметра“).
Латиница (напр. „sako gore dvanaiset“) се транслитерира преди сравнението.
"""
from __future__ import annotations

import json
import os
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("commands")

# ------------------------------------------------------------------ текст
_LAT = [("sht", "щ"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("ts", "ц"), ("yu", "ю"), ("ya", "я"),
        ("a", "а"), ("b", "б"), ("v", "в"), ("w", "в"), ("g", "г"), ("d", "д"), ("e", "е"), ("z", "з"),
        ("i", "и"), ("y", "й"), ("j", "й"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"),
        ("p", "п"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"), ("f", "ф"), ("h", "х"), ("c", "ц"),
        ("q", "я"), ("x", "кс")]


def translit(text: str) -> str:
    out, i, low = [], 0, text.lower()
    while i < len(low):
        for lat, cyr in _LAT:
            if low.startswith(lat, i):
                out.append(cyr)
                i += len(lat)
                break
        else:
            out.append(low[i])
            i += 1
    return "".join(out)


def tokenize(text: str) -> list[str]:
    t = translit(text).replace("ё", "е").replace("ѝ", "и")
    return re.findall(r"\d+(?:[.,]\d+)?|[а-я]+", t)


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return 1.0 - levenshtein(a, b) / max(len(a), len(b))


# ------------------------------------------------------------------ числа
def _forms(*pairs) -> dict[str, tuple[str, float]]:
    d = {}
    for kind, value, words in pairs:
        for w in words.split():
            d[w] = (kind, value)
    return d


_NUM = _forms(
    ("unit", 0, "нула"), ("unit", 1, "един една едно"), ("unit", 2, "два две"), ("unit", 3, "три"),
    ("unit", 4, "четири"), ("unit", 5, "пет"), ("unit", 6, "шест"), ("unit", 7, "седем"),
    ("unit", 8, "осем"), ("unit", 9, "девет"),
    ("teen", 10, "десет"), ("teen", 11, "единайсет единадесет единайсе"),
    ("teen", 12, "дванайсет дванадесет дванайсе"), ("teen", 13, "тринайсет тринадесет тринайсе"),
    ("teen", 14, "четиринайсет четиринадесет четиринайсе"), ("teen", 15, "петнайсет петнадесет петнайсе"),
    ("teen", 16, "шестнайсет шестнадесет шестнайсе"), ("teen", 17, "седемнайсет седемнадесет седемнайсе"),
    ("teen", 18, "осемнайсет осемнадесет осемнайсе"), ("teen", 19, "деветнайсет деветнадесет деветнайсе"),
    ("tens", 20, "двайсет двадесет двайсе"), ("tens", 30, "трийсет тридесет трийсе"),
    ("tens", 40, "четирийсет четиридесет четирийсе"), ("tens", 50, "петдесет педесет"),
    ("tens", 60, "шейсет шестдесет"), ("tens", 70, "седемдесет"), ("tens", 80, "осемдесет"),
    ("tens", 90, "деветдесет"), ("hund", 100, "сто"),
    ("half", 0.5, "половина половинка"), ("dec", 0, "цяло цяла цели запетая точка"),
    ("cm", 0, "сантиметра сантиметър сантиметри сантима сантим см"),
    ("mm", 0, "милиметра милиметър милиметри мм"),
)
_NUM_LONG = [w for w in _NUM if len(w) >= 5]
_NUM_SHORT = [w for w in _NUM if 3 <= len(w) < 5 and _NUM[w][0] in ("unit", "hund")]


# Корени на единиците – за разглобяване на „-надесет“ (11–19) и „-десет“ (20–90)
_STEMS = {1: ["един", "еди", "еде", "едн"], 2: ["два", "две", "дв"], 3: ["три", "тре", "тр"],
          4: ["четири", "четир", "четвер", "четер", "чети", "четр"], 5: ["пет", "пе"], 6: ["шест", "шес", "ше"],
          7: ["седем", "седе", "сед"], 8: ["осем", "осе"], 9: ["девет", "деве", "дев"]}
_TEEN_SUF = ["найсет", "надесет", "найсе", "найс", "найст", "надца", "надцат", "надесе", "найсит", "нейсет"]
_TENS_SUF = ["десет", "йсет", "йсе", "десе", "дисет", "йсит", "дeсет", "сет"]


def _stem(prefix: str) -> tuple[int, float]:
    best = (0, 0.0)
    for n, stems in _STEMS.items():
        for st in stems:
            sc = similarity(prefix, st)
            if sc > best[1]:
                best = (n, sc)
    return best


def _compound(tok: str) -> tuple[str, float] | None:
    """„четвернайст“ → 14, „четирнадца“ → 14, „двайсе“ → 20, „педесет“ → 50."""
    if len(tok) < 5:
        return None
    best = None   # (score, kind, value)
    for i in range(2, len(tok) - 2):
        pre, suf = tok[:i], tok[i:]
        n, ps = _stem(pre)
        if ps < 0.6:
            continue
        if suf[0] == "н" and len(suf) >= 3:                          # 11–19 („-на-“, изкривено „-но-“, „-нъ-“)
            ss = max(similarity(suf, x) for x in _TEEN_SUF)
            if ss >= 0.55:
                cand = (ps + ss, "teen", 10 + n)
                best = cand if best is None or cand[0] > best[0] else best
        elif suf[0] in "дйс" and n >= 2:                            # 20–90
            ss = max(similarity(suf, x) for x in _TENS_SUF)
            if ss >= 0.6:
                cand = (ps + ss, "tens", 10 * n)
                best = cand if best is None or cand[0] > best[0] else best
    return (best[1], best[2]) if best and best[0] >= 1.3 else None


def _cls(tok: str) -> tuple[str, float] | None:
    if re.fullmatch(r"\d+(?:[.,]\d+)?", tok):
        return ("digit", float(tok.replace(",", ".")))
    if tok in _NUM:
        return _NUM[tok]
    if len(tok) >= 4 and max(similarity(tok, w) for w in ("цяло", "цяла", "цели", "цялои")) >= 0.75:
        return ("dec", 0)                                        # „цялои“, „цало“
    c = _compound(tok)
    if c:
        return c
    if len(tok) >= 5:
        best = max(_NUM_LONG, key=lambda w: similarity(tok, w))
        if similarity(tok, best) >= 0.8:
            return _NUM[best]
    elif len(tok) >= 3:                       # кратките (пет, две, шест) – допуска 1 грешна буква,
        near = {_NUM[w] for w in _NUM_SHORT if levenshtein(tok, w) == 1}   # само ако е еднозначно
        if len(near) == 1:
            return near.pop()
    return None


_AND = {"и", "й", "ъ", "а", "у", "о", "е"}      # „и“ – и как го изкривява разпознаването


def _is_and(toks, j) -> bool:
    return j < len(toks) and toks[j] in _AND


def _kind(toks, j) -> str | None:
    c = _cls(toks[j]) if j < len(toks) else None
    if c and c[0] == "digit" and c[1] < 10 and float(c[1]).is_integer():
        return "unit"                         # „12 и 5“ – самостоятелна цифра като единици
    return c[0] if c else None


def _value(toks, j) -> float:
    return _cls(toks[j])[1]


def _parse_int(toks: list[str], i: int) -> tuple[float | None, int, str | None]:
    val, last, j = None, None, i
    while j < len(toks):
        if _is_and(toks, j) and val is not None:
            nk = _kind(toks, j + 1)
            if (nk == "unit" and last in ("tens", "hund")) or (nk in ("tens", "teen") and last == "hund"):
                j += 1
                continue
            break
        c = _cls(toks[j])
        if c is None:
            break
        k, v = c
        if val is None:
            if k == "digit":
                # „12 5“ – цяло число и самостоятелна цифра веднага след него → 12,5
                nxt = toks[j + 1] if j + 1 < len(toks) else ""
                if float(v).is_integer() and re.fullmatch(r"\d", nxt):
                    return v + int(nxt) / 10, j + 2, "digit"
                return v, j + 1, "digit"
            if k in ("unit", "teen", "tens", "hund"):
                val, last, j = v, k, j + 1
                continue
            break
        if (k in ("tens", "teen") and last == "hund") or (k == "unit" and last in ("tens", "hund")):
            val, last, j = val + v, k, j + 1
            continue
        break
    return val, j, last


def _parse_number(toks: list[str], i: int) -> tuple[float, int] | None:
    val, j, last = _parse_int(toks, i)
    if val is None:
        return None
    while j < len(toks):
        k = _kind(toks, j)
        if k in ("cm",):
            j += 1
        elif k == "dec":                                           # „дванайсет цяло (и) пет“
            j1 = j + 2 if _is_and(toks, j + 1) else j + 1
            frac, j2, _ = _parse_int(toks, j1)
            if frac is None:
                break
            val += frac / 10 ** len(str(int(frac)))
            j = j2
        elif _is_and(toks, j) and _kind(toks, j + 1) == "half":       # „… и половина“
            val += 0.5
            j += 2
        elif _is_and(toks, j) and _kind(toks, j + 1) == "unit" and last in ("teen", "unit", "digit"):
            val += _value(toks, j + 1) / 10                          # „дванайсет и пет“ = 12,5
            j += 2
            if _kind(toks, j) == "mm":
                j += 1
        elif _is_and(toks, j):                                       # „12 сантиметра и 5 милиметра“
            mm, j2, _ = _parse_int(toks, j + 1)
            if mm is not None and _kind(toks, j2) == "mm":
                val += mm / 10
                j = j2 + 1
            else:
                break
        elif k == "half":                                            # „дванайсет половина“
            val += 0.5
            j += 1
        else:
            break
    return val, j


def _split_glued(toks: list[str]) -> list[str]:
    """„итри“ → „и“, „три“; „двайсетитри“ остава за _compound."""
    out = []
    for t in toks:
        if len(t) >= 3 and t[0] in "иу" and t not in _NUM and _cls(t) is None:
            c = _cls(t[1:])
            if c and c[0] in ("unit", "teen", "half"):
                out += ["и", t[1:]]
                continue
        out.append(t)
    return out


def find_numbers(toks: list[str]) -> list[tuple[float, int, int]]:
    toks = _split_glued(toks)
    out, i = [], 0
    while i < len(toks):
        r = _parse_number(toks, i)
        if r:
            out.append((r[0], i, r[1]))
            i = r[1]
        else:
            i += 1
    return out


def fmt(v: float) -> str:
    return (f"{v:.1f}".rstrip("0").rstrip(".")).replace(".", ",")


# ------------------------------------------------------------------ съвпадение
@dataclass
class Match:
    id: str | None
    label: str
    score: float
    text: str
    slots: dict = field(default_factory=dict)
    value: float | None = None
    unit: str = ""
    reason: str = ""

    def as_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "score": round(self.score, 3), "text": self.text,
                "slots": self.slots, "value": self.value, "unit": self.unit, "reason": self.reason}


class CommandMatcher:
    def __init__(self, path: str) -> None:
        self.enabled = False
        p = Path(path)
        if not p.exists():
            log.info("Няма %s – командите са изключени", p)
            return
        cfg = json.loads(p.read_text(encoding="utf-8"))
        self.threshold = float(cfg.get("threshold", 0.72))
        self._raw_slots = cfg["slots"]
        self._raw_actions = cfg.get("actions", {})
        self.slots: dict[str, list[tuple[str, str]]] = {}
        for slot, values in cfg["slots"].items():
            self.slots[slot] = [(val, "".join(tokenize(v)))
                                for val, variants in values.items() for v in [val, *variants]]
        self.slot_labels = cfg.get("slot_labels", {})
        self.diffs = cfg.get("diffs", [])
        self.commands = cfg["commands"]
        self.value_cfg = cfg.get("value")            # None = команди без число
        self.actions = {aid: [ "".join(tokenize(w)) for w in a["words"]] for aid, a in cfg.get("actions", {}).items()}
        self.action_labels = {aid: a.get("label", aid) for aid, a in cfg.get("actions", {}).items()}
        cur = cfg.get("cursor") or {}
        self.bare_value = bool(cur.get("bare_value", True)) and self.value_cfg is not None
        self.advance = cur.get("advance", "next_empty")           # next_empty | next | none
        self.filler = ["".join(tokenize(w)) for w in cur.get("filler", ["см", "сантиметра"])]
        self.order = [c["id"] for c in self.commands]
        self.labels = {c["id"]: c["label"] for c in self.commands}
        self.send_text = os.getenv("SEND_TEXT", "0") == "1"
        self.enabled = True
        log.info("Заредени %d команди, %d действия, праг %.2f, стойност: %s", len(self.commands),
                 len(self.actions), self.threshold, self.value_cfg or "няма")

    def phrases(self) -> list[str]:
        """Думи за подсказване на разпознаването (Chrome contextual biasing)."""
        if not self.enabled:
            return []
        out: list[str] = []
        for values in self._raw_slots.values():
            out += list(values)
        for c in self.commands:
            out.append(c["label"].lower())
        out += [w for a in self._raw_actions.values() for w in a["words"][:3]]
        out += ["половина", "цяло", "сантиметра"]
        return list(dict.fromkeys(out))

    def legend(self) -> list[dict]:
        """Легенда за интерфейса: какво да се каже → какво прави (от commands.json)."""
        if not self.enabled:
            return []
        unit = (self.value_cfg or {}).get("unit", "")
        out = [{"say": f"{c['label'].lower()} 12,5", "does": f"{c['label']} = 12,5 {unit}".strip()}
               for c in self.commands]
        if self.bare_value:
            out.append({"say": "само число, напр. „дванайсет и половина“", "does": "Записва в маркираната стойност"})
        for aid, a in self._raw_actions.items():
            out.append({"say": a.get("say") or " / ".join(a["words"][:2]), "does": a.get("label", aid), "id": aid})
        return out

    # ---- маркер (курсор) върху стойностите: „напред“ / „назад“ / само число
    def move(self, cursor: str | None, step: int) -> str | None:
        if not self.order:
            return None
        if cursor not in self.order:
            return self.order[0]
        i = self.order.index(cursor) + step
        return self.order[max(0, min(len(self.order) - 1, i))]

    def after_set(self, key: str, values: dict[str, float]) -> str:
        """Къде отива маркерът след запис в key."""
        if self.advance == "none" or key not in self.order:
            return key
        i = self.order.index(key)
        if self.advance == "next":
            return self.order[min(i + 1, len(self.order) - 1)]
        n = len(self.order)
        for j in range(1, n):                                   # следващата празна (с превъртане)
            k = self.order[(i + j) % n]
            if k not in values:
                return k
        return key

    def _bare_value(self, tokens: list[str]) -> Match | None:
        """Само число („дванайсет и половина“, „12,5 см“) → стойност за маркираното поле."""
        if not self.bare_value:
            return None
        toks = _split_glued(tokens)
        nums = find_numbers(tokens)
        if not nums:
            return None
        covered = set()
        for _, a, b in nums:
            covered.update(range(a, b))
        rest = [t for i, t in enumerate(toks) if i not in covered]
        if any(max((similarity(t, f) for f in self.filler), default=0) < 0.75 and t not in ("и", "не") for t in rest):
            return None                                          # има и други думи – не е само число
        m = Match("value", "Стойност", 1.0, " ".join(tokens))
        m.unit = self.value_cfg.get("unit", "")
        m.value, m.reason = self._check_value(tokens, set())
        if m.reason:
            m.id = None
        else:
            m.label = f"Стойност – {fmt(m.value)} {m.unit}".strip()
        return m

    def state(self, values: dict[str, float], garment: int, event: str, key: str | None,
              entries: list[dict] | None = None, station: str = "", cursor: str | None = None,
              paused: bool = False) -> dict:
        """Текущото изделие: стойности по команди + разлики (a − b)."""
        labels = {c["id"]: c["label"] for c in self.commands}
        diffs = []
        for d in self.diffs:
            a, b = values.get(d["a"]), values.get(d["b"])
            v = None if a is None or b is None else round(a - b, 2)
            diffs.append({"id": d["id"], "label": d["label"], "value": v,
                          "text": None if v is None else ("+" if v > 0 else "") + fmt(v) + " " + (self.value_cfg or {}).get("unit", "")})
        return {"type": "measurements", "station": station, "garment": garment, "event": event, "key": key,
                "entries": [{"seq": i + 1, "id": e["id"], "ts": e["ts"][11:], "key": e["key"], "label": e["label"],
                             "value": e["value"], "text": e["text"] if self.send_text else ""}
                            for i, e in enumerate(entries or [])],
                "values": {c["id"]: {"label": labels[c["id"]], "value": values.get(c["id"])} for c in self.commands},
                "diffs": diffs, "complete": all(c["id"] in values for c in self.commands),
                "cursor": cursor, "cursor_label": self.labels.get(cursor, ""), "order": self.order,
                "paused": paused, "legend": self.legend()}

    def _best(self, slot: str, tokens: list[str]) -> tuple[str | None, float, str]:
        """Най-добрата стойност за слота; при равенство печели по-късната дума (поправка в речта)."""
        best = (None, 0.0, "", -1)
        cands = [(i, t) for i, t in enumerate(tokens)]
        cands += [(i + 1, tokens[i] + tokens[i + 1]) for i in range(len(tokens) - 1)]
        for pos, tok in cands:
            for value, variant in self.slots[slot]:
                s = similarity(tok, variant)
                if s > best[1] + 1e-9 or (abs(s - best[1]) < 1e-9 and pos > best[3]):
                    best = (value, s, tok, pos)
        return best[0], best[1], best[2]

    def _action(self, tokens: list[str]) -> tuple[str, float] | None:
        if not self.actions or len(tokens) > 4:      # действие = кратка самостоятелна фраза
            return None
        best = None
        # отделни думи + слепени съседни („из три“ → „изтри“) + цялата фраза слепена
        cands = tokens + [tokens[i] + tokens[i + 1] for i in range(len(tokens) - 1)] + ["".join(tokens)]
        for aid, words in self.actions.items():
            for tok in cands:
                for w in words:
                    s = similarity(tok, w)
                    if s >= 0.75 and (best is None or s > best[1]):
                        best = (aid, s)
        return best

    def _check_value(self, toks: list[str], used: set[str]) -> tuple[float | None, str]:
        vc = self.value_cfg
        nums = [n for n in find_numbers(toks)]
        if not nums:
            return None, "липсва число"
        k = 10 ** int(vc.get("decimals", 1))
        v = int(nums[-1][0] * k + 0.5) / k                           # последното число печели; 3,25 → 3,3
        if v < vc.get("min", float("-inf")) or v > vc.get("max", float("inf")):
            return v, f"{fmt(v)} е извън {fmt(vc['min'])}–{fmt(vc['max'])}"
        step = vc.get("step")
        if step and abs(round(v / step) * step - v) > 1e-6:
            return v, f"{fmt(v)} не е кратно на {fmt(step)}"
        return v, ""

    def match(self, text: str) -> Match | None:
        if not self.enabled:
            return None
        tokens = tokenize(text)
        if not tokens:
            return None
        words = [t for t in tokens if not t[0].isdigit()]
        found = {}
        for slot in self.slots:
            value, score, word = self._best(slot, words)
            found[slot] = {"value": value if score >= self.threshold else None,
                           "score": round(score, 3), "word": word}

        for cmd in self.commands:
            if all(found[s]["value"] == v for s, v in cmd["slots"].items()):
                score = min(found[s]["score"] for s in cmd["slots"])
                m = Match(cmd["id"], cmd["label"], score, text, found)
                if self.value_cfg:
                    m.unit = self.value_cfg.get("unit", "")
                    m.value, m.reason = self._check_value(tokens, set())
                    if m.reason and self.value_cfg.get("required", True):
                        m.id = None                                  # командата е позната, но не е валидна
                    else:
                        m.label = f"{cmd['label']} – {fmt(m.value)} {m.unit}".strip()
                return m

        if all(found[s]["value"] is None for s in self.slots):   # само число → маркираната стойност
            bare = self._bare_value(tokens)                     # (преди действията: „цяло и три“ ≠ „изтри“)
            if bare is not None:
                bare.text, bare.slots = text, found
                return bare
        act = self._action(tokens)
        if act:
            return Match(act[0], self.action_labels[act[0]], act[1], text, found)
        missing = [s for s in self.slots if found[s]["value"] is None]
        return Match(None, "", 0.0, text, found, reason="не разпознах: " + ", ".join(self.slot_labels.get(s, s) for s in missing))
