"""Equal Companion backend — FastAPI app (PRD 12.3 API contracts + voice, context ingestion and live streams)."""

from __future__ import annotations

import json
import os
import re
import asyncio
import logging
import sys
import threading
from time import perf_counter
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from . import approvals, browser_runtime, browser_use_runner, context_ingest, db, guard, keystore, line, memory, seed, turntime, voice
from .config import REPO_DIR, settings
from .events import bus, task_events
from .llm import llm
from .supervisor import supervisor

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
try:                                                       # the backend log also goes to data/line.log (5 MB x 3), not only the console
    from logging.handlers import RotatingFileHandler
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    _fh = RotatingFileHandler(settings.data_dir / "line.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(_fh)
except OSError:
    pass
log = logging.getLogger("equal")
STATIC = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    guard.check_bind()               # never serve an open port: loopback, or a network bind with a token
    if settings.app_env == "production" and (len(settings.app_token) < 24 or settings.app_token.startswith("replace-with-")):
        raise RuntimeError("A random APP_TOKEN of at least 24 characters is required in production")
    keystore.load()                 # keys pasted on the Setup page win over .env
    if os.getenv("LINE_SERVING") == "1":            # the real server only, never inside tests
        threading.Thread(target=_loop_watchdog, args=(asyncio.get_running_loop(),), daemon=True, name="loop-watchdog").start()
    supervisor.start()
    db.conn()
    if settings.seed_demo and seed.seed():
        log.info("Seeded demo personal context (SEED_DEMO=1)")
    # Work that was running when the last process died: resume what is safe to repeat, honestly close the rest.
    from . import recover
    staging = os.getenv("STAGING_MODE") == "1"
    if not staging:
        recover.interrupted(supervisor.submit)
    db.execute("UPDATE agent_runs SET status = 'CANCELLED' WHERE status NOT IN ('COMPLETED','FAILED','CANCELLED','SKIPPED')")
    db.execute("UPDATE approvals SET status = 'expired' WHERE status = 'pending'")
    # pre-warm the name/number understanding and FTS index so the first voice query is instant
    try:
        memory.search("warm up bill rent", 1)
    except Exception:
        log.exception("memory warm-up failed")
    from . import consolidate, embeddings
    embeddings.load_async()     # multilingual vectors load in the background; recall is BM25 until ready
    consolidate.init()
    log.info("LLM providers active: %s | browser: %s | voice: %s", llm.active() or "NONE", settings.browser_mode,
             settings.voice_provider if voice.configured() else "device-only")
    from . import mem0_bridge
    from . import agent
    from . import maintenance as db_maintenance
    from . import schedules
    schedules.init()
    if not staging:
        from . import mcp_hub
        from . import app_launch
        if not mcp_hub._under_tests():
            app_launch.warm()    # list installed Windows apps once, so "open Premiere Pro" is instant
        mcp_hub.start()          # PC control (Windows-MCP) and any MCP servers in mcp_servers.json, in the background
        if not mcp_hub._under_tests() and line.available() and line.visible() and not line.running():
            try:
                line.set_visible(True)   # open Line bar in the top-right corner with the app (unless the user switched it off)
            except OSError:
                log.warning("Line bar could not start")
    maintenance = [] if staging else [asyncio.create_task(consolidate.scheduler()),   # consolidates quiet conversations
                   asyncio.create_task(db_maintenance.loop())]     # keeps the database tidy (retention rules)
    if not staging:
        maintenance.append(asyncio.create_task(schedules.loop(_scheduled_run)))     # reminders and timed tasks
    if agent.available():
        maintenance.append(asyncio.create_task(agent.warmup()))     # first request must not pay the cold-start cost
    if mem0_bridge.configured():
        maintenance.append(asyncio.create_task(mem0_bridge.sync()))
    if settings.app_env == "production" and settings.browser_headless:
        maintenance.append(asyncio.create_task(browser_use_runner.warmup()))
    try:
        yield
    finally:
        for task in maintenance:
            task.cancel()
        await asyncio.gather(*maintenance, return_exceptions=True)
        await supervisor.shutdown()
        await voice.close()
        await browser_use_runner.shutdown()
        await browser_runtime.shutdown()


app = FastAPI(title="Line", version="1.0", lifespan=lifespan)
# The app, the bar and the phone all load from this same server, so the browser needs no cross-origin grant beyond
# Line's own addresses. A wildcard here let any website the owner visits read this API's answers back.
app.add_middleware(CORSMiddleware, allow_origins=guard.cors_origins(), allow_methods=["*"], allow_headers=["*"])

try:  # MCP tools (FastMCP) in-process, so they share memory, the supervisor and the phone bridge
    from .mcp_tools import mcp as _mcp
    app.mount("/mcp", _mcp.sse_app())
except Exception as _e:  # backend still works without MCP
    logging.getLogger("equal").warning("MCP tools not mounted: %s", _e)


@app.middleware("http")
async def require_mcp_token(request: Request, call_next):
    if request.url.path == "/mcp" or request.url.path.startswith("/mcp/"):
        if not guard.origin_allowed(request):
            return Response(status_code=403)
        if settings.app_token and not guard.same_token(request.headers.get("x-equal-token")):
            return Response(status_code=401)
        from . import devices
        with devices.request_device(request.headers.get("x-equal-device", "")):
            return await call_next(request)
    return await call_next(request)


def auth(request: Request) -> None:
    """The gate every API route depends on.

    Order matters: a foreign web page is refused first (guard.check_origin), so a localhost scan from a malicious page
    gets nothing even when no token is configured; then the token, compared in constant time. An empty token still
    means "open", but only because guard.check_bind refuses to start a network bind without one (loopback only)."""
    guard.check_origin(request)
    if not settings.app_token:
        return
    token = request.headers.get("x-equal-token") or request.query_params.get("token")
    if not guard.same_token(token):
        raise HTTPException(401, "invalid or missing device token")
    from . import clients
    clients.touch(request)                      # remember which device used the token (see the You page)


API = "/api/v1"


# ---- health / config ------------------------------------------------------------
@app.get("/health")
def health():
    return {"ok": True, "llm": llm.active(), "browser_mode": settings.browser_mode,
            "voice": voice.configured(), "telephony": settings.telephony_enabled}


@app.get(f"{API}/doctor", dependencies=[Depends(auth)])
async def doctor(probe: bool = Query(True)):
    """What Line is missing right now, in plain words (the same report as `python -m app.doctor`).

    `probe=0` answers from what the running server already knows (the bar's heartbeat, PC control's state) without
    calling any provider, so the command line tool can ask it and then run its own probes."""
    from . import doctor as _doctor
    return await _doctor.run(live=True, probe=probe)


@app.get(f"{API}/config", dependencies=[Depends(auth)])
def config():
    return {"llm_providers": llm.active(), "browser_mode": settings.browser_mode, "voice_stt": voice.configured(),
            "voice_tts": voice.configured(), "voice_live": settings.voice_live_enabled,
            "voice_provider": settings.voice_provider, "telephony": settings.telephony_enabled,
            "profile": db.get_profile()}


def line_local(request: Request) -> bool:
    loopback = {"localhost", "127.0.0.1", "::1"}
    return bool(request.client and request.client.host in loopback and request.url.hostname in loopback)


def line_remote() -> bool:
    return settings.line_remote_enabled and bool(settings.app_token)


class LineVisibility(BaseModel):
    visible: bool | None = None
    style: str | None = None        # "bar" or "round"


@app.get(f"{API}/line", dependencies=[Depends(auth)])
def line_state(request: Request):
    from . import embeddings
    available = (line_local(request) and line.available()) or line_remote()
    # `visible` is the user's choice (what the switch shows); `running` says whether the bar process is checking in.
    # Reporting running-and-visible here made the switch flip to "Web app" during a restart while the bar stayed up.
    return {"available": available, "visible": available and line.visible(), "running": line.running(),
            "style": line.style(), "locked": embeddings.live()}          # a voice call is in progress: don't move it between surfaces


@app.post(f"{API}/line/heartbeat", dependencies=[Depends(auth)])
async def line_heartbeat(request: Request):
    if not (line_local(request) or line_remote()):
        raise HTTPException(403, "Line bar runs on this computer.")
    return {"visible": line.heartbeat(), "style": line.style(), "commands": line.take_commands()}


@app.put(f"{API}/line", dependencies=[Depends(auth)])
async def line_visibility(request: Request, body: LineVisibility):
    origin = request.headers.get("origin")
    local = line_local(request) and line.available()
    allowed_origins = {str(request.base_url).rstrip("/"), settings.public_base_url.rstrip("/")} - {""}
    if not (local or line_remote()) or (origin and origin not in allowed_origins):
        raise HTTPException(403, "Line bar must be controlled from your Line app.")
    if body.style is not None:
        line.set_style(body.style)
        bus.publish("line.style", {"style": line.style()}, actor="desktop")
        if body.visible is None:
            return {"available": True, "visible": line.visible(), "style": line.style()}
    if body.visible is None:
        raise HTTPException(422, "Send visible or style.")
    if body.visible and not local and not line.running():
        raise HTTPException(409, "Start Line bar on your Windows desktop and connect it to this server.")
    from . import embeddings
    if embeddings.live():
        raise HTTPException(409, "A call is in progress. Finish it before switching.")
    try:
        line.set_visible(body.visible, launch_local=local)
    except OSError as exc:
        raise HTTPException(503, "Line bar couldn't start.") from exc
    bus.publish("line.visibility", {"visible": body.visible}, actor="desktop")
    return {"available": True, "visible": body.visible, "style": line.style()}


@app.post(f"{API}/line/quit", dependencies=[Depends(auth)])
def line_quit(request: Request, by: str = ""):
    """Quit Line: nothing it started keeps running - the bar, this server, PC control and the voice agent.

    A graceful request first, so this server finishes what it is serving and closes voice, agents and MCP the tidy way;
    a forced stop is only the timeout fallback. `by=bar` means the bar is running that stop and will end this process
    itself, so the fallback waits longer; anything else (the web app) leaves this server to finish the job."""
    if not (line_local(request) or line_remote()):
        raise HTTPException(403, "Line bar runs on this computer.")
    said = line.request_quit("Closing Line.")
    from_bar = by == "bar"
    line.stop_serving(force_after=line.SERVER_FORCE_BAR if from_bar else line.SERVER_FORCE)
    log.info("QUIT asked by %s: stopping the server and everything Line started", "the bar" if from_bar else by or "the app")
    return {"quitting": True, "said": said}


@app.get(f"{API}/agents/load", dependencies=[Depends(auth)])
def agents_load():
    """Agents working now (out of the limit) and memory: shown under the Line bar."""
    return {**supervisor.load(), **_memory()}


def _memory() -> dict:
    if sys.platform != "win32":
        return {}
    import ctypes
    from ctypes import wintypes

    class PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + \
                   [(n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                   "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                   "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

    class MS(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD)] + \
                   [(n, ctypes.c_ulonglong) for n in ("ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                                                      "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")]
    pmc = PMC(); pmc.cb = ctypes.sizeof(PMC)
    ctypes.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(-1), ctypes.byref(pmc), pmc.cb)   # -1: this process
    ms = MS(); ms.dwLength = ctypes.sizeof(MS)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
    mb = 1024 * 1024
    return {"server_mb": round(pmc.WorkingSetSize / mb), "ram_used_pct": ms.dwMemoryLoad,
            "ram_free_mb": round(ms.ullAvailPhys / mb), "ram_total_mb": round(ms.ullTotalPhys / mb)}


# ---- tasks -----------------------------------------------------------------------
class TaskIn(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)
    source: str = "text"            # text | voice | share
    language: str | None = None     # from STT, if known
    attachments: list[dict] = []    # [{"kind": "text"|"url", "text": "..."}] — treated as data


def task_detail(task_id: str) -> dict:
    task = db.get("tasks", "id", task_id)
    if not task:
        raise HTTPException(404, "task not found")
    task["agents"] = db.query("SELECT * FROM agent_runs WHERE task_id = ? ORDER BY created_at", [task_id])
    task["approvals"] = db.query("SELECT * FROM approvals WHERE task_id = ? ORDER BY created_at", [task_id])
    from .agents.base import artifact_url
    task["artifacts"] = [dict(a, url=artifact_url(a)) for a in
                         db.query("SELECT * FROM artifacts WHERE task_id = ? ORDER BY created_at", [task_id])]
    return task


@app.post(f"{API}/tasks", dependencies=[Depends(auth)], status_code=201)
async def create_task(body: TaskIn, request: Request):
    device = request.headers.get("x-equal-device") or ("phone" if "native=1" in (request.headers.get("referer") or "") else "")
    surface = request.headers.get("x-equal-surface") or ("phone" if device == "phone" else "web")
    started = perf_counter()
    turn = turntime.start(surface, body.source)
    turn.note(capture_ms=_capture_ms(request))
    speech = turntime.begin_speech(None)
    if (clip := turntime.take_transcription(None)):
        turn.ms.update({k: v for k, v in clip.items() if k in ("stt", "audio_ms")})
        turn.note(stt_model=clip.get("stt_model") or None)
    try:
        task = await _run_task(body, device, surface)
    finally:
        turntime.end_speech(None)
    bus.publish("turn.timing", {"surface": surface, "status": task["status"],
                                "ms": round((perf_counter() - started) * 1000)},
                task_id=task["id"], session_id=task["session_id"], actor="api")
    stages = turn.summary()
    stages["status"] = task["status"]
    result = task.get("result") or {}
    stages["spoken_chars"] = len(result.get("spoken") or "")
    stages["audio_s"] = result.get("audio_s") or 0
    bus.publish("voice.timing", stages, task_id=task["id"], session_id=task["session_id"], actor="api")
    log.info("  TURN  " + _stage_line(stages))
    return task


def _capture_ms(request: Request) -> int | None:
    """How long the client's microphone took to hear and close the sentence. The client knows; the server can only be told."""
    try:
        return int(request.headers.get("x-equal-capture-ms") or 0) or None
    except ValueError:
        return None


_STAGE_ORDER = ("capture_ms", "audio_ms", "stt", "routing", "model", "ttft", "tools", "answer", "tts", "first_audio", "total")


def _stage_line(stages: dict) -> str:
    """One line per request in line.log: every stage of the round trip, in the order it happens."""
    parts = [f"{k.removesuffix('_ms') if k.endswith('_ms') and k != 'ttft' else k}={int(stages[k])}ms"
             for k in _STAGE_ORDER if stages.get(k)]
    if stages.get("answered_by"):
        parts.append(f"answered_by={stages['answered_by']}")
    if stages.get("spoken_chars"):
        parts.append(f"spoken={stages['spoken_chars']}ch"
                     + (f"/{stages['audio_s']}s" if stages.get("audio_s") else ""))
    return " ".join(parts)


async def _run_task(body: TaskIn, device: str, surface: str):
    from . import devices, sessions
    device = device or "desktop"
    language = body.language
    if body.source == "voice" and (not language or language in {"auto", "unknown"}):
        language = voice.transcript_language(body.instruction)
    if device:
        devices.set_active(device)
        devices.seen(device)
    # The LiveKit worker records its spoken conversation, including replies sent through this endpoint.
    if surface == "live-call":
        session_id = sessions.current_id()
    else:
        user_turn = sessions.add_turn("user", body.instruction, device, {"surface": surface, "source": body.source})
        session_id = user_turn["session_id"]
    if body.attachments:   # shared content always goes through the planner
        return supervisor.submit(body.instruction, source=body.source, language=language,
                                 attachments=body.attachments, origin_device=device or None,
                                 session_id=session_id, record_reply=True)
    from . import router
    with turntime.span("routing"):
        out = await router.handle(body.instruction, device=device, source=body.source, language=language,
                                  session_id=session_id, desktop_links_on_client=device == "desktop" and surface == "line")
    if (agent_out := out.get("agent")) and isinstance(agent_out, dict):
        turntime.note(answered_by=agent_out.get("timing", {}).get("answered_by") or "model",
                      steps=agent_out.get("steps"), halted=agent_out.get("halted") or None)
    links = {"desktop_urls": out["desktop_urls"]} if out["desktop_urls"] else {}
    if out["plan_task"]:
        return {**out["plan_task"], **links}
    reply = out["reply"]
    demo = (out.get("understood") or {}).get("tier") == "demo"     # filming shortcuts: their Telugu lines are fixed
    if not demo:
        reply = await voice.keep_language(reply, body.instruction)   # never answer in a language the user does not speak
    if body.source == "voice" and not demo and (out.get("agent") is None or language == "en-IN"):
        reply = await voice.localize_reply(reply, body.instruction, language)
    task = router.record_quick_task(body.instruction, reply, out["understood"], device,
                                    session_id=session_id, language=language, source=body.source,
                                    speech=(out.get("agent") or {}).get("speech") if isinstance(out.get("agent"), dict) else None)
    if surface != "live-call":
        sessions.add_turn("assistant", reply, device, {"task_id": task["id"], "surface": surface}, session_id=session_id)
    return {**task, **links}


class IntentIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    device: str = ""
    fast: bool = False          # rules only (no model call): used as a hint on the live-voice hot path


@app.post(f"{API}/intent", dependencies=[Depends(auth)])
async def detect_intent(body: IntentIn):
    """Intent layer only (no action): clauses, intents, routes, device, slots, people, money/dates."""
    from . import devices, intent
    return await intent.understand(body.text, body.device or devices.active(), use_llm=not body.fast)


@app.get(f"{API}/tasks", dependencies=[Depends(auth)])
def list_tasks(limit: int = 30, current_session: bool = False):
    conditions, args = "", []
    if current_session:
        from . import sessions
        session = sessions.current(create=False)
        if not session or db.now() - session["last_active"] >= sessions.IDLE_ROLLOVER_S:
            return []
        conditions = "WHERE session_id = ? AND source != 'system' "
        args = [session["id"]]
    return db.query("SELECT id, instruction, language, source, origin_device, status, error, created_at, updated_at, "
                    f"json_extract(result, '$.spoken') AS spoken FROM tasks {conditions}ORDER BY created_at DESC LIMIT ?",
                    [*args, limit])


@app.get(f"{API}/tasks/{{task_id}}", dependencies=[Depends(auth)])
def get_task(task_id: str):
    return task_detail(task_id)


@app.post(f"{API}/tasks/{{task_id}}/cancel", dependencies=[Depends(auth)])
def cancel_task(task_id: str):
    if not db.get("tasks", "id", task_id):
        raise HTTPException(404, "task not found")
    return {"cancelled": supervisor.cancel(task_id)}


@app.get(f"{API}/tasks/{{task_id}}/events", dependencies=[Depends(auth)])
def get_events(task_id: str, after: int = 0):
    return task_events(task_id, after)


# ---- agents ---------------------------------------------------------------------
@app.get(f"{API}/agents", dependencies=[Depends(auth)])
def list_agents(active: bool = True):
    if active:
        return db.query("SELECT * FROM agent_runs WHERE status IN ('QUEUED','RUNNING','WAITING') ORDER BY created_at")
    return db.query("SELECT * FROM agent_runs ORDER BY created_at DESC LIMIT 100")


@app.get(f"{API}/agents/{{agent_id}}", dependencies=[Depends(auth)])
def get_agent(agent_id: str):
    run = db.get("agent_runs", "id", agent_id)
    if not run:
        raise HTTPException(404, "agent not found")
    run["events"] = db.query("SELECT * FROM events WHERE agent_id = ? ORDER BY seq", [agent_id])
    return run


# ---- approvals --------------------------------------------------------------------
class DecisionIn(BaseModel):
    approved: bool
    choice: str | None = None       # for clarifications
    payload: dict | None = None     # user-edited payload (e.g. message text)
    note: str | None = None


@app.get(f"{API}/approvals", dependencies=[Depends(auth)])
def list_approvals(status: str = "pending"):
    return db.query("SELECT * FROM approvals WHERE status = ? ORDER BY created_at DESC", [status])


@app.post(f"{API}/approvals/{{approval_id}}/decision", dependencies=[Depends(auth)])
def decide(approval_id: str, body: DecisionIn):
    try:
        return approvals.decide(approval_id, body.approved, body.choice, body.payload, body.note)
    except KeyError:
        raise HTTPException(404, "approval not found")
    except ValueError as e:
        raise HTTPException(409, str(e))


# ---- memory ----------------------------------------------------------------------
class MemoryIn(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    category: str = "semantic"
    entity_id: str | None = None


class MemoryEdit(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


class EntityIn(BaseModel):
    type: str = "person"
    canonical_name: str
    aliases: list[str] = []
    identifiers: dict = {}
    relationship: str = ""
    notes: str = ""


@app.get(f"{API}/memory/search", dependencies=[Depends(auth)])
def memory_search(q: str, limit: int = 10):
    results, ms = memory.search(q, limit, include_sensitive=True, with_timing=True)
    return {"results": results, "recall_ms": ms}


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    language: str = "en-IN"


@app.post(f"{API}/memory/ask", dependencies=[Depends(auth)])
async def memory_ask(body: AskIn):
    from . import memory_ask as ma
    return await ma.ask(body.question, body.language)


@app.get(f"{API}/memory/attention", dependencies=[Depends(auth)])
def memory_attention(days: int = 7):
    return memory.attention(days)


@app.get(f"{API}/memory/timeline", dependencies=[Depends(auth)])
def memory_timeline(limit: int = 100, skip_calendar: bool = False):
    """Newest first. skip_calendar=true leaves out the calendar events (hundreds of future entries would otherwise fill the list)."""
    rows = memory.timeline(max(limit, 1000) if skip_calendar else limit)
    if skip_calendar:
        rows = [r for r in rows if r.get("category") != "calendar"][:limit]
    return rows


@app.get(f"{API}/memory/{{memory_id}}/history", dependencies=[Depends(auth)])
def memory_history(memory_id: str):
    return memory.history(memory_id)


@app.get(f"{API}/memory", dependencies=[Depends(auth)])
def memory_list(status: str = "active", category: str | None = None):
    return {"profile": db.get_profile(), "memories": memory.list_memories(status, category),
            "proposals": memory.list_memories("proposed"), "entities": memory.list_entities()}


@app.post(f"{API}/memory", dependencies=[Depends(auth)], status_code=201)
def memory_add(body: MemoryIn):
    m = memory.add_memory(body.content, category=body.category, entity_id=body.entity_id, source="user")
    bus.publish("memory.added", m, actor="user")
    return m


@app.post(f"{API}/memory/proposals", dependencies=[Depends(auth)], status_code=201)
def memory_propose(body: MemoryIn):
    m = memory.propose_memory(body.content, source="user", category=body.category, entity_id=body.entity_id)
    bus.publish("memory.proposed", m, actor="user")
    return m


@app.post(f"{API}/memory/{{memory_id}}/confirm", dependencies=[Depends(auth)])
def memory_confirm(memory_id: str):
    m = memory.set_memory_status(memory_id, "active")
    if not m:
        raise HTTPException(404, "memory not found")
    for old in (m.get("meta") or {}).get("conflicts_with", []):  # user confirmed the newer fact
        memory.set_memory_status(old, "rejected")
    bus.publish("memory.confirmed", {"id": memory_id}, actor="user")
    return m


@app.post(f"{API}/memory/{{memory_id}}/reject", dependencies=[Depends(auth)])
def memory_reject(memory_id: str):
    m = memory.set_memory_status(memory_id, "rejected")
    if not m:
        raise HTTPException(404, "memory not found")
    return m


@app.put(f"{API}/memory/{{memory_id}}", dependencies=[Depends(auth)])
def memory_edit(memory_id: str, body: MemoryEdit):
    m = memory.edit_memory(memory_id, body.content)
    if not m:
        raise HTTPException(404, "memory not found")
    return m


@app.delete(f"{API}/memory/{{memory_id}}", dependencies=[Depends(auth)])
def memory_delete(memory_id: str):
    return {"deleted": db.delete("memories", "id", memory_id)}


@app.get(f"{API}/entities", dependencies=[Depends(auth)])
def entities(type: str | None = None):
    return memory.list_entities(type)


@app.post(f"{API}/entities", dependencies=[Depends(auth)], status_code=201)
def entity_add(body: EntityIn):
    return memory.upsert_entity(source="user", **body.model_dump())


@app.delete(f"{API}/entities/{{entity_id}}", dependencies=[Depends(auth)])
def entity_delete(entity_id: str):
    return {"deleted": db.delete("entities", "id", entity_id)}


# ---- personal context ingestion (from the phone) ----------------------------------
class IngestIn(BaseModel):
    contacts: list[dict] = []
    sms: list[dict] = []
    calls: list[dict] = []
    notifications: list[dict] = []
    calendar: list[dict] = []


class ShareIn(BaseModel):
    text: str = ""
    image_b64: str | None = None
    mime: str | None = None
    run_task: bool = False          # also start a task about the shared content
    instruction: str | None = None


@app.post(f"{API}/context/ingest", dependencies=[Depends(auth)])
async def ingest(body: IngestIn):
    # Database work runs in a worker thread so a big phone sync never blocks the
    # main loop (it froze the server three times on 16 Dec).
    t0 = perf_counter()
    out = {"contacts": await asyncio.to_thread(context_ingest.ingest_contacts, body.contacts),
           "calls": ((await asyncio.to_thread(context_ingest.ingest_calls, body.calls)) if settings.context_sync_calls
                     else ({"skipped": "call log sync is off"} if body.calls else 0)),
           "notifications": await asyncio.to_thread(context_ingest.ingest_notifications, body.notifications),
           "calendar": await asyncio.to_thread(context_ingest.ingest_calendar, body.calendar),
           "sms": (await context_ingest.ingest_sms(body.sms) if settings.context_sync_sms
                   else {"received": len(body.sms or []), "skipped": "SMS sync is off"})}
    log.info("PHONE SYNC %.2f s | contacts=%d calls=%d notifications=%d calendar=%d",
             perf_counter() - t0, len(body.contacts or []), len(body.calls or []),
             len(body.notifications or []), len(body.calendar or []))
    bus.publish("context.ingested", out, actor="phone")
    return out


@app.post(f"{API}/context/share", dependencies=[Depends(auth)])
async def share(body: ShareIn):
    out = await context_ingest.ingest_share(body.model_dump())
    if body.run_task:
        text = "\n".join(out.get("facts") or [body.text])
        task = supervisor.submit(body.instruction or "Look at what I just shared and help me act on it.", source="share",
                                 attachments=[{"kind": "share", "text": text}])
        out["task_id"] = task["id"]
    return out


# ---- voice ------------------------------------------------------------------------
class SpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=2500)
    language: str | None = None


@app.post(f"{API}/voice/transcribe", dependencies=[Depends(auth)])
async def transcribe(request: Request, audio: UploadFile = File(...), language: str | None = Form(None),
                     keyterms: bool | None = Form(None), echo_of: str | None = Form(None)):
    if request.headers.get("x-equal-surface") == "web" and request.headers.get("x-equal-mic") != "2":
        # An old web page left open (it predates the wake word, the auto-off and the bar taking over the mic): its open
        # microphone must not keep sending audio. Refuse it, with a message that says why.
        raise HTTPException(409, "This page is out of date and its microphone is being ignored. Reload it (Ctrl+Shift+R).")
    data = await audio.read()
    if not data:
        raise HTTPException(400, "empty audio")
    from . import sessions
    session_id = sessions.current_id()
    started = perf_counter()
    trace = {"stage": "Transcription", "provider": settings.voice_provider,
             "surface": request.headers.get("x-equal-surface", ""), "ok": False}
    try:
        timeout = 10 if request.headers.get("x-equal-surface") == "line" else 45
        if keyterms is None:
            # On by default since 22 Dec, with a list of words rather than of names: the 18 Dec failure (with hints,
            # "a bit" became "Sabitha" and "art of" became "Haritha") was a list of contact names, and the bar was then
            # left with no hints at all -- which is why "YouTube" arrived as "the tube". vocab.py keeps the hints to
            # app names, sites, command words and the owner's own names; a recogniser that knows the word does not
            # have to be corrected afterwards.
            keyterms = True
        result = await voice.transcribe(data, audio.filename or "audio.wav", audio.content_type or "audio/wav",
                                        language, use_keyterms=keyterms, timeout=timeout,
                                        talk_key=request.headers.get("x-equal-talk-key") == "1",
                                        followup=request.headers.get("x-equal-followup") == "1",
                                        echo_of=echo_of)
        trace.update(model=result.get("model"), language=result.get("language_code"), ok=True)
        return result
    except voice.VoiceUnavailable as e:
        raise HTTPException(503, str(e))
    finally:
        ms = round((perf_counter() - started) * 1000)
        audio_ms = round((voice.wav_stats(data) or (0.0, 0.0))[0] * 1000)
        turntime.note_transcription(session_id, ms, audio_ms, chars=len((locals().get("result") or {}).get("text") or ""),
                                    model=str(trace.get("model") or ""))
        bus.publish("voice.timing", {**trace, "ms": ms, "audio_ms": audio_ms, "chars": trace.get("chars") or 0},
                    actor="voice", session_id=session_id)


@app.post(f"{API}/voice/speak", dependencies=[Depends(auth)])
async def speak(body: SpeakIn, request: Request):
    started = perf_counter()
    ok = False
    try:
        timeout = 30
        wav = await voice.speak(body.text, body.language, timeout=timeout)
        ok = True
    except voice.VoiceUnavailable as e:
        raise HTTPException(503, str(e))
    finally:
        model = settings.sarvam_tts_model if settings.voice_provider == "sarvam" else settings.openai_tts_model
        audio_s = (voice.wav_stats(wav) or (0.0, 0.0))[0] if ok else 0
        bus.publish("voice.timing", {"stage": "Speech synthesis", "provider": settings.voice_provider,
                                    "surface": request.headers.get("x-equal-surface", ""),
                                    "model": model, "language": body.language, "ok": ok, "chars": len(body.text),
                                    "audio_s": round(audio_s, 2),
                                    "ms": round((perf_counter() - started) * 1000)}, actor="voice")
    return Response(wav, media_type="audio/wav")


@app.get(f"{API}/voice/live", dependencies=[Depends(auth)])
async def voice_live():
    """The sentences of the answer that already exist, for a client that speaks while the turn is still running.

    The reply to POST /api/v1/tasks only arrives at the end, so a spoken turn used to be silent until every model and tool
    call had finished. Sentences that are finished and backed by the turn's own tool results appear here first; the client
    speaks them and speaks only the rest of the final reply. Empty outside a turn."""
    from . import sessions
    return turntime.partial_speech(None)


@app.get(f"{API}/voice/token", dependencies=[Depends(auth)])
def voice_token(request: Request, device: str = "desktop"):
    """A fresh LiveKit room + token per call; the voice agent worker joins new rooms automatically. The caller's
    device (phone / desktop) travels as a participant attribute so the agent knows where the user is."""
    if not settings.voice_live_enabled:
        raise HTTPException(503, "Live calls are disabled. Use push-to-talk.")
    from livekit import api as lk_api
    from . import devices
    devices.hello(device, {"name": device})
    devices.set_active(device)
    room = f"line-{db.new_id('call')}"
    token = (lk_api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
             .with_identity(db.new_id("user")).with_name("You").with_attributes({"device": device})
             .with_grants(lk_api.VideoGrants(room_join=True, room=room)).to_jwt())
    url = settings.livekit_public_url
    if not url:  # same host the page came from, LiveKit port
        host = request.url.hostname or "127.0.0.1"
        url = f"ws://{host}:7880" if host not in ("localhost", "127.0.0.1") else settings.livekit_url
    return {"url": url, "token": token, "room": room}


# ---- live stream ----------------------------------------------------------------------
@app.websocket(f"{API}/stream")
async def stream(ws: WebSocket, token: str | None = Query(None), task_id: str | None = Query(None),
                 after: int = Query(0)):
    # A WebSocket is not covered by CORS: any page the owner visits could open this one and read every event
    # (spoken answers, tool arguments, memory) unless the Origin is checked here.
    if not guard.origin_allowed(ws):
        await ws.close(code=4403)
        return
    if settings.app_token and not guard.same_token(token):
        await ws.close(code=4401)
        return
    await ws.accept()
    channel = task_id or "*"
    q = bus.subscribe(channel)
    try:
        if task_id:  # replay history so a reconnecting phone catches up
            for e in task_events(task_id, after):
                await ws.send_json(e)
        while True:
            try:
                event = await asyncio.wait_for(q.get(), timeout=20)
                await ws.send_json(event)
            except asyncio.TimeoutError:
                await ws.send_json({"type": "ping", "ts": db.now()})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        bus.unsubscribe(q, channel)


@app.websocket(f"{API}/tasks/{{task_id}}/stream")
async def task_stream(ws: WebSocket, task_id: str, token: str | None = Query(None), after: int = Query(0)):
    await stream(ws, token=token, task_id=task_id, after=after)


# ---- the user's phone (accessibility "hands") -----------------------------------------
class PhoneHello(BaseModel):
    model: str = ""
    android: str = ""
    hands: bool = False
    screen_on: bool = True


class PhoneResult(BaseModel):
    cmd_id: str
    ok: bool
    data: dict | None = None
    error: str | None = None


@app.post(f"{API}/phone/hello", dependencies=[Depends(auth)])
async def phone_hello(body: PhoneHello):
    from . import devices, phone
    devices.hello("phone", body.model_dump())
    return phone.hello(body.model_dump())


# ---- devices, shared session, trace ---------------------------------------------------------------
class DeviceHello(BaseModel):
    device: str = "desktop"
    name: str = ""
    active: bool = False            # the user is interacting with this device right now


class TurnIn(BaseModel):
    role: str
    text: str
    device: str = ""
    meta: dict = {}


@app.post(f"{API}/devices/hello", dependencies=[Depends(auth)])
def device_hello(body: DeviceHello):
    from . import devices
    st = devices.hello(body.device, {"name": body.name or body.device})
    if body.active:
        devices.set_active(body.device)
    return st


# ---- knowledge: commitments, user model, relations, context preview --------------------------------------------
class CommitmentIn(BaseModel):
    title: str
    detail: str = ""
    device: str | None = None
    importance: int = 3
    effort: int = 2
    person: str | None = None
    due_at: float | None = None


@app.get(f"{API}/knowledge/pending", dependencies=[Depends(auth)])
def knowledge_pending(device: str | None = None):
    """Open commitments ranked by the user's own priorities, with the reasons for each rank."""
    from . import knowledge
    return {"pending": knowledge.prioritized(device), "weights": knowledge.WEIGHTS}


@app.post(f"{API}/knowledge/pending", dependencies=[Depends(auth)], status_code=201)
def knowledge_add(body: CommitmentIn):
    from . import knowledge
    return knowledge.add_commitment(body.title, detail=body.detail, device=body.device, importance=body.importance,
                                    effort=body.effort, person=body.person, due_at=body.due_at, source="user")


@app.patch(f"{API}/knowledge/pending/{{cid}}", dependencies=[Depends(auth)])
def knowledge_edit(cid: str, body: dict):
    from . import knowledge
    allowed = {k: v for k, v in body.items() if k in ("title", "detail", "importance", "effort", "device", "status", "due_at")}
    knowledge.set_commitment(cid, **allowed)
    return db.get("commitments", "id", cid)


@app.post(f"{API}/knowledge/run-pending", dependencies=[Depends(auth)])
async def knowledge_run(device: str = "desktop"):
    from . import router
    return {"reply": router.run_pending(device)}


@app.get(f"{API}/profile", dependencies=[Depends(auth)])
def profile_get():
    from . import profile
    return profile.get()


@app.put(f"{API}/profile", dependencies=[Depends(auth)])
def profile_put(body: dict):
    """Save who the user is (name, what to call them, city, work, about). The agent sees it on every request and memory holds it."""
    from . import profile
    return profile.save(body or {})


@app.get(f"{API}/knowledge/user-model", dependencies=[Depends(auth)])
def user_model_get():
    from . import knowledge
    return {"model": knowledge.user_model(), "prompt": knowledge.user_model_prompt()}


@app.patch(f"{API}/knowledge/user-model", dependencies=[Depends(auth)])
def user_model_patch(body: dict):
    from . import knowledge
    return {"model": knowledge.update_user_model(body, source="user")}


@app.get(f"{API}/knowledge/relations", dependencies=[Depends(auth)])
def relations_list(entity: str | None = None, limit: int = 100):
    from . import knowledge
    knowledge.init()
    rows = knowledge.neighbors(entity, 2, limit) if entity else db.query(
        "SELECT * FROM relations WHERE invalid_at IS NULL ORDER BY created_at DESC LIMIT ?", [limit])
    return {"relations": rows, "readable": knowledge.describe(rows)}


@app.get(f"{API}/context/preview", dependencies=[Depends(auth)])
def context_preview(q: str, device: str = ""):
    """Exactly what the planner would see for this request (no LLM call) — for debugging context engineering."""
    from . import context, sessions
    layers = context.build({"id": "", "instruction": q, "origin_device": device or None,
                            "session_id": sessions.current_id()}, publish=False)
    return {"layers": layers, "chars": {k: len(v) for k, v in layers.items()}, "rendered": context.render(layers)}


@app.get(f"{API}/knowledge/export.md", dependencies=[Depends(auth)])
def knowledge_export():
    """Everything Line knows about you, as one readable Markdown file (yours to keep or edit)."""
    from fastapi.responses import PlainTextResponse

    from . import knowledge
    knowledge.init()
    m = knowledge.user_model()
    out = ["# What Line knows about you", "", "## You", "", "```json", json.dumps(m, ensure_ascii=False, indent=1), "```", ""]
    out += ["## Pending, most important first", ""] + [f"- {x['title']} — {', '.join(x['why']) or 'normal'}"
                                                     for x in knowledge.prioritized(None)] + [""]
    rel = db.query("SELECT * FROM relations WHERE invalid_at IS NULL ORDER BY created_at")
    out += ["## Connections", ""] + [f"- {s}" for s in knowledge.describe(rel)] + [""]
    mems = db.query("SELECT category, content FROM memories WHERE status = 'active' AND invalid_at IS NULL "
                    "AND sensitive = 0 ORDER BY category, created_at")
    out += ["## Facts", ""] + [f"- [{r['category']}] {r['content']}" for r in mems]
    return PlainTextResponse("\n".join(out), media_type="text/markdown; charset=utf-8")


@app.post(f"{API}/session/consolidate", dependencies=[Depends(auth)])
async def session_consolidate(session_id: str | None = None, force: bool = False):
    from . import consolidate, sessions
    sid = session_id or (sessions.current(create=False) or {}).get("id")
    return await consolidate.consolidate(sid, force=force) if sid else {"skipped": "no session"}


@app.get(f"{API}/session/search", dependencies=[Depends(auth)])
def session_search(q: str, k: int = 5):
    """Search what was actually said across conversations, by meaning (available once calls have been consolidated)."""
    from . import consolidate
    return {"turns": consolidate.recall_turns(q, k)}


@app.get(f"{API}/devices", dependencies=[Depends(auth)])
def device_list():
    from . import devices
    return {"devices": devices.status(), "active": devices.active(),
            "queued": {d: len(devices.pending_for(d)) for d in ("phone", "desktop")}}


@app.post(f"{API}/session/turn", dependencies=[Depends(auth)])
def session_turn(body: TurnIn):
    from . import devices, sessions
    if body.device and body.role == "user":
        devices.set_active(body.device)
    return sessions.add_turn(body.role, body.text, body.device, body.meta)


class ScheduleIn(BaseModel):
    title: str = ""
    instruction: str = ""            # empty = a reminder; otherwise Line does this at the time
    when_iso: str = ""
    in_minutes: float = 0
    repeat: str = ""


@app.get(f"{API}/schedules", dependencies=[Depends(auth)])
def schedules_list(all: bool = False):
    from . import schedules
    return [schedules.describe(r) for r in schedules.listing(include_finished=all)]


@app.post(f"{API}/schedules", dependencies=[Depends(auth)], status_code=201)
def schedules_add(body: ScheduleIn):
    from . import schedules
    due = schedules.parse_when(body.when_iso, body.in_minutes)
    if due is None:
        raise HTTPException(422, "Give a time (when_iso or in_minutes)")
    try:
        return schedules.describe(schedules.add(body.title, due, instruction=body.instruction, repeat=body.repeat, source="user"))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post(f"{API}/schedules/{{schedule_id}}/cancel", dependencies=[Depends(auth)])
def schedules_cancel(schedule_id: str):
    from . import schedules
    done = schedules.cancel(schedule_id)
    if not done:
        raise HTTPException(404, "No such active reminder")
    return schedules.describe(done)


@app.post(f"{API}/schedules/{{schedule_id}}/run", dependencies=[Depends(auth)])
async def schedules_run_now(schedule_id: str):
    """Fire it now (a task: Line does it right away). A repeating one keeps its schedule."""
    from . import schedules, sessions
    row = schedules.find(schedule_id)
    if not row or row["status"] != "active":
        raise HTTPException(404, "No such active reminder")
    out = await schedules.fire(row, _scheduled_run, advance=False)
    sessions.add_turn("assistant", out["text"], "", {"schedule_id": row["id"]})
    return out


async def _scheduled_run(instruction: str) -> str:
    """What a scheduled task does when its time comes: exactly what typing the instruction would do."""
    task = await _run_task(TaskIn(instruction=instruction, source="text"), "desktop", "scheduler")
    return ((task.get("result") or {}).get("spoken") or task.get("error") or "").strip()


@app.get(f"{API}/calendar", dependencies=[Depends(auth)])
async def calendar(days: int = 14):
    """Upcoming events for the agenda view: Google Calendar read live (if CALENDAR_ICS_URL is set) plus whatever the
    phone synced. Nothing from Google is copied into memory."""
    import re as _re

    from . import gcal
    now = db.now()
    rows = db.query("SELECT id, content, due_at, meta FROM memories WHERE category = 'calendar' AND status = 'active' "
                    "AND invalid_at IS NULL AND due_at BETWEEN ? AND ? ORDER BY due_at LIMIT 100",
                    [now - 3600, now + max(1, min(days, 90)) * 86400])
    out = []
    for r in rows:
        m = r.get("meta") or {}
        title = m.get("title") or (_re.match(r"Calendar: (.+?) on ", r["content"]) or [None, r["content"]])[1]
        out.append({"id": r["id"], "title": title, "start": r["due_at"], "end": (m.get("end") or 0) / 1000 or None,
                    "where": m.get("location") or "", "who": m.get("attendees") or []})
    live = await gcal.events(days)
    seen = {(e["title"].strip().lower(), round(e["start"] / 60)) for e in live}
    out = [e for e in out if (str(e["title"]).strip().lower(), round(e["start"] / 60)) not in seen]   # same event from both: once
    return {"events": sorted(live + out, key=lambda e: e["start"]), "source": "google" if gcal.configured() else "phone"}


@app.get(f"{API}/logo", dependencies=[Depends(auth)])
async def logo(domain: str = "", name: str = "", brand: str = ""):
    """An icon for a website (its own favicon, fetched once and cached) or a letter tile for a name. Only sites that
    appeared in this session's activity are fetched; anything else gets a letter tile. `brand` serves a known brand's
    mark filled with that brand's color."""
    from fastapi.responses import Response

    from . import brands, logos
    headers = {"Cache-Control": "public, max-age=86400"}
    if brand:
        f = REPO_DIR / "web" / "public" / "logos" / f"{brand}.svg"
        if re.fullmatch(r"[a-z0-9]+", brand) and f.is_file():
            svg = f.read_text(encoding="utf-8").replace("<svg ", f'<svg fill="{brands.BRAND_COLOR.get(brand, "#0a0a0a")}" ', 1)
            return Response(svg, media_type="image/svg+xml", headers=headers)
    d = domain.lower().strip().removeprefix("www.")
    if d and logos.DOMAIN_RE.match(d) and logos.seen_domain(d):
        data, mime = await logos.icon(d)
    else:
        data, mime = logos.monogram(name or (d.split(".")[-2] if "." in d else d) or "?"), "image/svg+xml"
    return Response(data, media_type=mime, headers=headers)


@app.get(f"{API}/session/activity", dependencies=[Depends(auth)])
def session_activity(after: float = 0, window_s: int = 900):
    """Everything Line is doing right now, for the progress dropdown: tool steps (with brand + label), team agents,
    and every pending approval (so a question raised mid-run, like a Groww order, always reaches the user).
    `after` limits it to one request (a timestamp taken when the user sent it); default is the last 15 minutes."""
    from . import brands, sessions
    since = max(after, db.now() - window_s) if after else db.now() - window_s
    cur = sessions.current(create=False)
    steps, agents = [], []
    if cur:
        events = db.query("SELECT seq, type, data, ts FROM events WHERE session_id = ? AND ts >= ? AND type IN "
                          "('mcp.call', 'mcp.result', 'web.sources') ORDER BY seq", [cur["id"], since])
        steps = brands.activity(events)
        for a in db.query("SELECT a.id, a.role, a.title, a.instruction, a.status, a.current_operation, a.error, a.output, a.started_at "
                          "FROM agent_runs a JOIN tasks t ON t.id = a.task_id WHERE t.session_id = ? AND a.created_at >= ? "
                          "ORDER BY a.created_at", [cur["id"], since]):
            summary = (a["output"] or {}).get("summary") if isinstance(a.get("output"), dict) else ""
            agents.append({"id": a["id"], "title": a["title"], "status": a["status"], "operation": a.get("current_operation") or "",
                           "summary": summary or "", "error": a.get("error") or "",
                           **brands.agent_info(a["role"], a["title"], a.get("instruction") or "")})
    pending = [{"id": r["id"], "kind": r["kind"], "title": r["title"], "target": r.get("target") or "", "risk": r.get("risk") or "",
                "payload": r.get("payload") or {}, "options": r.get("options") or [], "action_type": r.get("action_type") or "",
                **(brands.style(bb) if (bb := brands.approval_brand(r.get("action_type") or "", r["title"])) else {"color": None, "logo": None}),
                "brand": brands.approval_brand(r.get("action_type") or "", r["title"])}
               for r in db.query("SELECT * FROM approvals WHERE status = 'pending' ORDER BY created_at")]
    handoffs = []                      # "open WhatsApp / SMS / mail with the message ready": one tap, then the user sends it
    if cur:
        for e in db.query("SELECT data, ts FROM events WHERE session_id = ? AND ts >= ? AND type = 'comms.handoff' ORDER BY seq", [cur["id"], since]):
            data = e["data"] if isinstance(e["data"], dict) else {}
            for h in data.get("handoffs") or []:
                link = str(h.get("link") or "")
                if link.startswith(("https://wa.me/", "sms:", "mailto:")):          # only message hand-off schemes
                    handoffs.append({"channel": data.get("channel") or "", "recipient": h.get("recipient") or "", "link": link,
                                     "label": {"whatsapp": "WhatsApp", "sms": "Messages", "email": "Mail"}.get(data.get("channel"), "Message")})
    terminal = {"COMPLETED", "FAILED", "SKIPPED", "CANCELLED"}
    active = any(s["status"] == "running" for s in steps) or any(a["status"] not in terminal for a in agents) or bool(pending)
    return {"now": db.now(), "active": active, "steps": steps, "agents": agents, "approvals": pending, "handoffs": handoffs}


@app.get(f"{API}/session/turns", dependencies=[Depends(auth)])
def session_turns(limit: int = 30):
    """The live conversation (every surface: Line bar, web app, phone, voice call), oldest first."""
    from . import sessions
    cur = sessions.current(create=False)
    if not cur:
        return {"session_id": None, "turns": []}
    turns = [{"seq": t["seq"], "role": t["role"], "device": t["device"], "text": t["text"], "ts": t["ts"],
              "surface": (t.get("meta") or {}).get("surface", "")}
             for t in sessions.transcript(cur["id"], limit) if t["role"] in ("user", "assistant") and t["text"]]
    return {"session_id": cur["id"], "turns": turns}


@app.get(f"{API}/sessions", dependencies=[Depends(auth)])
def session_list(limit: int = 20):
    from . import sessions
    cur = sessions.current(create=False)
    return {"current": cur["id"] if cur else None, "sessions": sessions.list_sessions(limit)}


class TargetIn(BaseModel):
    target: str = ""          # desktop | phone | hybrid (each part goes where the user says) | "" (follow the device you ask from)


@app.get(f"{API}/target", dependencies=[Depends(auth)])
def target_get():
    from . import devices
    return {"target": devices.target(), "online": {d: devices.is_online(d) for d in ("desktop", "phone")}}


@app.put(f"{API}/target", dependencies=[Depends(auth)])
def target_set(body: TargetIn):
    from . import devices
    if body.target not in ("desktop", "phone", "hybrid", ""):
        raise HTTPException(422, "target must be desktop, phone, hybrid or empty")
    return {"target": devices.set_target(body.target), "online": {d: devices.is_online(d) for d in ("desktop", "phone")}}


class ClientLogIn(BaseModel):
    events: list[dict] = []


@app.post(f"{API}/client-log", dependencies=[Depends(auth)])
def client_log_write(body: ClientLogIn):
    from . import clientlog
    return {"logged": clientlog.record(body.events)}


@app.get(f"{API}/client-log", dependencies=[Depends(auth)])
def client_log_read(limit: int = 100, surface: str = ""):
    """The latest screen-side trace (bar / web / phone): what the mic heard and what happened to it, in order."""
    from . import clientlog
    return {"events": clientlog.recent(limit, surface)}


@app.get(f"{API}/clients", dependencies=[Depends(auth)])
def clients_list(request: Request):
    """Every browser or app that has used this server's access token, newest first."""
    from . import clients
    return {"clients": clients.listing(request), "token_set": bool(settings.app_token)}


@app.get(f"{API}/providers", dependencies=[Depends(auth)])
def providers_list():
    """What runs each capability (API or self-hosted), whether it is configured, and whether it is built and tested here."""
    from . import providers
    return {"capabilities": providers.capabilities()}


@app.get(f"{API}/build", dependencies=[Depends(auth)])
def build_id():
    """Which web build is on the server: open pages compare this and reload themselves when it changes."""
    index = REPO_DIR / "web" / "dist" / "index.html"
    return {"build": int(index.stat().st_mtime) if index.is_file() else 0}


@app.get(f"{API}/chats", dependencies=[Depends(auth)])
def chats(limit: int = 30):
    """Conversations for the Chats list (web app and phone): same list everywhere, the current one is flagged."""
    from . import sessions
    cur = sessions.current(create=False)
    return {"current": cur["id"] if cur else None, "chats": sessions.listing(limit)}


@app.post(f"{API}/chats", dependencies=[Depends(auth)], status_code=201)
def chat_new():
    from . import sessions
    s = sessions.new_session()
    bus.publish("session.new", {"id": s["id"]}, actor="user", session_id=s["id"])
    return {"id": s["id"]}


@app.post(f"{API}/chats/{{session_id}}/open", dependencies=[Depends(auth)])
def chat_open(session_id: str):
    from . import sessions
    s = sessions.open_session(session_id)
    if not s:
        raise HTTPException(404, "No such conversation")
    return {"id": s["id"]}


@app.get(f"{API}/sessions/{{session_id}}/trace", dependencies=[Depends(auth)])
def session_trace(session_id: str):
    """Everything in one place: what was said on which device, every tool (MCP) call, every agent and task,
    approvals, devices coming online, queued work — in time order."""
    s = db.get("sessions", "id", session_id)
    if not s:
        raise HTTPException(404, "session not found")
    events = db.query("SELECT seq, task_id, agent_id, actor, type, data, ts FROM events WHERE session_id = ? "
                      "AND type NOT IN ('agent.progress','browser.screenshot','phone.command','ping') ORDER BY seq", [session_id])
    tasks = db.query("SELECT id, instruction, status, source, origin_device, target_device, created_at, updated_at, "
                     "json_extract(result, '$.spoken') AS spoken, error FROM tasks WHERE session_id = ? ORDER BY created_at", [session_id])
    agents = db.query("SELECT a.id, a.task_id, a.role, a.title, a.status, a.started_at, a.finished_at, a.error, "
                      "json_extract(a.output, '$.summary') AS summary FROM agent_runs a JOIN tasks t ON t.id = a.task_id "
                      "WHERE t.session_id = ? ORDER BY a.created_at", [session_id])
    return {"session": s, "events": events, "tasks": tasks, "agents": agents}


@app.get(f"{API}/phone/status", dependencies=[Depends(auth)])
def phone_status():
    from . import phone
    return phone.status()


@app.post(f"{API}/phone/result", dependencies=[Depends(auth)])
async def phone_result(body: PhoneResult):
    from . import phone
    return {"accepted": phone.result(body.cmd_id, body.model_dump())}


# ---- desktop on your phone ------------------------------------------------------------


# ---- artifacts & demo surfaces ---------------------------------------------------------
@app.get("/artifacts/{path:path}", dependencies=[Depends(auth)])
def artifact(path: str):
    root = settings.artifacts_dir.resolve()
    f = (root / path).resolve()
    if root not in f.parents or not f.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(f)


@app.get(f"{API}/evals", dependencies=[Depends(auth)])
def evals():
    """Latest developer-facing eval results (memory eval, red-team, voice benchmark) for the dashboard."""
    import json as _json
    base = Path(__file__).resolve().parent.parent / "eval" / "results"
    out = {}
    for name in ("memory_eval", "redteam", "intent_eval", "agent_eval", "summary"):
        f = base / f"{name}.json"
        if f.exists():
            try:
                out[name] = _json.loads(f.read_text(encoding="utf-8")).get("summary")
            except Exception:
                pass
    return out


def keys_guard(request: Request) -> None:
    """Keys are written only from this computer's own pages (or with the hosted copy's token), never by another website."""
    origin = request.headers.get("origin")
    allowed = {str(request.base_url).rstrip("/"), settings.public_base_url.rstrip("/")} - {""}
    if origin and origin not in allowed:
        raise HTTPException(403, "Keys can only be changed from your own Line pages.")
    if not settings.app_token and not line_local(request):
        raise HTTPException(403, "Keys can only be changed on the computer that runs Line.")


class KeyBody(BaseModel):
    name: str
    value: str = ""
    test: bool = True


@app.get(f"{API}/keys", dependencies=[Depends(auth)])
async def keys_list(request: Request):
    keys_guard(request)
    return {"keys": keystore.listing(), "providers": keystore.PROVIDERS, "custom": keystore.custom_listing(), "llm": llm.active()}


@app.put(f"{API}/keys", dependencies=[Depends(auth)])
async def keys_set(request: Request, body: KeyBody):
    keys_guard(request)
    out = await keystore.set_key(body.name, body.value, test=body.test)
    return {**out, "keys": keystore.listing(), "custom": keystore.custom_listing(), "llm": llm.active()}


@app.post(API + "/keys/test", dependencies=[Depends(auth)])
async def keys_test(request: Request, body: KeyBody):
    """Re-check a key that is already set (from .env or the Setup page) without changing it."""
    keys_guard(request)
    if body.name.startswith("custom:"):
        c = next((x for x in keystore.customs() if x["id"] == body.name[7:]), None)
        if not c:
            raise HTTPException(404, "Unknown custom type.")
        return await keystore.check_custom(c)
    f = keystore.BY_NAME.get(body.name)
    if not f:
        raise HTTPException(404, "Unknown setting.")
    value = getattr(settings, f["attr"], "") or ""
    if not value:
        return {"ok": False, "tested": False, "message": "Not set."}
    return await keystore.check(body.name, value)


class CustomBody(BaseModel):
    label: str
    kind: str = "llm"            # llm = an OpenAI-compatible model server; other = any named secret
    key: str
    base_url: str = ""
    smart_model: str = ""
    fast_model: str = ""


@app.put(API + "/keys/custom", dependencies=[Depends(auth)])
async def keys_custom_set(request: Request, body: CustomBody):
    keys_guard(request)
    out = await keystore.set_custom(body.label, body.kind, body.key, body.base_url, body.smart_model, body.fast_model)
    return {**out, "keys": keystore.listing(), "custom": keystore.custom_listing(), "llm": llm.active()}


@app.delete(API + "/keys/custom/{cid}", dependencies=[Depends(auth)])
async def keys_custom_clear(request: Request, cid: str):
    keys_guard(request)
    return {**keystore.clear_custom(cid), "keys": keystore.listing(), "custom": keystore.custom_listing(), "llm": llm.active()}


@app.delete(API + "/keys/{name}", dependencies=[Depends(auth)])
async def keys_clear(request: Request, name: str):
    keys_guard(request)
    if name not in keystore.BY_NAME:
        raise HTTPException(404, "Unknown setting.")
    return {**keystore.clear_key(name), "keys": keystore.listing(), "custom": keystore.custom_listing(), "llm": llm.active()}


@app.get("/setup", include_in_schema=False)
def setup_redirect():
    """Old address: the keys live in the app (You > API keys)."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/app2/#you")


@app.get("/overlay", response_class=HTMLResponse)
def overlay():
    """Line bar: the floating desktop bar (shown by desktop/the_line.py)."""
    return FileResponse(STATIC / "overlay.html", headers={"Cache-Control": "no-store, max-age=0"})   # never a stale bar


@app.get("/overlay/greeting.wav", include_in_schema=False)
def overlay_greeting():
    return FileResponse(STATIC / "overlay-greeting.wav", media_type="audio/wav")


@app.get("/download/line.apk", dependencies=[Depends(auth)])
def download_apk():
    """Install without a cable: open this link on the phone (same Wi-Fi). Serves the locally built debug APK."""
    apk = REPO_DIR / "android" / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"
    if not apk.is_file():
        raise HTTPException(404, "No APK built yet (run android/gradlew.bat assembleDebug).")
    return FileResponse(apk, media_type="application/vnd.android.package-archive", filename="line.apk")


# The web app (built from /web). Served only when it has been built.
_WEB_DIST = REPO_DIR / "web" / "dist"
if _WEB_DIST.is_dir():
    from fastapi.staticfiles import StaticFiles

    class _Shell(StaticFiles):
        """The page shell must never be cached (a stale copy kept an old layout on the phone); hashed assets can be."""
        async def get_response(self, path, scope):
            r = await super().get_response(path, scope)
            if (r.headers.get("content-type") or "").startswith("text/html"):
                r.headers["Cache-Control"] = "no-store"
            return r
    app.mount("/app2", _Shell(directory=_WEB_DIST, html=True), name="app2")


@app.get("/demo/tracker", response_class=HTMLResponse)
def demo_tracker():
    return FileResponse(STATIC / "tracker.html")


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    from . import pair
    return HTMLResponse(pair.home_html(request), headers={"Cache-Control": "no-store"})      # home page with the pairing QR


@app.get("/pair", response_class=HTMLResponse)
def pair_page(request: Request):
    from . import pair
    return pair.pair_page(request)


@app.get(f"{API}/pair/qr.svg")
def pair_qr(request: Request):
    from . import pair
    return pair.qr_response(request)


def run() -> None:
    import uvicorn
    try:
        guard.check_bind()           # refuse to bind an open door: one sentence, before anything listens
    except RuntimeError as exc:
        log.error("%s", exc)
        print(f"\nLine did not start.\n\n{exc}\n", file=sys.stderr, flush=True)
        raise SystemExit(2)
    # loop="none": keep asyncio's default loop (Proactor on Windows) so Playwright can spawn the browser.
    # timeout_graceful_shutdown: a stop closes idle connections and gives live ones 4 s, then finishes. Without it
    # uvicorn waits on an open connection forever (22 Dec: quitting Line left the server alive with its port already
    # closed, and the next start refused to run).
    server = uvicorn.Server(uvicorn.Config(app, host=settings.host, port=settings.port, loop="none", ws="websockets",
                                           timeout_graceful_shutdown=4))
    line.attach_server(server)       # quitting Line stops this server the tidy way, not with a kill
    guard.redact_tokens()            # after uvicorn builds its loggers: no `token=` in the access log, ever
    os.environ["LINE_SERVING"] = "1"
    if sys.platform == "win32":
        _keep_accepting()
        threading.Thread(target=_listen_watchdog, daemon=True, name="listen-watchdog").start()
    asyncio.run(server.serve())


def _keep_accepting() -> None:
    """Root fix for "Failed to fetch" on Windows. In Python 3.11 one dropped connection during accept (WinError 64 "the
    specified network name is no longer available", also 121/1236/10054) makes asyncio CLOSE the listening socket, so
    Line stops answering everyone until the watchdog restarts it. Here those errors are logged and accepting goes on."""
    import asyncio.proactor_events as pe
    from asyncio import exceptions as aexc

    transient = {64, 121, 1236, 10053, 10054}
    alog = logging.getLogger("equal.accept")

    def _start_serving(self, protocol_factory, sock, sslcontext=None, server=None, backlog=100,
                       ssl_handshake_timeout=None, ssl_shutdown_timeout=None):
        def loop(f=None):
            try:
                if f is not None:
                    conn, addr = f.result()
                    protocol = protocol_factory()
                    if sslcontext is not None:
                        self._make_ssl_transport(conn, protocol, sslcontext, server_side=True, extra={"peername": addr},
                                                 server=server, ssl_handshake_timeout=ssl_handshake_timeout,
                                                 ssl_shutdown_timeout=ssl_shutdown_timeout)
                    else:
                        self._make_socket_transport(conn, protocol, extra={"peername": addr}, server=server)
                if self.is_closed():
                    return
                f = self._proactor.accept(sock)
            except OSError as exc:
                if sock.fileno() != -1 and (getattr(exc, "winerror", None) in transient or isinstance(exc, ConnectionError)):
                    alog.warning("a connection dropped while connecting (%s); still listening", exc)
                    self.call_soon(loop)                      # keep the listening socket and accept the next one
                elif sock.fileno() != -1:
                    self.call_exception_handler({"message": "Accept failed on a socket", "exception": exc})
                    sock.close()
            except aexc.CancelledError:
                sock.close()
            else:
                self._accept_futures[sock.fileno()] = f
                f.add_done_callback(loop)

        self.call_soon(loop)

    pe.BaseProactorEventLoop._start_serving = _start_serving


def _loop_watchdog(loop) -> None:
    """Catch a frozen server. Every 5 s the main loop is asked to answer; if it doesn't within 10 s, every thread's stack
    goes to data/hang-<time>.txt (that names the line that blocked) and Line restarts itself. The port-only watchdog
    can't see this: Windows keeps accepting connections into a queue even when nothing is serving them."""
    import faulthandler
    import subprocess
    import time as _time
    hlog = logging.getLogger("equal.hang")
    _time.sleep(40)                                   # let startup finish first
    while True:
        _time.sleep(5)
        if loop.is_closed():
            return
        fut = asyncio.run_coroutine_threadsafe(asyncio.sleep(0), loop)
        try:
            fut.result(timeout=10)
            continue
        except Exception:
            fut.cancel()
        path = settings.data_dir / f"hang-{_time.strftime('%Y%m%d-%H%M%S')}.txt"
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("Line's main loop did not answer for 10 s. Stacks of every thread:\n\n")
                faulthandler.dump_traceback(file=f, all_threads=True)
        except OSError:
            pass
        if line.quit_requested():                 # quitting: a "frozen" loop is the stop in progress, not a fault
            hlog.info("not restarting: Line is being quit")
            return
        hlog.error("SERVER FROZE: the main loop did not answer for 10 s; stacks saved to %s; restarting", path)
        for h in logging.getLogger().handlers:
            try:
                h.flush()
            except Exception:
                pass
        subprocess.Popen([sys.executable, "-m", "app.main"], cwd=str(Path(__file__).resolve().parent.parent),
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os._exit(1)


def _listen_watchdog() -> None:
    """On Windows, a network change (plugging in a phone adds a USB network adapter, Wi-Fi drops) can kill the server's
    listening socket ("WinError 64: the specified network name is no longer available") while the process keeps
    running, so nothing can connect. If the port stops answering, start a fresh server and exit this one."""
    import socket
    import subprocess
    import time as _time
    _time.sleep(30)                                   # let startup finish first
    misses = 0
    while True:
        _time.sleep(5)
        try:
            with socket.create_connection(("127.0.0.1", settings.port), timeout=3):
                misses = 0
                continue
        except OSError:
            misses += 1
        if misses >= 3:
            if line.quit_requested():             # the port closing is the quit, not a fault: never bring Line back by itself
                logging.getLogger("equal").info("not restarting: Line is being quit")
                return
            logging.getLogger("equal").error("server stopped accepting connections; restarting it")
            subprocess.Popen([sys.executable, "-m", "app.main"], cwd=str(Path(__file__).resolve().parent.parent),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), stdin=subprocess.DEVNULL,
                             stdout=sys.stdout if sys.stdout and not sys.stdout.closed else subprocess.DEVNULL,
                             stderr=sys.stderr if sys.stderr and not sys.stderr.closed else subprocess.DEVNULL)
            os._exit(0)


_INSTANCE_MUTEX = None             # the open handle is the lock: it lives as long as this process


def _claim_instance(wait_s: float = 8.0) -> bool:
    """One Line per PC. Windows keeps the mutex for us, so a second start finds it and steps aside instead of loading
    models, opening the database and fighting the first copy over the port (21 Dec: a second `python -m app.main` was
    alive next to the one serving port 8080). The wait covers a restart, where the process being replaced is still
    exiting."""
    if sys.platform != "win32":
        return True
    import ctypes
    import time
    from ctypes import wintypes
    global _INSTANCE_MUTEX
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    deadline = perf_counter() + wait_s
    while True:
        handle = kernel.CreateMutexW(None, False, f"Local\\LineBackend-{settings.port}")
        if handle and ctypes.get_last_error() != 183:          # ERROR_ALREADY_EXISTS: a live Line holds it
            _INSTANCE_MUTEX = handle
            return True
        if handle:
            kernel.CloseHandle(handle)
        if perf_counter() >= deadline:
            return False
        time.sleep(0.5)


def _port_in_use(wait_s: float = 10.0) -> bool:
    """Something already answering where Line wants to listen (a restarting Line frees its port in milliseconds)."""
    import socket
    import time
    deadline = perf_counter() + wait_s
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1.0)
            in_use = s.connect_ex(("127.0.0.1", settings.port)) == 0
        if not in_use:
            return False
        if perf_counter() >= deadline:
            return True
        time.sleep(0.5)


def _refuse_second_copy() -> None:
    """Say, in one plain sentence, why this copy is not starting. A second Line is not a fault: it is already running."""
    if not _claim_instance():
        said = (f"Line is already running on this PC (port {settings.port}), so this second copy did not start. "
                f"Open http://localhost:{settings.port}/app2/ to use the one that is running.")
    elif _port_in_use():
        said = (f"Port {settings.port} is already in use by another program, so Line did not start. "
                "Close that program, or set PORT to a free port in .env.")
    else:
        return
    log.error("%s", said)
    print(f"\n{said}\n", file=sys.stderr, flush=True)
    raise SystemExit(0)


if __name__ == "__main__":
    _refuse_second_copy()
    run()
