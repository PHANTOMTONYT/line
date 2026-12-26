"""Language lock: speech recognition that drifts to a look-alike language is re-read in the user's language."""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="line_lang_")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import lang, voice  # noqa: E402
from app.config import settings  # noqa: E402


def test_conform_keeps_allowed_and_fixes_look_alikes():
    settings.voice_languages = ["te-IN", "hi-IN", "en-IN"]
    assert lang.conform("te-IN") == ("te-IN", False)
    assert lang.conform("en-IN") == ("en-IN", False)
    assert lang.conform("ml-IN") == ("te-IN", True)          # Telugu heard as Malayalam
    assert lang.conform("kn-IN") == ("te-IN", True)
    assert lang.conform("mr-IN") == ("hi-IN", True)          # Hindi heard as Marathi
    assert lang.needs_reread("ml-IN", 0.9)
    assert not lang.needs_reread("te-IN", 0.9)
    assert not lang.needs_reread("en-IN", 0.2)
    assert lang.needs_reread("hi-IN", 0.3)                   # a shaky guess for a non-English language is re-read


def _fake(calls, first, second):
    async def fake(audio, filename, content_type, language_code, terms, timeout):
        calls.append(language_code)
        return first if language_code == "unknown" else second
    return fake


def test_drifted_detection_is_reread_with_the_language_pinned(monkeypatch):
    settings.voice_languages = ["te-IN", "hi-IN", "en-IN"]
    monkeypatch.setattr(settings, "voice_provider", "sarvam")
    monkeypatch.setattr(settings, "sarvam_api_key", "test")
    calls = []
    monkeypatch.setattr(voice, "_sarvam_stt", _fake(
        calls,
        {"transcript": "എനിക്ക് റെന്റ് എത്ര", "language_code": "ml-IN", "language_probability": 0.8},
        {"transcript": "naaku rent entha", "language_code": "te-IN", "language_probability": 0.95}))
    out = asyncio.run(voice.transcribe(b"x", "a.wav", "audio/wav", use_keyterms=False, correct=False))
    assert calls == ["unknown", "te-IN"]                      # one pinned re-read, no more
    assert out["language_code"] == "te-IN" and out["language_corrected"] and out["raw_text"] == "naaku rent entha"


def test_good_detection_costs_no_extra_call_and_pinned_language_is_respected(monkeypatch):
    settings.voice_languages = ["te-IN", "hi-IN", "en-IN"]
    monkeypatch.setattr(settings, "voice_provider", "sarvam")
    monkeypatch.setattr(settings, "sarvam_api_key", "test")
    calls = []
    good = {"transcript": "మీ రెంట్ ఎంత", "language_code": "te-IN", "language_probability": 0.97}
    monkeypatch.setattr(voice, "_sarvam_stt", _fake(calls, good, good))
    out = asyncio.run(voice.transcribe(b"x", "a.wav", "audio/wav", use_keyterms=False, correct=False))
    assert calls == ["unknown"] and not out["language_corrected"] and out["language_code"] == "te-IN"
    calls.clear()
    asyncio.run(voice.transcribe(b"x", "a.wav", "audio/wav", language="hi-IN", use_keyterms=False, correct=False))
    assert calls == ["hi-IN"]                                 # an explicit language is never overridden


def test_prompt_names_the_languages():
    settings.voice_languages = ["te-IN", "en-IN"]
    p = lang.prompt()
    assert "Telugu" in p and "English" in p and "Never switch" in p


def test_reply_in_a_lookalike_language_is_rewritten_in_the_users_language(monkeypatch):
    settings.voice_languages = ["te-IN", "hi-IN", "en-IN"]           # an earlier test narrows this; do not depend on it
    seen = []

    async def fake_localize(text, utterance, language):
        seen.append(language)
        return "తెలుగు సమాధానం"
    monkeypatch.setattr(voice, "localize_reply", fake_localize)
    tamil = "இது தமிழ் பதில்"
    assert asyncio.run(voice.keep_language(tamil, "నా మెయిల్స్ చెప్పు")) == "తెలుగు సమాధానం" and seen == ["te-IN"]
    seen.clear()
    assert asyncio.run(voice.keep_language("This is English", "hello")) == "This is English" and not seen     # allowed: untouched
    assert asyncio.run(voice.keep_language("నమస్కారం", "హాయ్")) == "నమస్కారం" and not seen


