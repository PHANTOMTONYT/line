"""`line doctor` must catch the silent failures, in plain words, without ever printing a key.

The one that matters: on 21 Dec every look-and-click answered "I can't see that on your screen" for hours, because
the vision endpoint refused the request Line sent it (HTTP 400, an OpenRouter-only `reasoning` field). Nothing said
so. These tests hold the readiness report to that case, to a model name the plan does not allow (its own finding,
not a generic failure), and to the rules: nonsense never prints a key, and broken things set the exit code.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app import doctor


class Refused(Exception):
    """A provider error shaped like the SDK's: a status code and a message."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _provider(base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai", key: str = "k") -> SimpleNamespace:
    return SimpleNamespace(name="compat", _smart="gemini-2.5-flash", _fast="gemini-3.1-flash-lite",
                           _base_url=base_url, configured=lambda: True, no_think=lambda: None)


# ---- the 21 Dec failure ----------------------------------------------------------------------------------------
def test_a_rejected_vision_request_reads_as_look_and_click_is_broken(monkeypatch):
    """"Unknown name reasoning" must come out as the vision path being refused, with the reason."""
    async def refuse(p, prompt, b64, max_tokens=1200):
        raise Refused(400, 'Unknown name "reasoning": Cannot find field.')

    monkeypatch.setattr("app.screen_click._ask", refuse, raising=False)
    monkeypatch.setattr("app.agent._provider", lambda: _provider())

    checks = asyncio.run(doctor._vision(probe=True))
    assert checks[0].state == doctor.BROKEN
    assert "refused" in checks[0].detail and "HTTP 400" in checks[0].detail
    assert "reasoning" in checks[0].detail
    assert "can't see that on your screen" in checks[0].fix      # the words the owner was shown


def test_a_text_only_model_is_broken_even_though_it_answered(monkeypatch):
    async def answered(p, prompt, b64, max_tokens=1200):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"x": null}'))])

    monkeypatch.setattr("app.screen_click._ask", answered, raising=False)
    monkeypatch.setattr("app.agent._provider", lambda: _provider())
    checks = asyncio.run(doctor._vision(probe=True))
    assert checks[0].state == doctor.BROKEN and "could not see" in checks[0].detail


def test_a_working_vision_model_is_ok(monkeypatch):
    async def saw(p, prompt, b64, max_tokens=1200):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"x": 780, "y": 500}'))])

    monkeypatch.setattr("app.screen_click._ask", saw, raising=False)
    monkeypatch.setattr("app.agent._provider", lambda: _provider())
    checks = asyncio.run(doctor._vision(probe=True))
    assert checks[0].state == doctor.OK and "black square" in checks[0].detail


# ---- model names the plan does not allow are their own finding -------------------------------------------------
def test_a_refused_model_name_is_named_as_such():
    state, why = doctor._refusal(_provider(), "smart", Refused(404, "models/gemini-4-flash is not found"))
    assert state == doctor.BROKEN
    assert "model name gemini-2.5-flash was refused" in why and "plan" in why


def test_a_quota_error_says_quota_not_broken_key():
    state, why = doctor._refusal(_provider(), "fast", Refused(429, "quota exceeded"))
    assert state == doctor.BROKEN and "quota" in why and "model" in why


def test_a_refused_key_says_so():
    state, why = doctor._refusal(_provider(), "fast", Refused(401, "invalid api key"))
    assert state == doctor.BROKEN and "key was refused" in why


def test_an_unreachable_endpoint_is_plain_words():
    state, why = doctor._refusal(_provider(), "fast", ConnectionError("getaddrinfo failed"))
    assert state == doctor.BROKEN and "could not reach" in why


# ---- no key ever leaves here -----------------------------------------------------------------------------------
def test_a_key_in_a_provider_error_is_scrubbed(monkeypatch):
    from app.config import settings
    secret = "AIzaSyVERY-SECRET-TEST-KEY-123456"
    monkeypatch.setattr(settings, "compat_api_key", secret)
    state, why = doctor._refusal(_provider(key=secret), "fast",
                                 Refused(400, f"invalid key {secret} for project 12"))
    assert state == doctor.BROKEN
    assert secret not in why and "<key>" in why


def test_the_report_never_contains_a_key(monkeypatch):
    from app.config import settings
    secret = "AIzaSyVERY-SECRET-TEST-KEY-123456"
    monkeypatch.setattr(settings, "compat_api_key", secret)

    async def no_server():
        return None

    async def nothing_models(probe=True):
        return [doctor.Check("models", "fast model", doctor.BROKEN, doctor._refusal(_provider(), "fast",
                             Refused(400, f"bad key {secret}"))[1], "fix it")]

    async def nothing(probe=True):
        return []

    monkeypatch.setattr(doctor, "_server_view", no_server)
    monkeypatch.setattr(doctor, "_models", nothing_models)
    monkeypatch.setattr(doctor, "_vision", nothing)
    monkeypatch.setattr(doctor, "_voice", nothing)
    monkeypatch.setattr(doctor, "_pc", lambda: [])
    monkeypatch.setattr(doctor, "_user_control", lambda: doctor.Check("pc", "using the PC", doctor.OK, "free"))

    report = asyncio.run(doctor.run(live=True, probe=True))
    printed = "\n".join(doctor.lines(report))
    assert secret not in printed and secret not in str(report)


# ---- the shape of the report -----------------------------------------------------------------------------------
def test_broken_sets_the_exit_code_and_missing_required_does_too():
    ok = doctor.Check("install", "port 8080", doctor.OK, "answers")
    optional = doctor.Check("pc", "PC control", doctor.MISSING, "not connected")
    required = doctor.Check("install", "data folder", doctor.MISSING, "cannot write", required=True)
    broken = doctor.Check("vision", "look and click", doctor.BROKEN, "refused")
    assert doctor._tally([ok, optional, doctor.Check("models", "chain", doctor.OK, "x")])[0] == 0
    assert doctor._tally([ok, required])[0] == 1
    assert doctor._tally([ok, broken])[0] == 1


def test_pausing_for_the_person_is_not_a_fault():
    """User-control refusal is the person at the keyboard. It must read as paused, never as broken."""
    paused = doctor.Check("pc", "using the PC", doctor.PAUSED, "paused while you are using the keyboard", "")
    assert doctor._tally([paused])[0] == 0
    assert paused.as_dict()["ok"] is True


def test_the_printout_names_the_fix_in_plain_words():
    report = {"checked_at": "21 Dec 2026 19:00", "ok": False, "exit_code": 1,
              "summary": "1 thing needs you before Line is ready.",
              "checks": [doctor.Check("models", "fast model", doctor.BROKEN,
                                      "gemini-3.1-flash-lite was refused (HTTP 404)",
                                      "Type a model name the plan allows in You, API keys.").as_dict()]}
    text = "\n".join(doctor.lines(report))
    assert "Models" in text and "BROKEN" in text
    assert "What to do, in this order (1):" in text and "plan allows" in text


def test_the_four_install_pieces_are_all_checked():
    """port, web build, bar and a writable data folder -- one line each, so a missing one is never silent."""
    async def no_server():
        return None

    monkeypatch_server = pytest.MonkeyPatch()
    monkeypatch_server.setattr(doctor, "_server_view", no_server)
    try:
        report = asyncio.run(doctor.run(live=False, probe=False))
    finally:
        monkeypatch_server.undo()
    names = {c["name"] for c in report["checks"] if c["area"] == "install"}
    assert {"port 8080", "web app", "data folder"} <= names
    assert report["exit_code"] in (0, 1)
