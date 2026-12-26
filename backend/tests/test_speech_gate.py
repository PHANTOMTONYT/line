"""Do not act on speech that was not meant for Line (Freefall's `addressed_to_agent`, decide/base.py).

The microphone is open all day, so it hears the room: a phone call in Telugu, someone in the kitchen in Hindi, a
video's own audio. Line used to answer any of it once it had replied recently -- the owner's log has "And I will join
you", "I just don't forget" and a Bengali sentence from the next room being run as commands. The gate has to keep
three promises at once, and these tests hold it to all three:

  * background talk is ignored, without a model call, and by default when nothing is sure;
  * "Hey Line" and the talk key always pass, and a command Line already knows ("scroll down") never waits for a model;
  * a real request in Telugu, Hindi or English still gets through, including one the rules cannot read.
"""
import asyncio

import pytest

from app import speech_gate, voice

BACKGROUND = [
    "And I will join you",
    "I just don't forget",
    "so anyway i told him to call me later",
    "we have to leave tomorrow morning",
    "he is not coming today",
    "it was like that only",
    "ok",
    "yes",
]


@pytest.mark.parametrize("text", BACKGROUND)
def test_background_talk_is_ignored_without_a_model(text, monkeypatch):
    """A sentence about other people is decided locally: no key, no network, no model."""
    from app.llm import llm

    async def boom(*a, **k):
        raise AssertionError("the gate must not call a model for obvious background talk")

    monkeypatch.setattr(llm, "text", boom)
    verdict = asyncio.run(speech_gate.judge(text, active=False, mid_task=False))   # no turn behind it: the room
    assert verdict.addressed is False
    assert verdict.by


def test_the_owners_three_log_lines_are_ignored():
    """These are from backend/data/line.log: room conversation Line answered as commands."""
    for text in ("And I will join you", "I just don't forget"):
        verdict = speech_gate.local(text)
        assert verdict is not None and not verdict.addressed, text


@pytest.mark.parametrize("text", [
    "scroll down",
    "next tab",
    "open the calculator and search 30 plus 44",
    "Hey Line, open YouTube",
    "hey line open youtube",
    "open youtube",
    "close all the 4 chrome tabs",
    "click on the second video",
    "play the latest video of Fireship",
    "what's the weather in Bangalore",
    "can you open chrome",
    "brighter",
    "a bit louder",
    "my github",
    "whats the time",
    "how many tabs are open",
])
def test_requests_pass_without_a_model(text, monkeypatch):
    from app.llm import llm

    async def boom(*a, **k):
        raise AssertionError(f"a clear request must not wait for a model: {text!r}")

    monkeypatch.setattr(llm, "text", boom)
    assert asyncio.run(speech_gate.judge(text)).addressed is True


def test_telugu_and_hindi_requests_pass_on_their_request_word():
    for text in ("యూట్యూబ్ ఓపెన్ చెయ్యి", "యూట్యూబ్ తెరవు", "यूट्यूब खोलो", "मौसम क्या है"):
        verdict = speech_gate.local(text)
        assert verdict is not None and verdict.addressed, text


def test_a_held_talk_key_always_passes():
    """You pressed the key on purpose: even a sentence the rules would drop goes through."""
    verdict = asyncio.run(speech_gate.judge("And I will join you", talk_key=True))
    assert verdict.addressed is True and verdict.by == "you held the talk key"


def test_an_answer_passes_only_while_a_reply_is_fresh():
    from app import instant
    instant._last.update(action=None, at=0.0, label="")     # no earlier test's "close this tab" may still be repeating
    for text in ("yes", "the second one", "a little more"):
        assert asyncio.run(speech_gate.judge(text, followup=True)).addressed is True, text
        assert asyncio.run(speech_gate.judge(text, followup=False, active=False, mid_task=False)).addressed is False, text
    assert asyncio.run(speech_gate.judge("again")).addressed is True     # a repeat word on its own is still a command


# ---- the owner was being swallowed: every one of these is from backend/data/line.log, 22 Dec 08:21-08:22 ----------
@pytest.mark.parametrize("text", [
    "I meant to skip, not pause.",
    "You're not at all listening to me.",
    "I meant D O I V O.",
    "ImentDOIVO",                                 # the same correction, as the recognizer glued it on 22 Dec
    "I meant next short.",
    "Headline.",                                  # the recognizer's spelling of "Hey Line"
])
def test_what_the_owner_said_is_heard_without_a_model(text, monkeypatch):
    """Heard correctly, then dropped: a correction, a complaint to Line, a wake word, decided by the rules alone."""
    from app.llm import llm

    async def boom(*a, **k):
        raise AssertionError(f"the owner's own words must not wait for a model: {text!r}")

    monkeypatch.setattr(llm, "text", boom)
    assert asyncio.run(speech_gate.judge(text, active=False, mid_task=False)).addressed is True, text


def test_hello_is_answered_mid_conversation_and_shown_when_it_is_not():
    """"Hello." alone is the owner starting to talk to Line, not the room. Mid-conversation it is a greeting to
    answer; with nothing going on it is shown with one click -- either way it is never swallowed."""
    live = asyncio.run(speech_gate.judge("Hello.", followup=True, active=True, mid_task=False))
    assert live.addressed is True
    idle = asyncio.run(speech_gate.judge("Hello.", followup=False, active=False, mid_task=False))
    assert idle.addressed is False and idle.offer is True and idle.by


