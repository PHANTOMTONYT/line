"""Hear the owner's words right: the hints, the free repair, and the bounded model repair.

Three promises, and the tests hold each one:

  * a command Line already understands comes back byte-identical -- the fast path pays nothing, and nothing
    that arrives correct can be changed by a later step;
  * the repairs that fire are the mishearings that were actually measured (backend/data/line.log and the
    TTS -> STT battery), they touch only the word that was wrong, and the corrected sentence still has to pass
    speech_gate before anything acts on it;
  * the model's proposal is accepted only when it is a repair of one word into Line's own vocabulary -- a
    model that invents ("open the king account" -> "open the bank account") must be refused.

The vocabulary itself is checked for Sarvam's limits (50 terms, 64 characters) and for the word that started this
("YouTube" was being heard as "the tube" because the bar asked for no hints at all).
"""
import asyncio

import pytest

from app import instant, speech_fix, vocab, voice

MEASURED = [
    ("Go to the tube.", "Go to YouTube."),                       # line.log 22 Dec 07:37
    ("Open the G means.", "Open the Gmail."),
    ("Summarize my meal.", "Summarize my mails."),
    ("Summarize my needs.", "Summarize my mails."),
    ("Hayline, open YouTube.", "Hey Line, open YouTube."),       # line.log 21 Dec 23:25
    ("Open what's app", "Open WhatsApp"),
    ("open premier pro", "open Premiere Pro"),
    ("Open GME.", "Open Gmail."),
    ("Open GRU.", "Open Groww."),
    ("Open Grove.", "Open Groww."),
    ("Look up Sambhav Me on YouTube.", "Look up Sambhavami on YouTube."),
]


@pytest.mark.parametrize("heard,meant", MEASURED)
def test_the_mishearings_we_measured_are_repaired(heard, meant):
    fixed, how = speech_fix.repair_local(heard)
    assert fixed == meant and how


@pytest.mark.parametrize("text", [
    "scroll down", "next tab", "go back", "close all the 4 chrome tabs", "open youtube", "zoom in", "pause it",
    "brighter", "click on the second video", "close chrome", "Hello", "what is the world news today",
])
def test_a_command_line_already_understands_is_never_touched(text):
    """The fast path: instant.py and chain.py understand it, so the repair must hand it back byte-identical."""
    assert speech_fix.repair_local(text) == (text, "")
    assert asyncio.run(speech_fix.repair(text)) == (text, "")          # and without a model call either


def test_room_talk_is_left_alone():
    for text in ("And I will join you", "I just do not forget", "so anyway i told him to call me later"):
        assert speech_fix.repair_local(text) == (text, "")


def test_a_spelled_out_count_becomes_a_count_that_instant_py_can_use():
    """With hints on, "4" came back as "four" and "close all the four Chrome tabs" stopped matching."""
    fixed, how = speech_fix.repair_local("close all the four Chrome tabs")
    assert fixed == "close all the 4 Chrome tabs" and "number word" in how
    assert instant.match(fixed) == instant.match("close all the 4 chrome tabs")
    assert speech_fix.repair_local("open the four tabs")[0] == "open the 4 tabs"
    assert speech_fix.repair_local("I have four ideas for the office")[0] == "I have four ideas for the office"


# ---- the model's proposal is kept only when it is a repair, not a rewrite -------------------------------
def test_one_word_of_vocabulary_is_accepted():
    assert speech_fix.acceptable("Go to the tube", "Go to YouTube")
    assert speech_fix.acceptable("Summarize my meal", "Summarize my mails")
    assert speech_fix.acceptable("Open the G means", "Open the Gmail")


@pytest.mark.parametrize("before,after", [
    ("Open the King account", "Open the bank account"),      # measured: the fast model said exactly this
    ("Go to the tube", "Go to the Tube"),
    ("Open the G means", "Open the gates"),
    ("open youtube", "open youtube and play a song"),        # words added
    ("summarise my mail", "close all the tabs"),             # a different command
    ("Open the King account", "Open"),                       # nothing to justify it
    ("", "Open YouTube"),
])
def test_a_rewrite_is_refused(before, after):
    assert not speech_fix.acceptable(before, after)


