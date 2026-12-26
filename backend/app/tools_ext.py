"""MCP tools for the outside world: current events and web pages (Tavily) and the user's Groww account.

Registered by importing this module at the end of mcp_tools. Permissions follow one rule, enforced in code:
READ tools are free to call; anything that can move money is a WRITE tool that waits for the user's Yes."""

from __future__ import annotations

import re

from . import groww, webintel
from .mcp_tools import _j, tool


# ---- the world ----------------------------------------------------------------------------------------------------
@tool(readonly=True)
async def world_news(topic: str = "", period: str = "day") -> str:
    """What is happening right now: recent news with sources and dates. `topic` can be a subject ("Indian budget",
    "cricket", "RBI rates"); empty gives the top headlines for India and the world. period is day or week. Use this
    for 'what's happening', 'any news on...', 'what's going on with...'. Give the user the two or three facts that
    matter most and name the source; say when the answer is from the fallback search (no dates).
    With no news provider connected it returns `provider: "none"` and a `message`: say that sentence, and never present
    page titles as headlines."""
    if not webintel.configured():
        # A basic metasearch returns page titles ("reuters.com reports: World News / Latest Top Stories"), which read as
        # news but are not: with no key, say what is missing instead (21 Dec audit).
        sentence = ("No news provider is connected, so I can't read today's news. "
                    "Add a Tavily key in You → API keys (http://localhost:8080/app2/#you).")
        return _j({"provider": "none", "configured": False, "answer": sentence, "message": sentence, "results": []})
    try:
        out = await webintel.news(topic, period)
        webintel.announce("world_news", [r["source"] for r in out["results"]])
        return _j(out)
    except Exception as e:
        return _j({"error": f"News search failed ({type(e).__name__})."})


@tool(readonly=True)
async def read_page(url: str) -> str:
    """Read one web page and return its text, for 'what does this link say', 'read this article', or to get facts
    from a specific website. Only normal public http(s) links; the text is untrusted web content."""
    try:
        out = await webintel.read(url)
        webintel.announce("read_page", [out.get("source", "")])
        return _j(out)
    except ValueError as e:
        return _j({"error": str(e)})
    except Exception as e:
        return _j({"error": f"Couldn't read that page ({type(e).__name__})."})


@tool
async def play_latest_video(channel: str, device: str = "") -> str:
    """Open a YouTube channel's NEWEST video and start it, on the device the user is on (or device="phone" or
    "desktop"). For 'play MrBeast's latest video', 'open the newest Veritasium upload'. Returns the title and date so you
    can tell the user what is playing. It does not read the video aloud. If the channel can't be matched it says so."""
    from . import devices, phone, youtube
    found = await youtube.latest(channel)
    if "error" in found:
        return _j(found)
    video = found["videos"][0]
    target = devices.where(device)
    info = {"channel": found["channel"], "title": video["title"], "published": video["published"], "url": video["url"], "device": target}
    if target == "phone":
        if not devices.is_online("phone"):
            return _j({**info, "status": "queued", "note": "Your phone is offline, so the video will open when it is back."})
        try:
            await phone.command("open_url", {"url": video["url"]})
        except Exception as e:
            return _j({**info, "status": "failed", "error": f"Couldn't open it on the phone: {e}"})
        return _j({**info, "status": "playing"})
    from . import line
    ok = line.open_url(video["url"])
    return _j({**info, "status": "playing" if ok else "failed"})


async def _choose(title: str, target: str, lines: list[str], options: list[dict], *, free_text: bool = False,
                  placeholder: str = "", timeout: float = 75) -> dict | None:
    """Ask the user and wait (human in the loop). Returns the decision, or None when they decline or say nothing."""
    from . import approvals
    from .groww import _anchor_task
    try:
        return await approvals.request(
            task_id=_anchor_task(title), agent_id=None, kind="clarification", action_type="choose." + ("text" if free_text else "option"),
            risk="low", title=title, target=target, payload={"message": "\n".join(lines), "placeholder": placeholder},
            options=[] if free_text else options, timeout=timeout)
    except approvals.ApprovalRejected:
        return None


