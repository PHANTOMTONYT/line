"""Routes understood intents. Confident simple clauses run directly through the (traced) MCP tools — instant, no
planner; multi-step clauses go to the multi-agent planner. A request can do both ("open YouTube and in the
background find the weather"). Every decision is recorded for the trace."""

from __future__ import annotations

import asyncio
import logging
import json
import re

from . import approvals, db, devices, intent, sessions
from .config import settings
from .events import bus

log = logging.getLogger("equal.router")

DESKTOP_SITES = {
    "youtube": "https://www.youtube.com/",
    "gmail": "https://mail.google.com/",
    "maps": "https://maps.google.com/",
    "spotify": "https://open.spotify.com/",
    "whatsapp": "https://web.whatsapp.com/",
    "instagram": "https://www.instagram.com/",
    "netflix": "https://www.netflix.com/",
    "linkedin": "https://www.linkedin.com/",
}


def _is_fast(u: dict) -> bool:
    """Certain, simple commands skip the model: every clause is a high-confidence direct tool call."""
    return bool(u["clauses"]) and all(c["confidence"] >= 0.9 and (c["route"].startswith("tool:") or c["route"] == "reply"
                                      or c["intent"] == "email_summary")
                                      for c in u["clauses"])           # includes greetings: no model call for "hi"


def _friendly(exc: Exception) -> str:
    """Errors a user can act on, not stack-trace text."""
    import socket
    name = type(exc).__name__
    try:
        from .llm import llm
        if not llm.active():                         # no key at all: say so plainly instead of a stack-trace name
            return ("No language model is connected, so I can only do simple commands here (greetings, open a site, reminders). "
                    "Open You, then API keys, in Line and paste your OpenAI key to enable the full agent.")
    except Exception:
        pass
    if isinstance(exc, (socket.gaierror, ConnectionError, TimeoutError)) or name in ("ConnectError", "APIConnectionError", "ReadTimeout"):
        return "I can't reach the internet right now. Check your connection and try again."
    return f"That didn't work ({name}). Try again, or say it another way."


async def handle(text: str, *, device: str = "", source: str = "text", language: str | None = None,
                 session_id: str | None = None, desktop_links_on_client: bool = False) -> dict:
    from .textutil import strip_address
    text = strip_address(text)                    # "Hey Friday, ..." -> the request itself
    from . import recent_names
    mended = recent_names.mend(text)              # a near-miss of a name used lately -> that name (18 Dec)
    if mended != text:
        log.info("NAMES mended %r -> %r", text[:120], mended[:120])
        text = mended
    device = device or "desktop"
    _t0 = __import__("time").perf_counter()
    log.info("REQUEST IN  source=%s device=%s act_on=%s lang=%s | %r", source, device, devices.target() or "-", language, text[:300])
    chosen = devices.target()                      # the "act on PC | Phone | Both" toggle: actions go there, wherever you asked from
    if chosen and chosen != "hybrid":
        device = chosen
    # Both: each part names its device. Saying "on my phone" always counts, even with the switch on PC (18 Dec: "open
    # Zomato on my phone" was answered "Say 'on my phone'...").
    allow = chosen in ("phone", "hybrid") or devices.phone_requested(intent.to_latin(text))
    try:
        with devices.request_device(device, allow_phone=allow):
            out = await _handle(text, device=device, source=source, language=language, session_id=session_id,
                                desktop_links_on_client=desktop_links_on_client)
    except Exception as e:
        log.exception("request FAILED after %.1f s: %s", __import__("time").perf_counter() - _t0, type(e).__name__)
        raise
    agent_out = out.get("agent") if isinstance(out, dict) else None
    log.info("REQUEST OUT %.2f s | path=%s | tools=%s | reply=%r", __import__("time").perf_counter() - _t0,
             "agent" if agent_out else ("plan" if out.get("plan_task") else "fast:" + str((out.get("understood") or {}).get("tier", "?"))),
             [t["name"] for t in (agent_out or {}).get("tools", [])] if isinstance(agent_out, dict) else [], (out.get("reply") or "")[:200])
    return out


