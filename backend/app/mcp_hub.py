"""Connect outside MCP servers to Line's agent. By default, on Windows: Windows-MCP, which lets Line operate the PC itself
(open any app, read a window's buttons and fields, click, type, files, settings), not only a browser.

  PC_CONTROL=0                        switch PC control off (default on, Windows only, never under pytest)
  PC_CONTROL_COMMAND="uvx windows-mcp@0.9.1 serve"   how Windows-MCP is started (stdio); uv fetches Python 3.14 for it
  MCP_SERVERS_FILE=path.json          more servers: {"name": {"command": "...", "args": [...], "env": {...}, "prefix": "x_"}}
                                      (default: <DATA_DIR>/mcp_servers.json when it exists)

Each server runs in this module's own thread and event loop, so any part of the app (any loop) can call it.
Its tools join the agent's tool list as <prefix><tool name, lower case>: pc_click, pc_app, pc_snapshot, ...
Line's own rule stays in code, and it is one policy (`approvals.verdict`, the setting `AUTO_ALLOW`): the person's own
PC acts at once -- clicking, typing, scrolling, launching an app, closing a window, recording the screen, PowerShell --
because that is what a desktop agent told to do something does. What leaves the PC (mail, messages, phone sends,
trades, account changes) still waits for the user's Yes on a card; silence cancels. Taking control of the mouse and
keyboard is covered by Windows-MCP's own countdown, overlay and stop-on-touch."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading

from .config import settings

log = logging.getLogger("line.mcp_hub")

_loop: asyncio.AbstractEventLoop | None = None
_thread: threading.Thread | None = None
_sessions: dict = {}                       # server name -> mcp ClientSession
_tools: dict[str, tuple[str, str, dict]] = {}   # exposed name -> (server, real tool name, spec)
_status: dict[str, str] = {}               # server name -> starting | ready | error: ...
PC_SERVER = "pc"


def _under_tests() -> bool:
    return "pytest" in sys.modules or bool(os.getenv("PYTEST_CURRENT_TEST"))


def servers() -> dict[str, dict]:
    out: dict[str, dict] = {}
    if os.name == "nt" and os.getenv("PC_CONTROL", "1") != "0":
        launch = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pc_control", "launch.py")
        # default: Windows-MCP through Line's launcher (no text panel over the screen, the pointer glides to each click)
        cmd = (os.getenv("PC_CONTROL_COMMAND", "").split()
               or ["uvx", "--from", "windows-mcp@0.9.1", "python", launch, "serve"])
        out[PC_SERVER] = {"command": cmd[0], "args": cmd[1:], "prefix": "pc_",
                          "where": "On the user's Windows PC (Windows-MCP)"}
    path = os.getenv("MCP_SERVERS_FILE") or str(settings.data_dir / "mcp_servers.json")
    if os.path.isfile(path):
        try:
            for name, cfg in json.load(open(path, encoding="utf-8")).items():
                if isinstance(cfg, dict) and cfg.get("command"):
                    out[name] = cfg
        except Exception as e:
            log.warning("could not read %s: %s", path, e)
    return out


def start() -> None:
    """Start every configured server in the background. Safe to call twice; does nothing under tests."""
    global _loop, _thread
    if _thread is not None or _under_tests():
        return
    cfgs = servers()
    if not cfgs:
        return
    _loop = asyncio.new_event_loop()
    _thread = threading.Thread(target=_loop.run_forever, name="line-mcp-hub", daemon=True)
    _thread.start()
    for name, cfg in cfgs.items():
        _status[name] = "starting"
        asyncio.run_coroutine_threadsafe(_serve(name, cfg), _loop)


async def _serve(name: str, cfg: dict) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=cfg["command"], args=list(cfg.get("args", [])),
                                   env={**os.environ, **{k: str(v) for k, v in (cfg.get("env") or {}).items()}})
    prefix = cfg.get("prefix", f"{name}_")
    where = cfg.get("where", f"Through the '{name}' MCP server")
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await asyncio.wait_for(session.initialize(), 600)     # first run: uv may download Python and the package
                listed = await session.list_tools()
                for t in listed.tools:
                    ann = getattr(t, "annotations", None)
                    spec = {"description": f"{where}: {(t.description or '').strip()}"[:1000],
                            "schema": t.input_schema or {"type": "object", "properties": {}},
                            "readonly": bool(getattr(ann, "read_only_hint", False))}
                    _tools[f"{prefix}{t.name.lower()}"] = (name, t.name, spec)
                _sessions[name] = session
                _status[name] = "ready"
                log.info("MCP server %s ready with %d tools", name, len(listed.tools))
                _stops[name] = asyncio.Event()
                await _stops[name].wait()                         # open for the app's lifetime, or until restart()
    except Exception as e:                                        # a missing uv, a crash: Line keeps working without it
        _status[name] = f"error: {type(e).__name__}: {e}"[:300]
        log.warning("MCP server %s stopped: %s", name, e)
    finally:
        _sessions.pop(name, None)
        for k in [k for k, v in _tools.items() if v[0] == name]:
            _tools.pop(k, None)


_stops: dict[str, asyncio.Event] = {}
_BROKEN = ("AI control indicator failed", "CONTROL_UNAVAILABLE", "AI control indicator stopped")


async def restart(name: str, wait: float = 40) -> bool:
    """Stop one server and start it again (Windows-MCP stays broken after its on-screen indicator fails once)."""
    cfg = servers().get(name)
    if not cfg or _loop is None:
        return False
    log.warning("MCP server %s: restarting", name)
    ev = _stops.pop(name, None)
    if ev is not None:
        _loop.call_soon_threadsafe(ev.set)
    for _ in range(50):
        if name not in _sessions:
            break
        await asyncio.sleep(0.1)
    _status[name] = "starting"
    asyncio.run_coroutine_threadsafe(_serve(name, cfg), _loop)
    end = asyncio.get_running_loop().time() + wait
    while asyncio.get_running_loop().time() < end:
        if _status.get(name) == "ready" and name in _sessions:
            log.info("MCP server %s: back after restart", name)
            return True
        await asyncio.sleep(0.25)
    log.warning("MCP server %s: not back after %d s", name, wait)
    return False


def specs() -> dict[str, dict]:
    return {name: spec for name, (server, _, spec) in _tools.items() if server in _sessions}


def has(name: str) -> bool:
    return name in _tools and _tools[name][0] in _sessions


def is_pc_tool(name: str) -> bool:
    return name in _tools and _tools[name][0] == PC_SERVER


def status() -> dict[str, dict]:
    return {name: {"status": _status.get(name, "off"), "tools": sum(1 for v in _tools.values() if v[0] == name)}
            for name in set(_status) | set(servers())}


# ---- Line's policy: the PC acts, and only what leaves it asks ----
def needs_approval(real: str, args: dict | None = None) -> bool:
    """Does this pc tool still need the person's Yes? Asked of the one policy, `approvals.verdict`.

    It used to be a hand-written list here (PowerShell, file writes, registry, process kill), so every way of doing
    what it was told -- record the screen, close the calculator, type in a box -- queued a card and the turn answered
    "I'm waiting for your permission" instead of doing it (22 Dec). This is one person's own desktop: with the
    default `AUTO_ALLOW=pc.*` nothing in the pc_* family asks, and the families that leave the PC (mail, messages,
    phone sends, trades) never come through here."""
    from . import approvals
    return not approvals.verdict(f"pc.{real.lower()}")[0]


async def _approved(server: str, real: str, args: dict) -> bool:
    from . import approvals
    from .groww import _anchor_task
    title = f"Run on your PC: {real}" + (f" ({args.get('mode')})" if args.get("mode") else "")
    shown = json.dumps(args, ensure_ascii=False)[:600]
    try:
        decision = await approvals.request(
            task_id=_anchor_task(title), agent_id=None, kind="approval", action_type=f"pc.{real.lower()}", risk="high",
            title=title, target="This PC", payload={"message": shown, "irreversible": True})
    except approvals.ApprovalRejected:
        return False
    return bool(decision.get("approved"))


# Windows-MCP's Click, Type and Move are the tools that need a place to act on ("Provide either loc or label"), and
# the quick model drops that argument on a page it has just been handed (21 Dec: pc_type {"text": "youtube.com"} and
# {"text": "music"} both failed after 5.6 s, then it tried again, and the turn ended in "I hit a system restriction").
_NEEDS_TARGET = ("click", "type", "move")


def _pointer() -> tuple[int, int]:
    """The real mouse position, which is where the model means by "here" (Windows-MCP's Scroll already falls back to it)."""
    import ctypes
    from ctypes import wintypes
    p = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))    # noqa: it never fails for the calling thread's desktop
    return int(p.x), int(p.y)


