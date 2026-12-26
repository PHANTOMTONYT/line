"""Repair a mis-heard transcript before Line decides what to do with it.

Gemini never hears the owner; Sarvam does, and only its text reaches the model. So when the recogniser writes
"Go to the tube" for "go to YouTube", no amount of model cleverness can help unless something puts the word back
first. This module is that something, and it is deliberately the narrowest correction in the app:

  1. a transcript Line already understands is returned byte-identical -- the fast path never pays for this
     (instant.py's rules, chain.is_move, a screen request, a clause the classifier is sure about);
  2. a short table of mishearings taken from this owner's own log is applied in code: free, ~0 ms, no model;
  3. only if that changed nothing, one timeboxed fast-tier call proposes a repair, and the proposal is kept only
     when it satisfies every rule below -- otherwise the transcript stands:
        * every changed word sits in ONE contiguous run of the sentence;
        * what was put there is vocabulary (app, site, command word or the owner's name) -- nothing else;
        * no word is added anywhere else, and no command verb appears that was not spoken;
        * an empty, late or malformed answer means "no repair".

A transcript that came through here still goes to speech_gate.judge afterwards, so a corrected sentence is still
subject to the addressed-to-agent check before anything acts on it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time

log = logging.getLogger("line.speech_fix")

MODEL_BUDGET_S = 0.4              # a couple of hundred milliseconds, or nothing (the fast tier is only a last try)

# Mishearings this owner actually produced (backend/data/line.log) and the word that was meant. Keys are matched
# case-insensitively as whole words; the replacement keeps the sentence around it untouched.
_MISHEARD: tuple[tuple[str, str], ...] = (
    # the wake word: getting this wrong costs the whole sentence
    (r"\bhay\s?line\b", "Hey Line"),                    # "Hayline, open YouTube."
    (r"\bhai\s?line\b", "Hey Line"),
    (r"\bhi\s?line\b", "Hey Line"),
    (r"\bhey\s?lion\b", "Hey Line"),
    # sites and brands
    (r"\bthe tube\b", "YouTube"),                       # "Go to the tube." (line.log 07:37)
    (r"\byou\s+tube\b", "YouTube"),
    (r"\byu\s+tube\b", "YouTube"),
    (r"\bu\s+tube\b", "YouTube"),
    (r"\bg means\b", "Gmail"),                          # "Open the G means." (battery: "Open GME.")
    (r"\bg me\b", "Gmail"),
    (r"\bg male\b", "Gmail"),
    (r"\bgee\s?mail\b", "Gmail"),
    (r"(?<=\bopen )(?:the )?g\s?m\s?e\b", "Gmail"),     # "Open GME." (battery, pace 1.6)
    (r"\bwhat'?s\s?app\b", "WhatsApp"),
    (r"\bprime\s?here pro\b", "Premiere Pro"),
    (r"\bpremier pro\b", "Premiere Pro"),
    (r"(?<=\bopen )(?:the )?(?:grove|gru|grow|guru)\b", "Groww"),   # "Open GRU." / "Open Grove."
    # Line's own nouns: in "summarise my ___" the owner means his mails (battery: "my meal", "my needs")
    (r"\b(summari[sz]e|summarize) my (?:meal|needs|males?|mills)\b", r"\1 my mails"),
    (r"\bmy meal\b", "my mail"),
    # the owner's names
    (r"\bsambhav\s?me\b", "Sambhavami"),
    (r"\bsamba\s?vami\b", "Sambhavami"),
)
_COMPILED = tuple((re.compile(p, re.I), r) for p, r in _MISHEARD)

# A number the recogniser spelled out ("close all the four tabs") is a number to instant.py's rules, which count
# digits: with the hints on, "4" came back as "four" and the command stopped matching.
_COUNTS = re.compile(r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\b"
                     r"(?=\s+(?:(?:chrome|edge|brave|firefox|browser)\s+)?(?:tabs?|windows?|screens?))", re.I)
_NUMBER = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
           "nine": "9", "ten": "10"}


def _known(text: str) -> bool:
    """Line already understands this sentence: correcting it could only break it."""
    from . import chain, instant, speech_gate
    try:
        if instant.match(text) or chain.is_move(text) or instant.screen_request(text):
            return True
    except Exception as exc:                       # a rule engine that cannot answer must not block a repair
        log.debug("speech fix: the rule check failed (%s)", type(exc).__name__)
    try:
        if speech_gate._understood(text):
            return True
    except Exception:
        pass
    return False


def repair_local(text: str) -> tuple[str, str]:
    """The free repair. Returns (text, how); how is "" when nothing was changed."""
    t = (text or "").strip()
    if not t or _known(t):
        return text, ""
    how: list[str] = []
    for pattern, replacement in _COMPILED:
        fixed = pattern.sub(replacement, t, count=1)
        if fixed != t:
            t, _ = fixed, how.append("mishearing")
    counted = _COUNTS.sub(lambda m: _NUMBER[m.group(1).lower()], t)
    if counted != t:
        t, _ = counted, how.append("number word")
    return t, " + ".join(dict.fromkeys(how))


def _surely_not_for_line(text: str) -> bool:
    """The gate's free rules already know this sentence was not aimed at Line ("And I will join you"). Repairing it
    cannot make it a command, and a model call to try would be spent on the room."""
    from . import speech_gate
    try:
        verdict = speech_gate.local(text)
    except Exception:
        return False
    return verdict is not None and not verdict.addressed


def _words(text: str) -> list[str]:
    return re.findall(r"[\w'’]+", (text or "").lower())


def _vocabulary() -> set[str]:
    from . import vocab
    out: set[str] = set()
    for term in vocab.terms():
        out.add(term.lower())
        out.update(w for w in _words(term) if len(w) > 2)
    return out


def acceptable(before: str, after: str) -> bool:
    """Is `after` a repair of `before` we are willing to act on? One changed run, vocabulary only, nothing added."""
    if not after or not after.strip() or "\n" in after:
        return False
    bw, aw = _words(before), _words(after)
    if not bw or not aw or len(aw) > len(bw):
        return False
    head = 0
    while head < min(len(bw), len(aw)) and bw[head] == aw[head]:
        head += 1
    tail = 0
    while tail < min(len(bw), len(aw)) - head and bw[-1 - tail] == aw[-1 - tail]:
        tail += 1
    changed_before = bw[head: len(bw) - tail]
    changed_after = aw[head: len(aw) - tail]
    if len(changed_after) > 3 or len(changed_before) > 4:      # one repair, not a rewrite
        return False
    if not changed_after:
        return False                                            # a deletion has nothing to justify it
    words = _vocabulary()
    if not all(w in words for w in changed_after):              # what was put back must be a known word
        return False
    from .speech_gate import _COMMAND_WORDS
    if any(w in _COMMAND_WORDS for w in aw if w not in bw):     # never a new verb: no invented commands
        return False
    return True


_SYSTEM = ("You repair exactly one spoken command transcript for a desktop assistant whose owner speaks English, "
           "Telugu and Hindi mixed together. Fix a word ONLY when it is clearly the recogniser mishearing a word "
           "from the allowed list. Rules: never add a word; never delete a word that carries meaning; never change "
           "anything that is already correct; never introduce an action, name or number that is not in the "
           "transcript; keep the language, the word order and the punctuation. Reply with the corrected line only, "
           "on one line, with no explanation. If nothing is clearly wrong, repeat the transcript exactly.")


async def repair(text: str, budget: float = MODEL_BUDGET_S) -> tuple[str, str]:
    """(text_to_use, how_it_was_repaired). how is "" when the transcript was left alone."""
    t = (text or "").strip()
    if not t or _known(t):
        return text, ""
    fixed, how = repair_local(t)
    if how:
        return fixed, how
    if _surely_not_for_line(t):                     # room talk: the gate will drop it, so do not pay a model call
        return t, ""
    said = await _ask(t, budget)
    if said and acceptable(t, said):
        log.info("speech fix: model repaired %r -> %r in the budget", t[:60], said[:60])
        return said.strip(), "fast model"
    return t, ""


async def _ask(text: str, budget: float) -> str | None:
    from . import vocab
    from .llm import llm

    payload = json.dumps({"transcript": text[:300], "allowed": vocab.terms()})

    async def call() -> str:
        return await llm.text(_SYSTEM, payload, tier="fast", max_tokens=60)

    t0 = time.perf_counter()
    try:
        out = await asyncio.wait_for(call(), timeout=budget)
    except asyncio.TimeoutError:
        log.info("speech fix: no repair inside %.2f s, transcript kept", budget)
        return None
    except Exception as exc:                       # no key, no network, a refused model: keep what we heard
        log.info("speech fix: the fast model could not answer (%s), transcript kept", type(exc).__name__)
        return None
    log.info("speech fix: model answered in %.2f s", time.perf_counter() - t0)
    return (out or "").strip().strip('"')