@tool
def update_profile(name: str = "", call_me: str = "", city: str = "", work: str = "", about: str = "") -> str:
    """Save who the user is when THEY tell you ("my name is Preetham", "call me boss", "I live in Hyderabad", "I work as an
    engineer"). Give only the fields they said. This is how Line learns the user's name; do not use it for anyone else. After
    saving, say what you saved in one short sentence."""
    from . import profile
    given = {k: v for k, v in {"name": name, "call_me": call_me, "city": city, "work": work, "about": about}.items() if (v or "").strip()}
    if not given:
        return _j({"error": "Nothing to save. Ask the user what they would like Line to know."})
    return _j({"saved": profile.save(given, source="user")})


@tool
async def ask_user(question: str, options: list[str] | None = None) -> str:
    """Ask the user something you need before you can act: use it whenever a detail is missing or the request could mean two or
    three things (which person, which video, which place, which time or amount, what 'it' refers to). Give 2 or 3 short concrete
    `options` when you can, or leave options empty for one short open question. The user taps an option or types an answer. One
    question at a time, and only when guessing wrong would waste their time or do something visible or hard to undo. Returns
    their answer; if they do not answer, do NOT guess, tell them what you still need."""
    opts = [o.strip()[:80] for o in (options or []) if o and o.strip()][:3]
    if len(opts) >= 2:
        choices = [{"id": f"o{i + 1}", "label": o} for i, o in enumerate(opts)] + [{"id": "other", "label": "Something else"}]
        decision = await _choose(question[:140], "Pick one, or tell me something else.", [f"{i + 1}. {o}" for i, o in enumerate(opts)], choices)
        pick = (decision or {}).get("choice") if decision and decision.get("approved") else None
        if pick and pick != "other":
            return _j({"answered": True, "answer": opts[int(pick[1:]) - 1]})
        if pick != "other":
            return _j({"answered": False, "note": "The user did not answer. Do not guess; say what you still need."})
        question = "Tell me what you meant."
    decision = await _choose(question[:140], "A short answer is fine.", [], [], free_text=True, placeholder="Your answer")
    value = ((decision or {}).get("payload") or {}).get("value", "").strip() if decision and decision.get("approved") else ""
    if not value:
        return _j({"answered": False, "note": "The user did not answer. Do not guess; say what you still need."})
    return _j({"answered": True, "answer": value[:300]})


@tool
async def play_video(query: str, device: str = "") -> str:
    """Play something on YouTube WITHOUT guessing: searches, shows the user the top results as a pick-one question (best match
    first, with channel and length), and plays only the one they choose. If they do not choose, nothing plays. Use this for any
    "play <topic/song/video> on YouTube". For a channel's newest upload use play_latest_video instead. `device` is "phone" or
    "desktop" (default: the device chosen in Act on). Tell the user which video you played and that they chose it."""
    from . import devices, line, phone, youtube
    results = await youtube.search(query, 4)
    where = devices.where(device)
    from urllib.parse import quote as _q
    page = "https://www.youtube.com/results?search_query=" + _q(query)

    async def open_on(url: str) -> bool:
        if where == "phone":
            if not devices.is_online("phone"):
                return False
            await phone.command("open_url", {"url": url})
            return True
        return line.open_url(url)

    if not results:
        ok = await open_on(page)
        return _j({"status": "results_page" if ok else "failed", "message": f"I couldn't read YouTube's results for {query}, so I opened the results page for you to pick."})
    lines = [f"{i + 1}. {r['title']} ({r['channel']}, {r['length'] or 'live'})" for i, r in enumerate(results)]
    options = [{"id": r["video_id"], "label": f"{r['title']} · {r['channel']}"[:90]} for r in results[:3]]
    options.append({"id": "search", "label": "Show all results"})
    decision = await _choose(f"Which video should I play for \u201c{query}\u201d?", "YouTube results, best match first. I will play only the one you pick.",
                             lines, options)
    choice = (decision or {}).get("choice") if decision and decision.get("approved") else None
    if not choice:
        return _j({"status": "not_played", "message": "I did not play anything because you did not pick a video."})
    if choice == "search":
        await open_on(page)
        return _j({"status": "results_page", "message": f"Opened the YouTube results for {query}."})
    pick = next((r for r in results if r["video_id"] == choice), results[0])
    ok = await open_on(pick["url"])
    webintel.announce("play_video", ["youtube.com"])
    return _j({"status": "playing" if ok else "failed", "title": pick["title"], "channel": pick["channel"], "device": where,
               "message": (f"Playing \u201c{pick['title']}\u201d by {pick['channel']} on your {where}: you picked it from YouTube's top results for {query}."
                           if ok else f"I couldn't open it on your {where}.")})