async def _handle(text: str, *, device: str, source: str, language: str | None, session_id: str | None,
                  desktop_links_on_client: bool, _nested: bool = False) -> dict:
    from . import agent, mcp_tools, phone
    from .supervisor import Plan, PlanStep, supervisor
    from . import chain as _chain
    from .voice import fix_spoken
    text = fix_spoken(text)
    text = _chain.strip_wake(text) or text                    # "Hey Line, ...": the name is not part of the request
    app_routes = {"tool:open_on_phone", "tool:open_on_laptop"}
    try:                                                   # private filming helper, not part of the public repo
        from . import demo_shortcuts
    except ImportError:
        demo_shortcuts = None
    shortcut = await demo_shortcuts.try_handle(text) if demo_shortcuts else None   # off unless DEMO_SHORTCUTS=1
    if shortcut:
        bus.publish("intent.understood", {"text": text, "tier": "demo", "shortcut": shortcut["shortcut"]}, actor="router", session_id=session_id)
        return {"understood": {"tier": "demo", "clauses": []}, "reply": shortcut["reply"], "task_ids": [], "plan_task": None,
                "desktop_urls": [], "agent": None}
    from . import app_launch, chain, instant, tile_intent
    quick = await instant.try_handle(text)                  # "scroll down", "a little more", "next tab": no model, ~50 ms
    if quick:
        bus.publish("intent.understood", {"text": text, "tier": "instant", "tools": ["instant_command"]}, actor="router", session_id=session_id)
        return {"understood": {"tier": "instant", "clauses": []}, "reply": quick, "task_ids": [], "plan_task": None,
                "desktop_urls": [], "agent": None}
    if not _nested:
        from . import multi
        parts = chain.split(text) if multi.looks_compound(text) else []
        if not parts and re.match(r"^\s*(?:open|launch|start|show(?: me)?|play|bring up)\b", chain.strip_wake(text), re.I):
            parts = chain.split(text)                  # "open X's channel and also Google Maps": one verb, two things (18 Dec)
            parts = parts if len(parts) >= 2 else []
        # the tab rules read any "open X" as an app, so typing, clicking or a file also goes to the split
        acts = re.search(r"\b(?:type|write|click|tap|press|scroll|pause|file|folder|document)\b", text, re.I)
        if parts and (acts or any(chain.classify(c)["kind"] == "unknown" for c in parts) or app_launch.calc_expr(text)):
            # several requests the fast rules cannot read whole: a quick model splits them, opens run at once
            async def one(cmd: str) -> dict:
                return await _handle(cmd, device=device, source=source, language=language, session_id=session_id,
                                     desktop_links_on_client=desktop_links_on_client, _nested=True)
            done = await multi.run(text, one)
            if done:
                bus.publish("intent.understood", {"text": text, "tier": "multi", "tools": [c["text"] for c in done["understood"]["clauses"]]}, actor="router", session_id=session_id)
                return done
    moved = chain.is_move(text) and await chain.try_handle(text, device or devices.active())     # "move YouTube to the top right"
    if moved:
        return {"understood": {"tier": "rule", "clauses": []}, "reply": moved, "task_ids": [], "plan_task": None,
                "desktop_urls": [], "agent": None}
    opened = await app_launch.try_handle(text, device or devices.active())     # "open Premiere Pro / camera": no model
    if opened:
        bus.publish("intent.understood", {"text": text, "tier": "rule", "tools": ["open_app"]}, actor="router", session_id=session_id)
        return {"understood": {"tier": "rule", "clauses": []}, "reply": opened, "task_ids": [], "plan_task": None,
                "desktop_urls": [], "agent": None}
    tiled = await tile_intent.try_handle(text, device or devices.active())     # "open 4 browsers": ~2 s, no model
    if tiled:
        bus.publish("intent.understood", {"text": text, "tier": "rule", "tools": ["open_windows_side_by_side"]},
                    actor="router", session_id=session_id)
        return {"understood": {"tier": "rule", "clauses": []}, "reply": tiled, "task_ids": [], "plan_task": None,
                "desktop_urls": [], "agent": None}
    chained = await chain.try_handle(text, device or devices.active())          # "hey line, open A, B and C, open D on my phone": no model
    if chained:
        bus.publish("intent.understood", {"text": text, "tier": "rule", "tools": ["chain"]}, actor="router", session_id=session_id)
        return {"understood": {"tier": "rule", "clauses": []}, "reply": chained, "task_ids": [], "plan_task": None,
                "desktop_urls": [], "agent": None}
    concurrent = bool(re.search(intent.SIMULTANEOUS + r"|\band in the background\b", text, re.I))

    def mixed_request(clauses: list[dict]) -> bool:
        return (any(c["route"] in app_routes for c in clauses)
                and any(c["route"] == "plan" and (concurrent or c["intent"] == "email_summary") for c in clauses))

    if agent.available():
        # Rules only (~1 ms). Certain commands run instantly; everything else is decided by the tool-calling agent.
        u = await intent.understand(text, device or devices.active(), use_llm=False)
        if not _is_fast(u):          # the agent runs independent tool calls in parallel itself
            try:
                out = await agent.run(text, device=device, session_id=session_id, spoken=source == "voice")
                bus.publish("intent.understood", {"text": text, "tier": "agent", "tools": [t["name"] for t in out["tools"]],
                                                  "steps": out["steps"], "halted": out["halted"],
                                                  "reason": "The request did not match a direct rule with high confidence."},
                            actor="agent", session_id=session_id)
                if out["reply"]:
                    from .textutil import plain
                    out["reply"] = plain(out["reply"])           # replies are read aloud and shown in chat: no markdown syntax
                    return {"understood": {**u, "tier": "agent"}, "reply": out["reply"], "task_ids": [],
                            "plan_task": None, "desktop_urls": [], "agent": out}
            except Exception as e:      # model unreachable etc.: fall back to the rule-based router below
                bus.publish("agent.error", {"error": f"{type(e).__name__}: {str(e)[:200]}"}, actor="agent")
    else:
        u = await intent.understand(text, device or devices.active())
    bus.publish("intent.understood", {"text": text, "clauses": [{k: c[k] for k in ("text", "intent", "confidence", "route", "device")}
                                                                 for c in u["clauses"]], "tier": u["tier"], "ms": u["ms"],
                                     "reason": ("Independent actions can run in parallel." if mixed_request(u["clauses"])
                                                else "Matched intent and device from the current request.")},
                actor="intent", session_id=session_id)
    replies, task_ids, background = [], [], []
    desktop_urls = []
    desktop_media = []
    plan_parts = []
    clauses = u["clauses"]
    mixed = mixed_request(clauses)
    if mixed:
        clauses = sorted(clauses, key=lambda c: c["route"] not in app_routes)
    for c in clauses:
        route, slots = c["route"], c["slots"] or {}
        try:
            if devices.pc_only() and c["device"] == "phone":
                replies.append(devices.PC_ONLY_MESSAGE)
            elif route == "tool:recent_activity":
                activity = mcp_tools.recent_activity(minutes=slots["minutes"])
                entries = activity["events"][-8:]
                if entries:
                    listing = ". ".join(f"At {item['clock']}, {item['event']}" for item in entries)
                    extra = activity["count"] - len(entries)
                    replies.append(listing + (f". There were {extra} more entries in Trace." if extra else "."))
                else:
                    replies.append("I have no recorded activity in that time window.")
            elif route == "tool:assistant_status":
                active_tasks = db.query(
                    "SELECT instruction FROM tasks WHERE status IN ('CREATED','PLANNING','RUNNING','SYNTHESIZING') "
                    "AND COALESCE(target_device, '') != 'phone' ORDER BY created_at DESC LIMIT 1"
                )
                replies.append(f"I'm working on: {active_tasks[0]['instruction']}" if active_tasks else
                               "I’m here, boss. I don’t have any tasks running right now.")
            elif route == "plan":
                plan_parts.append(c)
            elif route in ("tool:open_on_phone", "tool:open_on_laptop") and slots.get("app") == "youtube" and slots.get("play") and slots.get("query"):
                from .tools_ext import play_video             # never a blind pick: the user chooses from the top results
                out = json.loads(await play_video(slots["query"], device="phone" if route == "tool:open_on_phone" else "desktop"))
                replies.append(out["message"])
            elif route == "tool:open_on_phone":
                if not phone.status()["online"]:
                    replies.append(json.loads(mcp_tools.do_on_device(device="phone", instruction=c["text"])).get("note", "Queued for your phone."))
                else:
                    app = slots.get("app") or ""
                    play = bool(slots.get("play"))      # decided by the intent layer (model), not by app/word lists
                    opened = await mcp_tools.open_on_phone(app=app, search="" if play else slots.get("query") or "")
                    replies.append(opened)
                    if play and opened.startswith("Opened "):
                        media_instruction = (c["text"] + f"\n{app} is already open. Read the screen and start playing the best match"
                                             + (f" for “{slots['query']}”" if slots.get("query") else "")
                                             + "; if no topic was given, pick something playable from what is shown.")
                        media_plan = Plan(language=language or "en-IN", intent_english=c["text"],
                                          steps=[PlanStep(id="s1", agent="phone", title=f"Play on {app}",
                                                          instruction=media_instruction)])
                        media = supervisor.submit(c["text"], source="media", language=language, origin_device=device or None,
                                                  target_device="phone", plan=media_plan, session_id=session_id)
                        task_ids.append(media["id"])
                    if not mixed and source != "voice":
                        replies.append(engage("phone"))
            elif route == "tool:open_on_laptop":
                app = slots.get("app")
                url = DESKTOP_SITES.get(app)
                simple_open = url and not slots.get("query") and not slots.get("play")
                if app == "youtube" and desktop_links_on_client and not simple_open:
                    desktop_media.append(asyncio.create_task(mcp_tools.youtube_link(
                        slots.get("query") or "", bool(slots.get("play")),
                    )))
                    replies.append("Opening YouTube on your PC.")
                elif simple_open and desktop_links_on_client:
                    desktop_urls.append(url)
                    replies.append(f"Opening {'YouTube' if app == 'youtube' else app} on your laptop.")
                elif simple_open and settings.app_env != "production":
                    replies.append(mcp_tools.send_link_to_laptop(url))
                elif mixed and app == "youtube" and devices.is_online("desktop"):
                    replies.append(mcp_tools.send_link_to_laptop(url))
                    if slots.get("play") or slots.get("query"):
                        background.append(asyncio.create_task(mcp_tools.open_on_laptop(task=c["text"])))
                else:
                    goal = f"Open {app or ''}" + ((f" and start playing the best result for {slots['query']}" if slots.get("play")
                                                   else f" and search for {slots['query']}") if slots.get("query") else "")
                    background.append(asyncio.create_task(mcp_tools.open_on_laptop(task=goal.strip())))
                    replies.append(f"Opening {slots.get('app') or 'it'} on your laptop.")
                if not mixed and source != "voice" and devices.is_online("desktop"):
                    replies.append(engage("desktop"))
            elif route == "tool:browse_in_background":
                r = json.loads(mcp_tools.browse_in_background(task=slots.get("task") or c["text"]))
                task_ids.append(r["task_id"])
                replies.append("Working on that in the background — I'll report back.")
            elif route == "tool:do_on_device":
                r = json.loads(mcp_tools.do_on_device(device=c["device"] or "desktop", instruction=c["text"]))
                task_ids.append(r["task_id"])
                replies.append(r.get("note") or f"Started on your {r['device']}.")
            elif route == "tool:whats_due":
                due = json.loads(mcp_tools.whats_due(days=7))["due"]
                replies.append("Coming up: " + "; ".join(d["what"] for d in due[:4]) if due else "Nothing due in the next week.")
            elif route == "tool:ask_memory":
                from . import memory_ask
                replies.append((await memory_ask.ask(c["text"], language or "en-IN"))["answer"])
            elif route == "tool:recall_turn":
                role = slots["role"]
                turns = sessions.transcript(session_id)
                if turns and turns[-1]["role"] == "user" and turns[-1]["text"] == text:
                    turns = turns[:-1]
                previous = next((turn["text"] for turn in reversed(turns) if turn["role"] == role), "")
                replies.append(previous and (("You said: " if role == "user" else "I said: ") + previous)
                               or "I don't have an earlier turn from that speaker in this conversation.")
            elif route == "tool:remember":
                import re as _re
                fact = _re.sub(r"^\s*(please\s+)?(remember( that| this)?|note( that| this)?|save this|gurthu pettuko|"
                               r"gurtupettuko|yaad rakh(na|o)?)[\s,:-]*", "", c["text"], flags=_re.I).strip() or c["text"]
                replies.append(mcp_tools.remember(fact=fact))
            elif route == "tool:search_web":
                hits = json.loads(await mcp_tools.search_web(query=slots.get("query") or c["text"]))
                if isinstance(hits, dict):                  # current shape: {"answer": ..., "results": [{"snippet": ...}]}
                    rows = hits.get("results") or []
                    first = hits.get("answer") or (rows[0].get("snippet") if rows else "")
                else:                                       # older shape: a plain list of hits
                    first = hits[0].get("snippet") if hits else ""
                replies.append(first or "I couldn't find anything on that.")
            elif route == "tool:answer_approval":
                # The card in front of the person is the one their words resolve ("I approved it", "always approve").
                replies.append(approvals.answer_latest(c["intent"] == "approve", c["text"]))
            elif route == "tool:world_news":
                from .tools_ext import world_news
                news = json.loads(await world_news("major world news today"))
                items = news.get("results", [])
                replies.append(news.get("answer") or " ".join(
                    f"{item['source']} reports: {item['title']}." for item in items[:3]
                ) or "I couldn't retrieve current headlines. Try again in a moment.")
            elif route == "tool:cancel":
                from . import instant
                replies.append(await instant.stop_running())    # says "Stopped" only when a task really stopped
            elif route == "tool:run_pending":
                replies.append(run_pending(c["device"] or device or devices.active() or "desktop"))
            elif route == "tool:list_pending":
                from . import knowledge
                items = knowledge.prioritized(c["device"] or device or None)
                replies.append("Nothing pending." if not items else "Pending, most important first: " + "; ".join(
                    f"{i + 1}. {x['title']}" + (f" ({', '.join(x['why'][:2])})" if x["why"] else "") for i, x in enumerate(items[:5])))
            elif route == "reply":
                kind = (c.get("slots") or {}).get("kind", "greeting")
                spoken = source == "voice"
                replies.append({"thanks": "Anytime, boss." if spoken else "Anytime.",
                                "night": "Good night, boss." if spoken else "Good night."}.get(
                    kind, "Hi, boss. What can I do for you?" if spoken else "Hi! What can I do for you?"))
            else:
                plan_parts.append(c)
        except Exception as e:
            log.exception("rule route %s failed", c.get("route") or c.get("intent"))
            replies.append(_friendly(e))
    plan_task = None
    if plan_parts:
        instruction = " and ".join(c["text"] for c in plan_parts)
        if len(plan_parts) == 1 and plan_parts[0]["intent"] == "email_summary":
            digest = mcp_tools.summarize_inbox(instruction, language or "en-IN",
                                               source="background" if mixed else source, session_id=session_id)
            if digest.get("status") == "not_connected":      # no mailbox: one sentence now, never a silent background agent
                replies.append(digest["message"])
            else:
                plan_task = digest
        else:
            plan_task = supervisor.submit(instruction, source="background" if mixed else source, language=language,
                                          origin_device=device or None, session_id=session_id,
                                          record_reply=session_id is not None)
        if plan_task:
            task_ids.append(plan_task["id"])
            replies.append("On it — my agents are working on that.")
    if desktop_media:
        desktop_urls.extend(await asyncio.gather(*desktop_media))
    if desktop_urls:
        bus.publish("desktop.handoff", {"urls": desktop_urls, "device": device,
                                        "reason": "Line bar launches links in the PC's browser."},
                    actor="router", session_id=session_id)
    return {"understood": u, "reply": " ".join(r for r in replies if r).strip(), "task_ids": task_ids,
            "plan_task": plan_task, "desktop_urls": desktop_urls}