def test_a_telugu_question_does_not_get_a_hindi_answer(monkeypatch):
    settings.voice_languages = ["te-IN", "hi-IN", "en-IN"]           # an earlier test narrows this; do not depend on it
    seen = []

    async def fake_localize(text, utterance, language):
        seen.append(language)
        return "తెలుగులో సమాధానం"
    monkeypatch.setattr(voice, "localize_reply", fake_localize)
    assert asyncio.run(voice.keep_language("यह हिंदी जवाब है", "నాకు మెయిల్స్ చూపించు")) == "తెలుగులో సమాధానం" and seen == ["te-IN"]
    seen.clear()
    assert asyncio.run(voice.keep_language("This is English", "నాకు మెయిల్స్ చూపించు")) == "This is English"      # English answer: untouched
    assert asyncio.run(voice.keep_language("यह हिंदी जवाब है", "show my mails")) == "यह हिंदी जवाब है" and not seen   # English question: model's choice


def test_hint_list_is_short_and_an_echo_of_it_is_thrown_away():
    terms = ["mails", "Friday", "Raj", "Lasyani", "Harshitha Eddi", "Venkat Laxmi", "Junaid", "Vanitha"]
    echo = "Lasyani, Harshitha Eddi, Venkat Laxmi, Junaid, Vanitha"
    assert voice.echoes_hints(echo, terms)                                           # the hint list read back: discard
    assert not voice.echoes_hints("Hey Friday, message Raj that I will be late", terms)   # real speech with a name: keep
    assert not voice.echoes_hints("open YouTube", terms)
    hints = voice.keyterms()                                                    # since 22 Dec: words, not a list of names
    assert 0 < len(hints) <= 50 and all(len(h) <= 64 for h in hints)             # Sarvam's limits
    assert len({h.lower() for h in hints}) == len(hints)                         # no repeats
    assert {"YouTube", "Gmail", "WhatsApp", "Chrome"} <= set(hints)               # the words that were coming back wrong


def test_silence_is_never_sent_to_the_recognizer_and_invented_text_is_dropped(monkeypatch):
    import io, struct, wave
    def clip(amp, seconds=1.0):
        b = io.BytesIO(); w = wave.open(b, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(struct.pack("<h", amp) * int(16000 * seconds)); w.close(); return b.getvalue()
    secs, loud = voice.wav_stats(clip(0))
    assert secs == 1.0 and loud < voice.MIN_LOUDNESS                              # pure silence
    assert voice.wav_stats(clip(3000))[1] > voice.MIN_LOUDNESS                    # a real signal
    assert voice.wav_stats(b"not a wav") is None
    assert voice.implausible(" ".join(["word"] * 60), 2.0)                        # 60 words from 2 s of audio
    assert not voice.implausible("Hey Friday summarize my last five mails", 3.0)
    called = []

    async def fake_stt(*args, **kwargs):
        called.append(1)
        return {"transcript": "invented text", "language_code": "en-IN"}
    monkeypatch.setattr(voice, "_sarvam_stt", fake_stt)
    monkeypatch.setattr(voice, "configured", lambda: True)
    monkeypatch.setattr(voice.settings, "voice_provider", "sarvam")
    out = asyncio.run(voice.transcribe(clip(0), "s.wav", "audio/wav", use_keyterms=True, correct=False))
    assert out["text"] == "" and not called                                        # silence never reaches the recognizer
    asyncio.run(voice.transcribe(clip(3000), "s.wav", "audio/wav", use_keyterms=True, correct=False))
    assert called                                                                  # real sound does