def test_the_model_is_never_asked_when_the_table_already_knew_the_answer(monkeypatch):
    from app.llm import llm

    async def boom(*a, **k):
        raise AssertionError("the table answered; no model call belongs here")

    monkeypatch.setattr(llm, "text", boom)
    assert asyncio.run(speech_fix.repair("Go to the tube."))[1] == "mishearing"


def test_a_late_or_silent_model_leaves_the_transcript_alone(monkeypatch):
    """Timeboxed: past the budget the transcript stands, exactly as heard."""
    from app.llm import llm

    async def slow(*a, **k):
        await asyncio.sleep(1.0)
        return "Open Gmail."

    monkeypatch.setattr(llm, "text", slow)
    assert asyncio.run(speech_fix.repair("Open the Krome app.", budget=0.05)) == ("Open the Krome app.", "")

    async def no_key(*a, **k):
        raise RuntimeError("no provider")

    monkeypatch.setattr(llm, "text", no_key)
    assert asyncio.run(speech_fix.repair("Open the Krome app.", budget=0.5)) == ("Open the Krome app.", "")


def test_a_fast_model_that_answers_within_the_budget_is_used(monkeypatch):
    from app.llm import llm

    async def quick(system, user, *, tier="smart", max_tokens=0, **k):
        assert tier == "fast" and "allowed" in user                 # narrow job, given the vocabulary
        return "Open the Chrome app."

    monkeypatch.setattr(llm, "text", quick)
    assert asyncio.run(speech_fix.repair("Open the Krome app.", budget=0.5)) == ("Open the Chrome app.", "fast model")


# ---- the vocabulary ------------------------------------------------------------------------------------
def test_the_hints_fit_the_api_and_carry_the_words_that_were_coming_back_wrong():
    terms = voice.keyterms()
    assert 0 < len(terms) <= vocab.MAX_TERMS and all(len(t) <= vocab.MAX_CHARS for t in terms)
    assert {"YouTube", "Gmail", "WhatsApp", "Spotify", "Chrome", "Premiere Pro"} <= set(terms)
    assert any(t.lower().startswith("tab") for t in terms)            # instant.py's nouns
    assert vocab.MAX_TERMS == 50                                       # Sarvam's limit for saaras:v4


def test_the_owner_is_in_his_own_vocabulary():
    assert "Sambhavami" in voice.keyterms()


def test_a_hint_list_can_no_longer_be_read_back_as_a_message():
    """The 18 Dec failure: with a list of contact names the recogniser invented text. The guard still holds."""
    terms = voice.keyterms()
    assert voice.echoes_hints(", ".join(terms[:8]), terms)
    assert not voice.echoes_hints("Hey Line, open YouTube and close all the tabs", terms)


def test_the_gate_runs_after_the_repair(monkeypatch):
    """A corrected sentence is still judged, so room talk cannot slip through by being corrected into a command."""
    from app import speech_gate

    monkeypatch.setattr(voice, "configured", lambda: True)

    async def fake_transcribe(*a, **k):
        return {"raw_text": "And I will join you", "text": "And I will join you", "language_code": "en-IN"}

    monkeypatch.setattr(voice, "_transcribe", fake_transcribe)
    seen = []

    async def judge(text, **k):
        seen.append(text)
        return speech_gate.Verdict(False, "it sounds like you talking to someone else")

    monkeypatch.setattr(speech_gate, "judge", judge)
    out = asyncio.run(voice.transcribe(b"wav", "a.wav", "audio/wav"))
    assert seen == ["And I will join you"] and out["text"] == "" and out["heard"] == "And I will join you"


def test_room_talk_costs_no_model_call(monkeypatch):
    """The gate's free rules already refuse it, so the repair pass must not spend a fast-tier call on the room."""
    from app.llm import llm

    async def boom(*a, **k):
        raise AssertionError("background talk must not reach the model")

    monkeypatch.setattr(llm, "text", boom)
    assert asyncio.run(speech_fix.repair("And I will join you")) == ("And I will join you", "")
    assert asyncio.run(speech_fix.repair("I just do not forget")) == ("I just do not forget", "")