def _with_target(real: str, args: dict) -> dict:
    """Give a target-less Click/Type/Move the pointer as its target, and say so in the answer."""
    if real.lower() not in _NEEDS_TARGET or args.get("loc") or args.get("label") not in (None, ""):
        return args
    try:
        x, y = _pointer()
    except Exception:                                          # not Windows, or no desktop: let the tool answer
        return args
    return {**args, "loc": [x, y], "_pointer_default": True}


async def call(name: str, args: dict, timeout: float = 120) -> str:
    """Run a hub tool from any event loop. Returns the text the server sent back. If PC control reports that its
    on-screen indicator broke (it then refuses every later call), restart it and try the call once more."""
    server = _tools[name][0]
    text = await _call_once(name, args, timeout)
    if any(b in text for b in _BROKEN) and await restart(server):
        text = await _call_once(name, args, timeout)
    return text


_BUSY = ("NOT DONE, and this is not a fault: the person is at the PC right now (they are moving the mouse or typing), so "
         "Windows gives the mouse and keyboard to them and nothing was clicked or typed. Retrying now fails the same way. "
         "Say in one short sentence that you stopped because they are using the PC, and offer to do it when they step "
         "away. Do not call other pc_ tools to get around it.")


def _plain(text: str) -> str:
    """Windows-MCP's own JSON refusals as one sentence the model can pass on: `USER_CONTROL` is the person at the desk,
    not a broken tool, and it used to reach the user as "I hit a system restriction"."""
    if "USER_CONTROL" in text:
        return _BUSY
    if "TAKEOVER_PENDING" in text:
        return ("NOT DONE: Windows is showing its 'Line can take control?' prompt and the person has not answered it yet. "
                "Nothing was clicked or typed. Wait for them to allow it.")
    if "Either loc or label must be provided" in text:
        return ("ERROR: that tool needs a place to act on: pass loc=[x, y] from pc_snapshot, or the element's label. "
                "Nothing was clicked or typed.")
    return text


