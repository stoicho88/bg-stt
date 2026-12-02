"""
Свеждане на разпознатия текст до команда.

Всяка команда е комбинация от „слотове“ (изделие + вертикала + страна).
За всеки слот се търси най-близката дума в текста по Levenshtein, затова:
  - редът на думите няма значение („горе ляво сако“ = „сако горе ляво“),
  - формите се покриват от вариантите („горния“, „отгоре“, „вляво“, „лявото“…),
  - грешки в разпознаването се прощават („подплтата“, „дяснo“).
Латиница (напр. „sako gore dqsno“) се транслитерира преди сравнението.

commands.json:
{
  "threshold": 0.72,                 # минимално сходство за всеки слот (0..1)
  "slots": { "<слот>": { "<стойност>": ["вариант", ...] } },
  "commands": [ {"id": "...", "label": "...", "slots": {"<слот>": "<стойност>"}} ]
}
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("commands")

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


def normalize(text: str) -> list[str]:
    t = translit(text).replace("ё", "е").replace("ѝ", "и")
    return re.findall(r"[а-яa-z0-9]+", t)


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


@dataclass
class Match:
    id: str | None
    label: str
    score: float
    text: str
    slots: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "score": round(self.score, 3),
                "text": self.text, "slots": self.slots}


class CommandMatcher:
    def __init__(self, path: str) -> None:
        self.enabled = False
        p = Path(path)
        if not p.exists():
            log.info("Няма %s – командите са изключени", p)
            return
        cfg = json.loads(p.read_text(encoding="utf-8"))
        self.threshold = float(cfg.get("threshold", 0.72))
        # slot -> [(value, normalized_variant)]
        self.slots: dict[str, list[tuple[str, str]]] = {}
        for slot, values in cfg["slots"].items():
            self.slots[slot] = [(val, " ".join(normalize(v)).replace(" ", ""))
                                for val, variants in values.items() for v in [val, *variants]]
        self.commands = cfg["commands"]
        self.enabled = True
        log.info("Заредени %d команди, %d слота, праг %.2f", len(self.commands), len(self.slots), self.threshold)

    def _best(self, slot: str, tokens: list[str]) -> tuple[str | None, float, str]:
        """Най-добрата стойност за слота; при равенство печели по-късната дума (поправка в речта)."""
        best = (None, 0.0, "", -1)
        # кандидати: отделни думи + слепени съседни двойки („под плата“ → „подплата“)
        cands = [(i, t) for i, t in enumerate(tokens)]
        cands += [(i + 1, tokens[i] + tokens[i + 1]) for i in range(len(tokens) - 1)]
        for pos, tok in cands:
            for value, variant in self.slots[slot]:
                s = similarity(tok, variant)
                if s > best[1] + 1e-9 or (abs(s - best[1]) < 1e-9 and pos > best[3]):
                    best = (value, s, tok, pos)
        return best[0], best[1], best[2]

    def match(self, text: str) -> Match | None:
        if not self.enabled:
            return None
        tokens = normalize(text)
        if not tokens:
            return None
        found = {}
        for slot in self.slots:
            value, score, word = self._best(slot, tokens)
            found[slot] = {"value": value if score >= self.threshold else None,
                           "score": round(score, 3), "word": word}
        for cmd in self.commands:
            if all(found[s]["value"] == v for s, v in cmd["slots"].items()):
                score = min(found[s]["score"] for s in cmd["slots"])
                return Match(cmd["id"], cmd["label"], score, text, found)
        return Match(None, "", 0.0, text, found)