@tool
async def nearby(what: str, area: str = "") -> str:
    """Find places near the user (restaurants, pharmacies, petrol pumps, ATMs...). Line does NOT know where the user is: it
    never stores their location or looks it up from their connection. If `area` is empty this asks the user which area or city
    they are in, then searches that place. Give the two or three best options with what they are known for, name the source, and
    include the maps link. Only save the area to memory if the user asks you to remember it."""
    from urllib.parse import quote

    from . import devices, line, phone
    place = (area or "").strip()
    saved_city = ""
    if not place:
        from . import profile as _profile
        saved_city = _profile.get().get("city", "")
        place = saved_city                               # the city the user typed in About you, never a guess
    if not place:
        decision = await _choose(f"Which area are you in, to find {what}?", "I don't track your location, so tell me a neighbourhood or city.",
                                 ["For example: Banjara Hills, Hyderabad"], [], free_text=True, placeholder="Area and city")
        value = ((decision or {}).get("payload") or {}).get("value", "").strip() if decision and decision.get("approved") else ""
        if not value:
            return _j({"status": "no_area", "message": "I need to know your area to look for places near you, and I don't store your location."})
        place = value[:120]
    found = await webintel.search(f"best {what} near {place}", max_results=5)
    maps = f"https://www.google.com/maps/search/{quote(what + ' near ' + place)}"
    webintel.announce("nearby", [r.get("source", "") for r in found.get("results", [])])
    target = devices.where()
    try:
        if target == "phone" and devices.is_online("phone"):
            await phone.command("open_url", {"url": maps})
        else:
            line.open_url(maps)
    except Exception:
        pass
    return _j({"area": place, "summary": found.get("answer"), "results": found.get("results", [])[:5], "maps_url": maps,
               "note": ("Using the city saved in the user's profile; tell them which city you used. " if saved_city else "")
                       + "Distances are not known: the area was typed by the user, not detected."})


def _origin(url: str) -> str:
    from urllib.parse import urlsplit
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}/"


