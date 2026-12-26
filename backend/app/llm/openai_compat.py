"""OpenAI (GPT) and any OpenAI-compatible endpoint (OpenRouter, Gemini, Sarvam...) as fallback providers."""

from __future__ import annotations

import logging

from openai import AsyncOpenAI, BadRequestError

from ..config import settings
from .base import M, Prompt, Tier, parse_json_model, schema_instruction

log = logging.getLogger("equal.llm.openai")


class OpenAICompatible:
    def __init__(self, name: str, api_key: str, smart: str, fast: str, base_url: str | None = None) -> None:
        self.name = name
        self._api_key = api_key
        self._smart = smart
        self._fast = fast or smart
        self._base_url = base_url or None
        self._client: AsyncOpenAI | None = None
        self._json_mode = True
        self._low_usage = name == "openai" and settings.openai_low_usage

    def configured(self) -> bool:
        return bool(self._api_key and self._smart)

    def no_think(self) -> dict | None:
        """Turn off an OpenRouter reasoning model's thinking, so it answers instead of spending the budget.

        Only OpenRouter understands `reasoning`; every other OpenAI-compatible endpoint rejects the unknown field
        outright (Gemini's OpenAI layer: HTTP 400 `Unknown name "reasoning": Cannot find field`, which killed every
        look-and-click on 21 Dec). So this is gated on the address, never on the provider's name."""
        return {"reasoning": {"enabled": False}} if "openrouter.ai" in (self._base_url or "") else None

    def _get(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = AsyncOpenAI(api_key=self._api_key, base_url=self._base_url, timeout=120,
                                       max_retries=0 if self._low_usage else 2)
        return self._client

    def _messages(self, prompt: Prompt, system_extra: str = "") -> list[dict]:
        user: list[dict] | str
        if prompt.images:
            user = [{"type": "image_url", "image_url": {"url": f"data:{im.media_type};base64,{im.data_b64}"}}
                    for im in prompt.images]
            user.append({"type": "text", "text": prompt.user})
        else:
            user = prompt.user
        system = prompt.system + (("\n\n" + system_extra) if system_extra else "")
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    # reasoning_effort values by model generation; the first one the model accepts is remembered
    _EFFORTS = ("none", "minimal", "low")
    _effort_ok: str | None = None
    _effort_unsupported = False

    async def _complete(self, messages: list[dict], tier: Tier, max_tokens: int, json_mode: bool,
                        reasoning: str | None = None) -> str:
        kwargs: dict = {
            "model": self._smart if tier == "smart" else self._fast,
            "messages": messages,
            "max_completion_tokens": max_tokens,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if reasoning == "off" and self.name == "openai" and not self._effort_unsupported:
            candidates = [self._effort_ok] if self._effort_ok else list(self._EFFORTS)
            for effort in candidates:
                try:
                    resp = await self._get().chat.completions.create(**kwargs, reasoning_effort=effort)
                    self._effort_ok = effort
                    return (resp.choices[0].message.content or "").strip()
                except BadRequestError as e:
                    if "reasoning" not in str(e).lower():
                        raise
            self._effort_unsupported = True      # not a reasoning model: nothing to turn off
        if reasoning == "off" and self.no_think():
            kwargs["extra_body"] = self.no_think()   # OpenRouter only: answer instead of thinking
        resp = await self._get().chat.completions.create(**kwargs)
        return (resp.choices[0].message.content or "").strip()

    async def text(self, prompt: Prompt, tier: Tier) -> str:
        budget = prompt.max_tokens if self._low_usage else max(prompt.max_tokens, 2000)
        return await self._complete(self._messages(prompt), tier, budget, False)

    async def json(self, prompt: Prompt, model: type[M], tier: Tier) -> M:
        messages = self._messages(prompt, schema_instruction(model))
        if self._low_usage:
            raw = await self._complete(messages, tier, prompt.max_tokens, True, prompt.reasoning)
            return parse_json_model(raw, model)
        budget = max(prompt.max_tokens, 6000)
        try:
            raw = await self._complete(messages, tier, budget, self._json_mode, prompt.reasoning)
        except BadRequestError:
            if not self._json_mode:
                raise
            self._json_mode = False  # endpoint doesn't support response_format; rely on the prompt
            raw = await self._complete(messages, tier, budget, False)
        try:
            return parse_json_model(raw, model)
        except Exception as first_error:
            messages += [{"role": "assistant", "content": raw},
                         {"role": "user", "content": f"That JSON was invalid ({first_error}). Reply again with only the corrected JSON object."}]
            raw = await self._complete(messages, tier, budget, self._json_mode)
            return parse_json_model(raw, model)


def openai_provider() -> OpenAICompatible:
    return OpenAICompatible("openai", settings.openai_api_key, settings.openai_smart_model, settings.openai_fast_model)


def compat_provider() -> OpenAICompatible:
    return OpenAICompatible("compat", settings.compat_api_key, settings.compat_smart_model,
                            settings.compat_fast_model, settings.compat_base_url)
