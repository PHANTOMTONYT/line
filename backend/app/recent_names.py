"""Names the user said recently (a YouTube channel, a person), so a speech-to-text slip of the same name is mended.

18 Dec: a channel name worked, then the next sentence came through one letter off and Line opened a different, real
channel of that name. A name that sounds almost the same as one used in the last few days is taken to be that one.
"""
from __future__ import annotations

import json
import os
import re
import time
from difflib import SequenceMatcher

_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "recent_names.json")
_KEEP_S = 7 * 24 * 3600


def _load() -> dict[str, float]:
    try:
        with open(_FILE, encoding="utf-8") as f:
            data = json.load(f)
        now = time.time()
        return {k: v for k, v in data.items() if now - v < _KEEP_S}
    except (OSError, ValueError):
        return {}


def names() -> list[str]:
    """The names still in force (recent ones only), newest first. Used as recognition hints."""
    items = _load()
    return [k for k, _ in sorted(items.items(), key=lambda kv: -kv[1])]


def remember(name: str) -> None:
    name = " ".join(w.capitalize() for w in name.split())
    if not name or len(name) < 4:
        return
    data = _load()
    data[name] = time.time()
    try:
        os.makedirs(os.path.dirname(_FILE), exist_ok=True)
        with open(_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except OSError:
        pass


def _squash(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower())


def mend(text: str, names=None, ratio: float = 0.8) -> str:
    """Replace a near-miss of a recent name (a slip of one or two letters) with the name itself."""
    names = _load() if names is None else names
    if not names or not text:
        return text
    words = text.split()
    out = text
    for name in names:
        n = len(name.split())
        target = _squash(name)
        for i in range(len(words) - n + 1):
            span = words[i:i + n]
            raw = " ".join(span)
            core = re.sub(r"(?:'s|s')?[^\w']*$", "", raw)        # "Name's," -> "Name"
            got = _squash(core)
            if not got or got == target:
                continue
            if SequenceMatcher(None, got, target).ratio() >= ratio and abs(len(got) - len(target)) <= 3:
                out = out.replace(core, name, 1)
    return out