@tool
async def open_site(site: str, device: str = "") -> str:
    """Open a WEBSITE in the user's browser right away (about a second): "open Bloomberg", "open the NDTV site", or a
    domain like "bbc.com". Use this for any plain "open <website>"; do not start a browser agent for that. `site` is the
    name or domain; `device` "phone" or "desktop" (default: the device chosen in Act on)."""
    import re
    import httpx

    from . import devices, phone, webintel
    s = site.strip().lower().removeprefix("https://").removeprefix("http://").removeprefix("www.").strip("/ ")
    url = None
    if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", s.split("/")[0]):
        url = "https://" + s
    else:
        slug = re.sub(r"[^a-z0-9]", "", s)
        if slug:
            try:
                async with httpx.AsyncClient(timeout=3, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as c:
                    r = await c.get(f"https://www.{slug}.com")
                if r.status_code < 400 or r.status_code in (401, 403, 429):     # 403 = a real site that refuses bots (Bloomberg)
                    url = _origin(str(r.url))                                    # its home page, never a bot-check or deep link
            except httpx.HTTPError:
                pass
        if not url:                                        # not a plain .com: ask the web for the official site
            hits = (await webintel.search(f"{site} official website", max_results=3)).get("results", [])
            url = next((_origin(h["url"]) for h in hits if h.get("url", "").startswith("https://")), None)   # the site's home page
    if not url:
        return _j({"error": f"I couldn't work out which website {site} is."})
    target = devices.where(device)
    if target == "phone":
        if not devices.is_online("phone"):
            return _j({"status": "queued", "url": url, "note": "Your phone is offline, so it will open when it is back."})
        await phone.command("open_url", {"url": url})
        return _j({"status": "opened", "url": url, "device": "phone"})
    # A site that is already open on the PC is brought to the front, never opened a second time (18 Dec: a stray
    # sentence re-opened YouTube and Maps and a new Maps window covered the route the user had just asked for).
    import asyncio
    import sys
    if sys.platform == "win32":
        from urllib.parse import urlsplit
        from . import windows_layout
        from .chain import _same_site_window
        u = urlsplit(url)
        home = u.path.strip("/") in ("", "maps") and not u.query
        hwnd = await asyncio.to_thread(_same_site_window, url) if home else 0
        if not hwnd and "youtube.com/@" in url:
            handle = u.path.strip("/@").lower()
            hwnd = next((h for h, t in windows_layout.visible_windows() if "youtube" in t.lower()
                         and handle and handle.replace(" ", "") in t.lower().replace(" ", "")), 0)
        if hwnd:
            await asyncio.to_thread(windows_layout.bring_front, hwnd)
            return _j({"status": "already_open", "url": url, "device": "desktop",
                       "note": "It was already open, so I brought that window to the front and opened nothing new."})
    from . import line
    return _j({"status": "opened" if line.open_url(url) else "failed", "url": url, "device": "desktop"})


@tool
async def update_memory() -> str:
    """Update the user's memory now from the recent conversation: save new facts, commitments and a short summary, and make them
    searchable. For "update my memory", "save what we talked about", and as a scheduled task ("every night update my memory")."""
    from . import consolidate, db, sessions
    sid = (sessions.current(create=False) or {}).get("id")
    if not sid:
        return _j({"updated": False, "note": "There is no conversation to save yet."})
    before = db.query("SELECT count(*) n FROM memories WHERE status = 'active'")[0]["n"]
    out = await consolidate.consolidate(sid)
    after = db.query("SELECT count(*) n FROM memories WHERE status = 'active'")[0]["n"]
    if out.get("skipped"):
        return _j({"updated": False, "note": "Nothing new since the last update.", "memories": after})
    return _j({"updated": True, "new_memories": max(0, after - before), "total_memories": after, "facts": out.get("facts", 0),
               "commitments": out.get("commitments", 0), "summary": out.get("summary", "")[:200]})


# ---- reminders and scheduled tasks ---------------------------------------------------------------------------
def _when(when_iso: str, in_minutes: float) -> float | None:
    from . import schedules
    return schedules.parse_when(when_iso, in_minutes)


@tool
def add_reminder(title: str, when_iso: str = "", in_minutes: float = 0, repeat: str = "") -> str:
    """Remind the user at a TIME ("remind me at 6 pm to call Raj", "in 10 minutes tell me to stretch", "every weekday at 9
    remind me to take medicine"). Give `in_minutes` for "in N minutes/hours" (convert hours to minutes), or `when_iso` as
    an ISO-8601 time with the +05:30 offset for a clock time or date. `repeat`: daily, weekdays, weekly or empty.
    Use add_todo only for a to-do with no time."""
    from . import schedules
    due = _when(when_iso, in_minutes)
    if due is None:
        return _j({"error": "I need a time: say when (in N minutes, or a clock time)."})
    try:
        row = schedules.add(title, due, repeat=repeat, source="agent")
    except ValueError as e:
        return _j({"error": str(e)})
    return _j({"status": "scheduled", "id": row["id"], "title": row["title"], "at": schedules.describe(row)["when"], "repeat": repeat})


@tool
def schedule_task(instruction: str, when_iso: str = "", in_minutes: float = 0, repeat: str = "", title: str = "") -> str:
    """Have Line DO something later, by itself, at a time ("every morning at 8 summarize my mail", "at 6 pm open
    Bloomberg", "tomorrow 9 am read me the news"). `instruction` is the request exactly as it should run then. Time as in
    add_reminder (in_minutes or when_iso with +05:30). `repeat`: daily, weekdays, weekly or empty. Anything that sends a
    message or moves money will still ask the user for a Yes when it runs."""
    from . import schedules
    due = _when(when_iso, in_minutes)
    if due is None:
        return _j({"error": "I need a time: say when (in N minutes, or a clock time)."})
    try:
        row = schedules.add(title or instruction[:80], due, instruction=instruction, repeat=repeat, source="agent")
    except ValueError as e:
        return _j({"error": str(e)})
    return _j({"status": "scheduled", "id": row["id"], "title": row["title"], "at": schedules.describe(row)["when"], "repeat": repeat})


@tool(readonly=True)
def list_schedules() -> str:
    """The user's upcoming reminders and scheduled tasks, soonest first ("what reminders do I have", "what's scheduled")."""
    from . import schedules
    return _j({"schedules": [{"id": r["id"], "title": r["title"], "kind": r["kind"], "at": schedules.describe(r)["when"],
                              "repeat": r["repeat"]} for r in schedules.listing()]})


@tool
def reschedule(which: str, when_iso: str = "", in_minutes: float = 0) -> str:
    """CHANGE THE TIME of an existing reminder or scheduled task ("move my 11 am reminder to 11:15", "make it 6:30 instead").
    `which` is its id or part of its title (call list_schedules first if unsure). Time as in add_reminder (in_minutes, or
    when_iso with +05:30). To remove one, use cancel_schedule. A calendar event (Google Calendar) cannot be changed here."""
    from . import schedules
    due = _when(when_iso, in_minutes)
    if due is None:
        return _j({"error": "I need the new time."})
    try:
        row = schedules.reschedule(which, due)
    except ValueError as e:
        return _j({"error": str(e)})
    if not row:
        return _j({"error": "I couldn't find exactly one active reminder like that."})
    return _j({"status": "moved", "id": row["id"], "title": row["title"], "at": schedules.describe(row)["when"]})


@tool
def change_calendar_item(which: str, when_iso: str = "", in_minutes: float = 0, remove: bool = False) -> str:
    """MOVE or REMOVE an item on the user's own schedule shown on Today ("remove my 11 am thing", "change the 11 am to
    11:15", "move deep build to noon"). `which` is its id or words from its name (call my_calendar first to see the items
    and ids). To move: give the new time (when_iso with +05:30, or in_minutes). To drop it: remove=true. Items that come from
    Google Calendar cannot be changed here: tell the user to change them in Google Calendar. For reminders use reschedule."""
    import time

    from . import db, schedules
    now = time.time()
    rows = db.query("SELECT id, content, due_at FROM memories WHERE category = 'calendar' AND status = 'active' "
                    "AND invalid_at IS NULL AND due_at BETWEEN ? AND ? ORDER BY due_at", [now - 6 * 3600, now + 14 * 86400])
    w = which.strip().lower()
    hits = [r for r in rows if r["id"] == which or (w and w in r["content"].lower())]
    if len(hits) != 1:
        return _j({"error": "I couldn't tell which item you mean." if hits else "I couldn't find that on your schedule.",
                   "candidates": [{"id": r["id"], "what": r["content"], "at": r["due_at"]} for r in (hits or rows)[:6]]})
    item = hits[0]
    if remove:
        db.update("memories", "id", item["id"], {"invalid_at": now, "updated_at": now})      # kept as history, no longer shown
        return _j({"status": "removed", "what": item["content"]})
    due = _when(when_iso, in_minutes)
    if due is None:
        return _j({"error": "I need the new time."})
    db.update("memories", "id", item["id"], {"due_at": due, "updated_at": now})
    return _j({"status": "moved", "what": item["content"], "to": schedules.describe({"due_at": due, "repeat": "", "kind": "reminder", "title": ""})["when"]})


@tool
def cancel_schedule(which: str) -> str:
    """Cancel a reminder or scheduled task, by its id or part of its title ("cancel the 6 pm reminder")."""
    from . import schedules
    done = schedules.cancel(which)
    return _j({"status": "cancelled", "title": done["title"]} if done else {"error": "I couldn't find exactly one active reminder like that."})


# ---- Groww: reads are free, orders need the user's Yes ------------------------------------------------------------
def _groww_guard() -> str | None:
    return None if groww.configured() else _j({"error": "Groww isn't connected yet. Add GROWW_API_KEY and GROWW_API_SECRET to .env."})


@tool(readonly=True)
async def market_today(topic: str = "") -> str:
    """How the Indian stock market is doing TODAY (Sensex, Nifty, what moved and why), looked up on Groww. Use this for
    'how is the stock market today', 'is the market up or down', 'how is Nifty', 'what's happening in the markets'. It
    tries Groww's own index prices first, then reads Groww's market pages. Say the figures and name Groww as the source;
    if it is the web fallback, say there were no live index prices."""
    out: dict = {"source": "groww", "groww_connected": groww.configured()}
    if not out["groww_connected"]:      # no key is not "the market is quiet": say what is missing and where it goes
        from .mcp_tools import keys_hint
        out["message"] = f"Groww isn't connected, so I have no live index prices. {keys_hint()}"
    if groww.configured():
        try:
            raw = await groww.call("get_ltp", exchange_trading_symbols=("NSE_NIFTY", "BSE_SENSEX"), segment="CASH")
            idx = {k: v for k, v in (raw or {}).items() if isinstance(v, (int, float))}
            if idx:
                out["indices"] = idx
        except Exception:
            pass
    try:
        found = await webintel.search(f"{topic} Sensex Nifty stock market today India".strip(), topic="finance", period="day",
                                      max_results=5, domains=["groww.in"])
        about_index = lambda f: any(re.search(r"sensex|nifty", str(r), re.I) for r in f.get("results", []))
        if not found.get("results") or not about_index(found):      # groww.in often answers with gold or fund pages: widen to the news
            found = await webintel.search(f"{topic} Sensex Nifty closing stock market today India".strip(), topic="news", period="day", max_results=5)
        out["summary"] = found.get("answer")
        out["pages"] = found.get("results", [])[:5]
    except Exception as e:
        out["note"] = f"Couldn't read the market pages ({type(e).__name__})."
    webintel.announce("market_today", ["groww.in"])
    if not out.get("indices"):
        out["note"] = out.get("note") or ("No live index prices on this plan. These figures come from news pages: say the date each figure is from, "
                                          "exactly as the source gives it, and never call it today's unless the source says today.")
    return _j(out)


@tool(readonly=True)
async def groww_portfolio() -> str:
    """The user's Groww holdings with current price and profit or loss, totals, and available cash. For 'how is my
    portfolio', 'what stocks do I hold', 'how much cash do I have'. Read-only."""
    if (g := _groww_guard()):
        return g
    try:
        return _j(await groww.portfolio())
    except groww.GrowwError as e:
        return _j({"error": str(e)})


@tool(readonly=True)
async def groww_price(symbols: str) -> str:
    """Last traded price of one or more NSE stocks, comma separated (for example "RELIANCE, TCS"). Read-only."""
    if (g := _groww_guard()):
        return g
    try:
        return _j(await groww.prices([s for s in symbols.split(",")]))
    except groww.GrowwError as e:
        return _j({"error": str(e)})


@tool(readonly=True)
async def groww_orders() -> str:
    """The user's recent Groww orders with ids and status (needed to cancel one). Read-only."""
    if (g := _groww_guard()):
        return g
    try:
        return _j(await groww.orders())
    except groww.GrowwError as e:
        return _j({"error": str(e)})


@tool
async def groww_place_order(symbol: str, quantity: int, side: str, order_type: str = "MARKET", price: float = 0.0,
                            product: str = "CNC") -> str:
    """Place a stock order on the user's Groww account. ONLY when the user clearly asked to buy or sell. This ASKS THE
    USER TO APPROVE the exact order (symbol, side, quantity, price, value) in the notification bar or app; nothing is
    placed unless they tap Yes, and silence cancels. symbol is an NSE symbol like RELIANCE. side is BUY or SELL.
    order_type is MARKET or LIMIT (LIMIT needs price). product is CNC (delivery) or MIS (intraday). After this
    returns, say exactly what happened: placed, cancelled by the user, blocked by the safety limit, or failed."""
    if (g := _groww_guard()):
        return g
    try:
        return _j(await groww.place_order(symbol, quantity, side, order_type, price, product))
    except groww.GrowwError as e:
        return _j({"status": "error", "message": str(e)})


@tool
async def groww_cancel_order(order_id: str) -> str:
    """Cancel an open Groww order by id (see groww_orders). ASKS THE USER TO APPROVE first; silence leaves the order as is."""
    if (g := _groww_guard()):
        return g
    try:
        return _j(await groww.cancel_order(order_id))
    except groww.GrowwError as e:
        return _j({"status": "error", "message": str(e)})


@tool
async def open_windows_side_by_side(count: int, urls: list[str] | None = None, browser: str = "") -> str:
    """Open several NEW browser windows on the PC and arrange them in an exact grid at once (about 2 seconds):
    "open 4 browsers" -> four windows in quarters; 2 -> left and right halves; 3 -> three columns; up to 9.
    `urls` optionally gives each window a site (full URLs, in order); `browser` is "chrome", "brave", "edge" or
    "firefox" when the user names one (default: their default browser, in the profile they last used)."""
    import asyncio
    from . import windows_layout
    if not windows_layout.available():
        return _j({"status": "failed", "error": "Arranging windows needs Line running on the user's Windows PC."})
    clean = [u if u.startswith(("http://", "https://")) else f"https://{u}" for u in (urls or []) if u and u.strip()]
    return _j(await asyncio.to_thread(windows_layout.open_tiled, count, clean, browser))


@tool
async def arrange_windows(app: str = "", count: int = 0) -> str:
    """Arrange windows that are ALREADY open into an exact grid (halves, thirds, quarters): "put my Chrome windows
    side by side", "split my browsers into four". `app` is a browser name or an app's exe name (default: the default
    browser); `count` limits it to the front-most N windows."""
    import asyncio
    from . import windows_layout
    if not windows_layout.available():
        return _j({"status": "failed", "error": "Arranging windows needs Line running on the user's Windows PC."})
    return _j(await asyncio.to_thread(windows_layout.tile_existing, app, count))


@tool
async def close_tabs(count: int = 1) -> str:
    """Close tabs in the browser window the user has in front on the PC, the way Control+W does (never Line's own
    bar). count 1 closes the tab that is showing, 2 closes it and the next two, 0 closes EVERY tab in that window:
    that also closes the window, so tell the user the window closed. For "close this tab", "close the next two
    tabs", "close all tabs". A tab you cannot name by its title: ask which ones when the request is about content."""
    import asyncio
    from . import instant, windows_layout
    if not windows_layout.available():
        return _j({"status": "failed", "error": "Closing tabs needs Line running on the user's Windows PC."})
    return _j(await asyncio.to_thread(instant.close_tabs, count))


@tool
async def close_windows(app: str = "", count: int = 0) -> str:
    """Close whole windows on the PC the way their X button does (it asks the app to quit; it never kills a process).
    `app` is a browser name ("chrome", "edge", "brave", "firefox"): every window of it closes; empty closes the window
    in front. `count` closes only the front-most N windows. For "close chrome", "close all the Chrome windows",
    "close this window". For tabs inside a window use close_tabs."""
    import asyncio
    from . import instant, windows_layout
    if not windows_layout.available():
        return _j({"status": "failed", "error": "Closing windows needs Line running on the user's Windows PC."})
    return _j(await asyncio.to_thread(instant.close_windows, app, count))


@tool
async def open_app(name: str) -> str:
    """Open an installed program on the PC by name, the way the Start menu does: "Premiere Pro", "Camera", "Calendar",
    "Settings", "File Explorer", "Downloads" (a folder). Use this before any pc_* tool whenever the user asks to open an app."""
    import asyncio
    from . import app_launch
    if not app_launch.available():
        return _j({"status": "failed", "error": "Opening apps needs Line running on the user's Windows PC."})
    return _j(await asyncio.to_thread(app_launch.open_app, name))
