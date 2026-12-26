"""Line live voice agent (LiveKit Agents worker, self-hosted LiveKit OSS server).

You talk, it talks back in ~1 s, you can interrupt. It acts through Line's MCP tools (open on laptop with
browser-use, open on phone, search with Tavily, ask memory, run multi-agent tasks) and narrates background tasks
by itself as they progress.

Run (after the backend is up):   .venv/Scripts/python voice_agent.py dev
"""

from __future__ import annotations

import asyncio
import logging
import os
from uuid import uuid4

import httpx
from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import (APIConnectionError, Agent, AgentSession, JobContext, MetricsCollectedEvent, StopResponse,
                           WorkerOptions, cli, metrics, stt, tts)
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
from livekit.agents.llm import mcp
from livekit.plugins import openai as lk_openai   # plugins MUST be imported here (main thread), not inside a call
from livekit.plugins import silero

try:
    from livekit.plugins import aws
except ImportError:      # optional
    aws = None

from app.persona import SPOKEN_STYLE, STT_PROMPT, TOOL_RULES, TTS_STYLE

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
log = logging.getLogger("line.voice")

BACKEND = os.getenv("BACKEND_URL", f"http://127.0.0.1:{os.getenv('PORT', '8080')}").rstrip("/")
TOKEN = os.getenv("APP_TOKEN", "").strip()
HEADERS = {"X-Equal-Token": TOKEN} if TOKEN else {}

from app import lang as _lang  # noqa: E402

INSTRUCTIONS = SPOKEN_STYLE + "\n" + TOOL_RULES + "\n" + _lang.prompt()      # language lock for live calls


def _llm():
    if os.getenv("OPENAI_API_KEY"):
        model = os.getenv("VOICE_LLM_MODEL") or os.getenv("OPENAI_FAST_MODEL") or "gpt-6-luna"
        options = {"reasoning_effort": "none"} if model.startswith(("gpt-5", "gpt-6")) else {}
        return lk_openai.LLM(model=model, **options)
    if os.getenv("COMPAT_API_KEY") and os.getenv("COMPAT_BASE_URL"):
        return lk_openai.LLM(model=os.getenv("COMPAT_FAST_MODEL") or os.getenv("COMPAT_SMART_MODEL"),
                             api_key=os.getenv("COMPAT_API_KEY"), base_url=os.getenv("COMPAT_BASE_URL"))
    return aws.LLM(model=os.getenv("VOICE_BEDROCK_MODEL", "anthropic.claude-haiku-5-5"),
                   region=os.getenv("AWS_REGION", "us-east-1"))


def _stt():
    if _use_sarvam():
        return SarvamSTT()
    # (realtime streaming STT closes immediately on this key/network, so: standard transcription after each turn)
    return lk_openai.STT(model=os.getenv("VOICE_STT_MODEL_OPENAI", os.getenv("OPENAI_STT_MODEL", "gpt-4o-mini-transcribe")),
                         detect_language=True, prompt=STT_PROMPT)


def _use_sarvam() -> bool:
    provider = os.getenv("VOICE_PROVIDER", "openai" if os.getenv("OPENAI_API_KEY") else "sarvam")
    return provider.strip().lower() == "sarvam"


def _tts():
    if _use_sarvam():
        return SarvamTTS()
    model = os.getenv("VOICE_TTS_MODEL_OPENAI", os.getenv("OPENAI_TTS_MODEL", "gpt-4o-mini-tts"))
    style = {"instructions": TTS_STYLE} if model not in {"tts-1", "tts-1-hd"} else {}
    return lk_openai.TTS(model=model, voice=os.getenv("VOICE_OPENAI_VOICE", os.getenv("OPENAI_TTS_VOICE", "nova")), **style)


class SarvamSTT(stt.STT):
    def __init__(self):
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))

    async def _recognize_impl(self, buffer, *, language, conn_options):
        data = rtc.combine_audio_frames(buffer).to_wav_bytes()
        try:
            async with httpx.AsyncClient(timeout=15, headers=HEADERS) as client:
                # A live call is a conversation you started: every word in it is addressed to Line.
                response = await client.post(f"{BACKEND}/api/v1/voice/transcribe", data={"keyterms": "true"},
                                             headers={"x-equal-talk-key": "1"},
                                             files={"audio": ("speech.wav", data, "audio/wav")})
                response.raise_for_status()
                heard = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise APIConnectionError("Sarvam transcription failed") from exc
        return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                               alternatives=[stt.SpeechData(text=heard["text"], language=heard["language_code"])])


class SarvamTTS(tts.TTS):
    def __init__(self):
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=24000, num_channels=1)

    def synthesize(self, text, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):
        return SarvamSpeech(tts=self, input_text=text, conn_options=conn_options)


class SarvamSpeech(tts.ChunkedStream):
    async def _run(self, output_emitter):
        try:
            async with httpx.AsyncClient(timeout=15, headers=HEADERS) as client:
                response = await client.post(f"{BACKEND}/api/v1/voice/speak", json={"text": self.input_text})
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise APIConnectionError("Sarvam synthesis failed") from exc
        output_emitter.initialize(request_id=uuid4().hex, sample_rate=24000, num_channels=1, mime_type="audio/wav")
        output_emitter.push(response.content)
        output_emitter.flush()


