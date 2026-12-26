"""Where one request's seconds went, stage by stage, in line.log for every turn.

One `Turn` per request, carried in a contextvar so the router, the agent loop and the voice helpers can add to it
without passing it around. `main.create_task` starts it and, when the request is over, publishes the whole thing as
`voice.timing` (stage "Turn") next to the per-stage events that were already logged, so a slow turn can be read out
of `backend/data/line.log` without a profiler.

Stages (milliseconds, measured where they happen):
  capture   the clip the person spoke (reported by the client, else the audio length)
  stt       speech recognition of that clip
  routing   from the request arriving to the path being chosen
  model     every model round trip of the turn, added up
  ttft      time to the first token of the answering call
  tools     every tool call, added up
  answer    time to the first complete sentence of the answer
  tts       speech synthesis of the first sentence
  first_audio  request start -> first sentence's audio ready
  total     request start -> the reply the person hears or reads
"""

from __future__ import annotations

import contextvars
import time
from typing import Any

_turn: contextvars.ContextVar["Turn | None"] = contextvars.ContextVar("turn_timing", default=None)


class Turn:
    def __init__(self, surface: str = "", source: str = "") -> None:
        self.t0 = time.perf_counter()
        self.surface, self.source = surface, source
        self.ms: dict[str, float] = {}
        self.info: dict[str, Any] = {}

    def mark(self, stage: str, ms: float) -> None:
        self.ms[stage] = round(max(0.0, ms), 1)

    def add(self, stage: str, ms: float) -> None:
        self.ms[stage] = round(max(0.0, self.ms.get(stage, 0.0)) + max(0.0, ms), 1)

    def note(self, **values: Any) -> None:
        self.info.update(values)

    def elapsed(self) -> float:
        return (time.perf_counter() - self.t0) * 1000

    def summary(self) -> dict:
        out: dict[str, Any] = {"stage": "Turn", "surface": self.surface, "source": self.source}
        out.update(self.ms)
        out["total"] = round(self.elapsed(), 1)
        out.update({k: v for k, v in self.info.items() if v is not None})
        return out


def start(surface: str = "", source: str = "") -> Turn:
    turn = Turn(surface, source)
    _turn.set(turn)
    return turn


def current() -> Turn | None:
    return _turn.get()


def mark(stage: str, ms: float) -> None:
    if (turn := _turn.get()) is not None:
        turn.mark(stage, ms)


def add(stage: str, ms: float) -> None:
    if (turn := _turn.get()) is not None:
        turn.add(stage, ms)


def note(**values: Any) -> None:
    if (turn := _turn.get()) is not None:
        turn.note(**values)


def summary() -> dict:
    """The current turn's stages so far ({} when no turn was started, e.g. inside a test or a worker)."""
    turn = _turn.get()
    return turn.summary() if turn is not None else {}


class _Span:
    """`with turntime.span("routing"):` -- adds the block's duration to a stage."""

    def __init__(self, stage: str) -> None:
        self.stage = stage

    def __enter__(self) -> "_Span":
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *exc: Any) -> None:
        add(self.stage, (time.perf_counter() - self.t0) * 1000)


def span(stage: str) -> _Span:
    return _Span(stage)


# ---- the stages that happen in another HTTP request ------------------------------------------------
# The clip is transcribed by /voice/transcribe, then the text is posted to /api/v1/tasks: two requests, one turn. The
# transcription leaves its numbers here for the task that follows in the same session.
_transcripts: dict[str, dict] = {}
_transcripts_order: list[str] = []


def note_transcription(session_id: str | None, ms: float, audio_ms: float = 0.0, chars: int = 0, model: str = "") -> None:
    key = session_id or "-"
    _transcripts[key] = {"stt": round(ms, 1), "audio_ms": round(audio_ms, 1), "chars": chars, "stt_model": model}
    _transcripts_order.append(key)
    for stale in _transcripts_order[:-8]:                 # keep the last few sessions only
        _transcripts.pop(stale, None)
    del _transcripts_order[:-8]


def take_transcription(session_id: str | None) -> dict:
    return _transcripts.pop(session_id or "-", {}) or {}


# ---- sentences that exist before the turn does -----------------------------------------------------
# A spoken answer used to arrive in one piece after the whole turn, so the person heard nothing until every tool and model
# call had finished. Sentences that are finished (and backed by this turn's own tool results) are kept here while the turn
# is still running; the client polls /api/v1/voice/live and speaks them, and the reply it gets at the end only adds the rest.
_partial: dict[str, dict] = {}


def begin_speech(session_id: str | None) -> dict:
    entry = {"turn": (time.time_ns() // 1000), "sentences": [], "done": False}
    _partial[session_id or "-"] = entry
    if len(_partial) > 16:                                 # keep the last few sessions only
        for stale in list(_partial)[:-16]:
            _partial.pop(stale, None)
    return entry


def note_sentence(session_id: str | None, sentence: str) -> None:
    entry = _partial.get(session_id or "-")
    if entry is None or entry["done"] or not sentence.strip():
        return
    entry["sentences"].append(sentence.strip())


def partial_speech(session_id: str | None) -> dict:
    entry = _partial.get(session_id or "-") or {"turn": 0, "sentences": [], "done": True}
    return {"turn": entry["turn"], "sentences": list(entry["sentences"]), "done": entry["done"]}


def end_speech(session_id: str | None, spoken: str | None = None) -> None:
    """The turn is over: keep what was said so a late poll still sees it, and stop offering anything new. Pass `spoken` to
    drop sentences the final answer no longer contains."""
    entry = _partial.get(session_id or "-")
    if entry is None:
        return
    entry["done"] = True
    if spoken is not None:
        entry["sentences"] = [s for s in entry["sentences"] if s in spoken]