def run_pending(device: str, limit: int = 6) -> str:
    """'Do all the pending tasks': rank the user's open commitments with their personal weights, say the plan,
    start them (the supervisor runs at most 3 agents at once, the rest wait their turn)."""
    if device == "phone" and devices.pc_only():
        return devices.PC_ONLY_MESSAGE
    from . import knowledge
    from .supervisor import supervisor
    items = knowledge.prioritized(device)[:limit]
    if not items:
        return "You have nothing pending."
    for x in items:
        ctx, origin = "", None
        if x.get("task_id"):
            old = db.get("tasks", "id", x["task_id"])
            if old and old["status"] == "WAITING_DEVICE":
                ctx, origin = (old.get("result") or {}).get("queued_context", ""), old.get("origin_device")
                db.update("tasks", "id", old["id"], {"status": "CANCELLED", "error": "Started via pending run"})
        instr = x["title"] + (f"\n\n(Context from when you asked:\n{ctx or x.get('detail', '')})" if (ctx or x.get("detail")) else "")
        t = supervisor.submit(instr, source="pending", session_id=x.get("session_id"), target_device=device,
                              origin_device=origin)
        knowledge.set_commitment(x["id"], status="running", task_id=t["id"])
    bus.publish("pending.started", {"device": device, "order": [{"title": x["title"], "score": x["score"], "why": x["why"]}
                                                                  for x in items]}, actor="router")
    plan = "; ".join(f"{i + 1}. {x['title']}" + (f" ({x['why'][0]})" if x["why"] else "") for i, x in enumerate(items))
    return f"Doing your {len(items)} pending task(s) in this order: {plan}. I'll ask before anything is sent or paid."