def test_a_slow_model_is_not_a_verdict(monkeypatch):
    """The fast tier takes 0.9-3.8 s on this owner's plan; the 0.6 s cap used to mean "ignore". Now a slow model
    falls through to the rules and the conversation: mid-conversation the sentence is taken, and the room is still
    not let in."""
    from app.llm import llm

    async def slow(*a, **k):
        await asyncio.sleep(1)

    monkeypatch.setattr(llm, "text", slow)
    assert asyncio.run(speech_gate.judge("the thing from before is still open", active=True,
                                         budget=0.05)).addressed is True
    quiet = asyncio.run(speech_gate.judge("the thing from before is still open", active=False, mid_task=False,
                                          budget=0.05))
    assert quiet.addressed is False and quiet.offer is True         # nothing to go on: shown with one click, never run
    dropped = asyncio.run(speech_gate.judge("we have to leave tomorrow morning", active=True, budget=0.05))
    assert dropped.addressed is False, "a slow model must not turn room talk into a command"


def test_a_script_line_cannot_read_is_offered_not_swallowed(monkeypatch):
    """Telugu with no request word in it is exactly where the TV and the owner look alike. Line asks (one click)
    instead of guessing: it never acts on it and never leaves the person with nothing."""
    from app.llm import llm

    async def slow(*a, **k):
        await asyncio.sleep(1)

    monkeypatch.setattr(llm, "text", slow)
    verdict = asyncio.run(speech_gate.judge("వసనం మధురం బలిత.", followup=True, active=True, budget=0.05))
    assert verdict.addressed is False and verdict.offer is True


def test_room_talk_mid_conversation_is_shown_and_never_run():
    verdict = asyncio.run(speech_gate.judge("And I will join you", followup=True, active=True, mid_task=False))
    assert verdict.addressed is False and verdict.offer is True


def test_a_word_for_somebody_in_the_room_is_not_a_request():
    """A question aimed at a person ("How are you baby?") is not a question for Line, and one English topic word
    inside a Telugu sentence is how the TV slipped in before."""
    for text in ("How are you baby?", "ఓహ్, నాకు ఎవరో share కూడా తీస్తారా మంచోళ్ళు"):
        verdict = asyncio.run(speech_gate.judge(text, active=True, mid_task=False, budget=0.05))
        assert verdict.addressed is False, text


def test_an_unreadable_language_asks_the_fast_model(monkeypatch):
    """Bengali with no request word in it: the rules cannot tell, so the fast tier decides."""
    from app.llm import llm

    seen = []

    async def yes(system, user, *, tier="smart", max_tokens=0, **k):
        seen.append((tier, user))
        return "YES"

    monkeypatch.setattr(llm, "text", yes)
    verdict = asyncio.run(speech_gate.judge("আవిడ లేదు"))
    assert verdict.addressed is True and seen and seen[0][0] == "fast"

    async def no(system, user, *, tier="smart", max_tokens=0, **k):
        return "NO"

    monkeypatch.setattr(llm, "text", no)
    assert asyncio.run(speech_gate.judge("আవిడ లేదు")).addressed is False


def test_a_failing_model_never_opens_the_door(monkeypatch):
    """A model that fails, hangs or rambles must never make Line act. The sentence is kept and shown instead, so the
    person is not left with nothing (that silence was the defect the owner reported)."""
    from app.llm import llm

    async def broken(*a, **k):
        raise RuntimeError("no key")

    monkeypatch.setattr(llm, "text", broken)
    verdict = asyncio.run(speech_gate.judge("আవిడ లేదు", active=False, mid_task=False))
    assert verdict.addressed is False and verdict.offer is True and verdict.by

    async def slow(*a, **k):
        await asyncio.sleep(1)

    monkeypatch.setattr(llm, "text", slow)
    verdict = asyncio.run(speech_gate.judge("আవిడ లేదు", active=False, mid_task=False, budget=0.05))
    assert verdict.addressed is False and verdict.offer is True


def test_judging_is_fast(monkeypatch):
    """The free path costs microseconds: the bar checks every utterance."""
    verdict = asyncio.run(speech_gate.judge("Hey Line, scroll down"))
    assert verdict.addressed and verdict.ms < 50


def test_transcribe_drops_what_was_not_for_line(monkeypatch):
    """voice.transcribe is the door: an ignored sentence comes back empty, with what was heard kept for the bar."""

    monkeypatch.setattr(speech_gate, "recently_used", lambda *a, **k: False)   # another test may have left a session
    monkeypatch.setattr(speech_gate, "task_in_flight", lambda *a, **k: False)

    async def heard(audio, filename, content_type, language=None, use_keyterms=True, correct=None, timeout=45):
        return {"raw_text": "And I will join you", "text": "And I will join you", "language_code": "en-IN"}

    monkeypatch.setattr(voice, "_transcribe", heard)
    out = asyncio.run(voice.transcribe(b"wav", "a.wav", "audio/wav"))
    assert out["text"] == "" and out["heard"] == "And I will join you" and out["addressed"] is False

    assert out["offer"] is False, "clear room talk is shown in the bar, but not offered as a command"

    out = asyncio.run(voice.transcribe(b"wav", "a.wav", "audio/wav", talk_key=True))
    assert out["text"] == "And I will join you" and out["addressed"] is True and "heard" not in out

    async def unknown(audio, filename, content_type, language=None, use_keyterms=True, correct=None, timeout=45):
        return {"raw_text": "అండ్", "text": "అండ్", "language_code": "te-IN"}

    monkeypatch.setattr(voice, "_transcribe", unknown)
    out = asyncio.run(voice.transcribe(b"wav", "a.wav", "audio/wav"))
    assert out["text"] == "" and out["offer"] is True, "a sentence Line cannot read is one click away, not dropped"