class Line(Agent):
    def __init__(self, device: str = "") -> None:
        device = device or "desktop"
        where = {"phone": "The user is talking from their phone.",
                 "desktop": "The user is talking from their PC."}.get(device, "")
        device_headers = {**HEADERS, "X-Equal-Device": device}
        super().__init__(
            instructions=INSTRUCTIONS + ("\n\n" + where if where else ""),
            mcp_servers=[mcp.MCPServerHTTP(url=f"{BACKEND}/mcp/sse", headers=device_headers, timeout=10,
                                           client_session_timeout_seconds=180)],
        )
        self.origin_device = device

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        """Send explicit PC-to-phone commands through the same device gate as typed commands."""
        text = getattr(new_message, "text_content", None) or ""
        if not text or self.origin_device != "desktop":
            return
        try:
            async with httpx.AsyncClient(timeout=3, headers=HEADERS) as c:
                response = await c.post(f"{BACKEND}/api/v1/intent",
                                        json={"text": text, "device": self.origin_device, "fast": True})
                response.raise_for_status()
                u = response.json()
        except (httpx.HTTPError, ValueError):
            return
        if u.get("phone_requested"):
            try:
                async with httpx.AsyncClient(timeout=55, headers={**HEADERS, "X-Equal-Device": self.origin_device,
                                                                 "X-Equal-Surface": "live-call"}) as c:
                    response = await c.post(f"{BACKEND}/api/v1/tasks", json={"instruction": text, "source": "voice"})
                    response.raise_for_status()
                    task = response.json()
                reply = (task.get("result") or {}).get("spoken") or "I’ve started that request, boss."
            except (httpx.HTTPError, ValueError):
                reply = "I couldn't reach the phone controls, boss."
            self.session.say(reply, allow_interruptions=True)
            raise StopResponse()


async def narrate(session: AgentSession, started_at: float) -> None:
    """Speak background-task progress without being asked: approvals needed, and results when done."""
    said: dict[str, str] = {}
    async with httpx.AsyncClient(timeout=10, headers=HEADERS) as client:
        while True:
            await asyncio.sleep(2.0)
            try:
                tasks = (await client.get(f"{BACKEND}/api/v1/tasks?limit=6")).json()
                pending = (await client.get(f"{BACKEND}/api/v1/approvals?status=pending")).json()
            except Exception:
                continue
            for a in pending:
                key = "apr:" + a["id"]
                if key not in said and a.get("created_at", 0) >= started_at:
                    said[key] = "1"
                    ask = "Quick question on your screen: " if a.get("kind") == "clarification" else "I need your OK on screen: "
                    session.say(ask + a.get("title", ""), allow_interruptions=True)
            for t in tasks:
                if t.get("source") != "voice" or t.get("created_at", 0) < started_at:
                    continue
                prev = said.get(t["id"])
                if t["status"] in ("COMPLETED", "FAILED", "CANCELLED") and prev != "done":
                    said[t["id"]] = "done"
                    text = t.get("spoken") or (f"That didn't work: {t.get('error')}" if t.get("error") else "Done.")
                    session.say(text, allow_interruptions=True)


async def log_turn(role: str, text: str, device: str) -> None:
    """Every spoken turn goes into the shared session (phone + laptop are one conversation)."""
    try:
        async with httpx.AsyncClient(timeout=5, headers=HEADERS) as c:
            await c.post(f"{BACKEND}/api/v1/session/turn", json={"role": role, "text": text, "device": device, "meta": {"surface": "voice"}})
    except Exception:
        pass


async def call_state(state: str) -> None:
    """Tell the backend a call started/ended: while live it does no embedding work; after, it consolidates."""
    try:
        async with httpx.AsyncClient(timeout=5, headers=HEADERS) as c:
            await c.post(f"{BACKEND}/api/v1/call/{state}")
    except Exception:
        pass


async def call_heartbeat() -> None:
    while True:
        await asyncio.sleep(300)
        await call_state("start")


async def entrypoint(ctx: JobContext) -> None:
    await ctx.connect()
    participant = await ctx.wait_for_participant()
    await call_state("start")
    beat = asyncio.create_task(call_heartbeat())

    async def _ended() -> None:
        beat.cancel()
        await call_state("end")
    ctx.add_shutdown_callback(_ended)
    device = (participant.attributes or {}).get("device", "")
    session = AgentSession(
        stt=_stt(), llm=_llm(), tts=_tts(),
        vad=silero.VAD.load(),                 # VAD: knows when you start and stop speaking
        allow_interruptions=True,              # barge-in: talk over the agent and it stops
        min_interruption_duration=0.35,        # ignore coughs/clicks shorter than this
        min_endpointing_delay=0.35,            # how long a pause ends your turn (lower = snappier)
        max_endpointing_delay=3.0,
        resume_false_interruption=True,        # if it was just noise, carry on speaking
    )

    @session.on("metrics_collected")
    def _metrics(ev: MetricsCollectedEvent) -> None:      # per-stage latency (end-of-turn, STT, LLM TTFT, TTS TTFB) in the log
        metrics.log_metrics(ev.metrics)

    @session.on("conversation_item_added")
    def _on_item(ev) -> None:
        item = ev.item
        text = getattr(item, "text_content", None) or ""
        role = getattr(item, "role", "")
        if text and role in ("user", "assistant"):
            asyncio.create_task(log_turn(role, text, device if role == "user" else ""))

    await session.start(room=ctx.room, agent=Line(device))
    import time
    task = asyncio.create_task(narrate(session, time.time()))
    ctx.add_shutdown_callback(lambda: task.cancel())


if __name__ == "__main__":
    os.environ.setdefault("LIVEKIT_URL", "ws://127.0.0.1:7880")
    os.environ.setdefault("LIVEKIT_API_KEY", "devkey")
    os.environ.setdefault("LIVEKIT_API_SECRET", "secret")
    # one user on one PC: accept calls even during short CPU spikes (default refuses above 70% load, which made
    # calls silently go unanswered) and keep a single warm helper process instead of four
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, load_threshold=0.95, num_idle_processes=1))