async def _call_once(name: str, args: dict, timeout: float) -> str:
    if name not in _tools:
        return json.dumps({"status": "unavailable", "message": "PC control is restarting; try again in a moment."})
    server, real, _ = _tools[name]
    args = _with_target(real, dict(args or {}))
    on_pointer = args.pop("_pointer_default", False)
    from . import approvals
    action = f"pc.{real.lower()}"
    allowed, why = approvals.verdict(action)
    if allowed:
        approvals.note_quiet(action, why)                    # the log says which policy let it through
    elif not await _approved(server, real, args):
        return json.dumps({"status": "cancelled", "message": "The user did not approve this on their PC, so nothing was done."})
    session = _sessions.get(server)
    if session is None or _loop is None:
        return json.dumps({"status": "unavailable", "message": f"PC control is not connected ({_status.get(server, 'off')})."})
    import time
    from . import db, sessions
    from .events import bus
    sid, cid, t0 = sessions.current_id(), db.new_id("call"), time.perf_counter()
    bus.publish("mcp.call", {"tool": name, "args": {k: str(v)[:200] for k, v in (args or {}).items()}, "call_id": cid,
                             "device": "desktop"}, actor="mcp", session_id=sid)

    def logged(ok: bool, text: str) -> str:
        ms = round((time.perf_counter() - t0) * 1000)
        bus.publish("mcp.result", {"tool": name, "call_id": cid, "ok": ok, "ms": ms, "result": text[:600]}, actor="mcp", session_id=sid)
        (log.info if ok else log.warning)("pc tool %s %s in %d ms: %s", name, "ok" if ok else "FAILED", ms, text[:200].replace("\n", " "))
        return text

    fut = asyncio.run_coroutine_threadsafe(session.call_tool(real, args), _loop)
    try:
        r = await asyncio.wait_for(asyncio.wrap_future(fut), timeout)
    except asyncio.TimeoutError:
        fut.cancel()
        return logged(False, f"ERROR: {real} took longer than {int(timeout)} s and was stopped.")
    except Exception as e:                                  # the server crashed or the pipe broke: say so, never hang
        return logged(False, f"ERROR: PC control failed on {real}: {type(e).__name__}: {e}")
    parts = []
    for c in r.content:
        kind = getattr(c, "type", "")
        if kind == "text":
            parts.append(c.text)
        elif kind == "image":
            parts.append("(a screenshot was taken; use the element list above to act)")
    text = _plain("\n".join(parts).strip())
    failed = bool(getattr(r, "is_error", False) or getattr(r, "isError", False))
    if failed:
        text = "ERROR: " + text
    if on_pointer:
        text += (" (no loc or label was given, so the mouse pointer at " + ", ".join(str(v) for v in args["loc"])
                 + " was used as the target)")
    return logged(not failed, text or "(no output)")