def engage(device: str) -> str:
    """While the user does something (e.g. opened YouTube), quietly start pending work for this device in the
    background — only if the user model allows it."""
    from . import knowledge
    if not (knowledge.user_model().get("preferences") or {}).get("auto_background", True):
        return ""
    items = knowledge.prioritized(device)
    if not items:
        return ""
    msg = run_pending(device, limit=3)
    return "Meanwhile, " + msg[0].lower() + msg[1:]


def record_quick_task(text: str, reply: str, u: dict, device: str, *, session_id: str | None = None,
                      language: str | None = None, source: str = "text", speech: list[str] | None = None) -> dict:
    """Fast-path requests still appear in Activity/trace as a completed task.

    A spoken request gets one short sentence to say out loud (`spoken`) and the whole answer on screen (`details`); the
    sentences that already left while the turn was running are listed too, so the client speaks only the rest."""
    ts = db.now()
    from .voice import spoken_short
    said = spoken_short(reply) if source == "voice" else reply
    result = {"spoken": said, "details_markdown": reply, "agents": [], "artifacts": [], "follow_ups": [],
              "routed": [{k: c[k] for k in ("intent", "route", "device")} for c in u["clauses"]]}
    if speech:
        result["speech"] = [p for p in speech if p in said]
    if source == "voice" and said != reply:
        result["details"] = reply
    t = {"id": db.new_id("task"), "instruction": text, "language": language or "en-IN", "source": "quick", "status": "COMPLETED",
         "plan": {"intent": [c["intent"] for c in u["clauses"]]}, "error": None, "created_at": ts, "updated_at": ts,
         "result": result,
         "session_id": session_id or sessions.current_id(), "origin_device": device or None, "target_device": None}
    db.insert("tasks", t)
    bus.publish("task.completed", t["result"], task_id=t["id"])
    return t
