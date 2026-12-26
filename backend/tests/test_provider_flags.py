"""Provider-specific request fields must follow the endpoint, not the provider's name.

`extra_body={"reasoning": {"enabled": False}}` exists because OpenRouter's reasoning models spend their budget thinking
instead of answering. It was sent whenever the provider was called "compat", which is also the name Line gives Google's
OpenAI-compatible endpoint: that one rejects the unknown field with HTTP 400 "Unknown name reasoning", and on 21 Dec that
made every look-and-click answer "I can't see that on your screen."
"""
import pathlib
from types import SimpleNamespace

from app.llm.openai_compat import OpenAICompatible

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai"
OPENROUTER = "https://openrouter.ai/api/v1"


class _FakeClient:
    def __init__(self):
        self.kwargs: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.kwargs.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))])


def _provider(base_url: str) -> tuple[OpenAICompatible, _FakeClient]:
    p = OpenAICompatible("compat", "k", "smart-model", "fast-model", base_url)
    client = _FakeClient()
    p._client = client
    return p, client


def test_no_think_is_only_sent_to_openrouter():
    assert _provider(OPENROUTER)[0].no_think() == {"reasoning": {"enabled": False}}
    assert _provider(GEMINI)[0].no_think() is None
    assert _provider("http://localhost:8000/v1")[0].no_think() is None     # vLLM / LM Studio / llama.cpp
    assert _provider(None)[0].no_think() is None


def test_a_gemini_call_carries_no_reasoning_field():
    """The exact shape screen_click sends: a vision question to the fast model, answered, not thought about."""
    p, client = _provider(GEMINI)

    import asyncio
    asyncio.run(p._complete([{"role": "user", "content": "where?"}], "fast", 1200, False, "off"))
    assert client.kwargs[0]["model"] == "fast-model"
    assert client.kwargs[0]["max_completion_tokens"] == 1200
    assert "extra_body" not in client.kwargs[0]


def test_an_openrouter_call_still_turns_thinking_off():
    p, client = _provider(OPENROUTER)

    import asyncio
    asyncio.run(p._complete([{"role": "user", "content": "where?"}], "fast", 1200, False, "off"))
    assert client.kwargs[0]["extra_body"] == {"reasoning": {"enabled": False}}


def test_only_the_provider_module_names_the_reasoning_field():
    """A fix in one call site and not the others is how this broke: screen_click.py, multi.py and anything added later
    must ask the provider for the field instead of writing it themselves."""
    app = pathlib.Path(__file__).resolve().parent.parent / "app"
    allowed = {"llm/openai_compat.py"}
    offenders = [str(f.relative_to(app)) for f in app.rglob("*.py")
                 if f.relative_to(app).as_posix() not in allowed
                 and '"reasoning": {"enabled"' in f.read_text(encoding="utf-8")]
    assert offenders == []
