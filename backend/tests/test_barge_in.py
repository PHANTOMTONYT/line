"""Interrupting Line while it speaks: what stops the answer is you, and what comes back afterwards is your words.

The bar, the web app and a live call all end up in one place -- POST /api/v1/voice/transcribe -- so the part that must be
true everywhere lives here. The microphone is open while the speaker is ringing, so a clip recorded over the answer holds
both voices. Two promises are held by these tests:

  * a transcript that is a piece of the sentence it was saying is its own voice, dropped before the gate, with nothing
    offered to the person as if they had said it;
  * "stop talking" is about its voice and never cancels the work that is running.

The stop itself (one audio block, ~30 ms) is client-side and measured in the report: backend/app/static/overlay.html and
web/src/voice.js learn the speaker leak, keep a 0.006-0.017 measured floor and cut in 150 ms into a real voice.
"""

import asyncio
import io
import wave

import pytest

from app import voice

SAID = "I couldn't find the skip button, boss. Could you point it out or let me know if there's anything else?"


def _wav(seconds: float = 1.2, rate: int = 16000, amp: float = 0.2) -> bytes:
    """A loud clip (the recognizer is never asked about silence), only used to have bytes to send."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(int(amp * 32767 * ((i % 40) - 20) / 20).to_bytes(2, "little", signed=True)
                               for i in range(int(rate * seconds))))
    return buf.getvalue()


def _transcript(text: str) -> dict:
    return {"raw_text": text, "text": text, "language_code": "en-IN", "language_probability": 0.9,
            "keyterms_used": 0, "model": "test", "names": []}


@pytest.mark.parametrize("heard", [
    "find the skip button",
    "I couldn't find the skip",
    "could you point it out",
    "skip button boss",
    "button",
])
def test_a_piece_of_what_it_was_saying_is_its_own_voice(heard):
    assert voice.echoes_said(heard, SAID)


@pytest.mark.parametrize("heard", [
    "no, the second one",
    "I meant the third tab",
    "stop talking",
    "close it",
    "yes",
    "no",
    "open youtube",
])
def test_your_own_words_are_not_an_echo(heard):
    assert not voice.echoes_said(heard, SAID)


def test_nothing_to_compare_is_not_an_echo():
    assert not voice.echoes_said("anything at all", "")
    assert not voice.echoes_said("", SAID)


def test_a_clip_recorded_over_its_own_voice_never_becomes_a_request(monkeypatch):
    """Its own sentence comes back through the microphone: no text, nothing in `heard`, and the gate is never asked."""
    from app import speech_gate

    async def fake(*a, **k):
        return _transcript("could you point it out")

    async def boom(*a, **k):
        raise AssertionError("Line's own voice must not reach the speech gate (it would be offered as yours)")

    monkeypatch.setattr(voice, "_transcribe", fake)
    monkeypatch.setattr(speech_gate, "judge", boom)
    out = asyncio.run(voice.transcribe(_wav(), "speech.wav", "audio/wav", echo_of=SAID))
    assert out["text"] == "" and out["heard"] == "" and out["echo"] is True


def test_the_same_clip_without_an_echo_reference_is_still_your_request(monkeypatch):
    """The guard only fires for audio captured over the answer: a plain clip of the same words is kept."""
    from app import speech_gate

    async def fake(*a, **k):
        return _transcript("could you point it out")

    async def pass_it(text, **k):
        return speech_gate.Verdict(True, "a question for Line")

    monkeypatch.setattr(voice, "_transcribe", fake)
    monkeypatch.setattr(speech_gate, "judge", pass_it)
    out = asyncio.run(voice.transcribe(_wav(), "speech.wav", "audio/wav", echo_of=""))
    assert out["text"] == "could you point it out" and not out.get("echo")


def test_the_endpoint_carries_the_echo_reference(monkeypatch):
    """The bar sends what it was saying as a form field; the endpoint must hand it to the one door."""
    from fastapi.testclient import TestClient

    from app.main import app

    seen = {}

    async def fake(audio, filename, content_type, language=None, use_keyterms=True, correct=None, timeout=45,
                   *, talk_key=False, followup=False, echo_of=None):
        seen["echo_of"] = echo_of
        return {"text": "", "heard": "", "echo": True, "raw_text": "could you point it out", "language_code": "en-IN"}

    monkeypatch.setattr(voice, "transcribe", fake)
    with TestClient(app) as c:
        r = c.post("/api/v1/voice/transcribe", files={"audio": ("speech.wav", _wav(), "audio/wav")},
                   data={"echo_of": SAID}, headers={"X-Equal-Surface": "line"})
    assert r.status_code == 200 and r.json()["echo"] is True
    assert seen["echo_of"] == SAID


def test_stop_talking_is_never_a_task_cancel():
    """"Stop talking" asks for silence, not for the running work to be thrown away. "Stop." still does cancel it."""
    from app import intent

    def route(text):
        return asyncio.run(intent.understand(text, "desktop", use_llm=False))["clauses"][0].get("route")

    for text in ("Stop talking.", "Stop talking, I am reading.", "Shut up.", "Be quiet.", "Quiet."):
        assert route(text) != "tool:cancel", text
    for text in ("Stop.", "Stop it.", "Cancel that.", "Enough."):
        assert route(text) == "tool:cancel", text
