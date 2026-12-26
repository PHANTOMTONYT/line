"""Chained spoken commands, handled by rules with no model (a second or two for the whole sentence):

    "Hey Line, open YouTube, GitHub and Maps, open the calculator and search 30 plus 44, and open Zomato on my phone"

The sentence is split into clauses at "and / then / next / ," that is followed by a verb. Clauses run on three tracks at
once: websites (tiled in one grid), PC apps (one after another, so the calculator is open before it is typed into) and
phone actions. Anything this file cannot map to a site, app or phone action is reported back, not guessed; when no
clause is understood it returns None and the normal router and agent take the request.
"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
import time
from urllib.parse import quote_plus

log = logging.getLogger("line.chain")

# "a line." too: the speech recognizer often writes a spoken "Hey Line" that way (18 Dec test). Only with the stop or
# comma straight after it, so "a line of code" is not a wake phrase.
WAKE = re.compile(r"^\s*(?:(?:hey|hi|hello|ok|okay|yo|hai|hay)[\s,.!]*(?:line|lion|lyne|lines|lain|friday)\b|a\s+line\s*[.,!]|line\s*,)[,.!:\s]*", re.I)
_VERB = r"(?:open|launch|start|play|search|look up|look for|go to|take me to|show me|bring up|find|google)"
_PHONE_LEAD = r"(?:(?:on|in)\s+(?:my\s+|the\s+)?(?:phone|mobile)[,\s]+)?"
_SPLIT = re.compile(r"\s*(?:[,;]\s*(?:and\s+then\s+|and\s+|then\s+|next\s+)?|\b(?:and then|and also|and next|and after that|after that|"
                    rf"afterwards|then|next|also|and)\b[\s,]*)(?=\b{_PHONE_LEAD}{_VERB}\b)", re.I)
_ON_PHONE = re.compile(r"\s*\b(?:on|in|to)\s+(?:my\s+|the\s+)?(?:phone|mobile)\b[,\s]*|\bmy\s+(?:phone|mobile)\b", re.I)
_OPEN = re.compile(r"^(?:please\s+)?(?:open|launch|start|bring up|go to|take me to|show me)\s+(?:up\s+)?(.+)$", re.I)
_PLAY = re.compile(r"^(?:please\s+)?play\s+(.+?)(?:\s+(?:on|in)\s+(youtube|spotify))?$", re.I)
_SEARCH_VERB = re.compile(r"^(?:please\s+|can\s+you\s+|could\s+you\s+)*(?:search|look\s+up|look\s+for|find|google)\b[\s,]*", re.I)
_WEB_NOUN = re.compile(r"^(?:(?:on|in|over|across)\s+)?(?:the\s+)?(?:web|internet|online|net)\b[\s,]*", re.I)
_FOR_WORD = re.compile(r"^for\b[\s,]*", re.I)
_TRAILING_WEB = re.compile(r"[\s,]*(?:(?:on|in|over|across)\s+)?(?:the\s+)?(?:web|internet|online|net)\b[\s.!?]*$", re.I)
_SEARCH_SITE = re.compile(r"^(.*?)[\s,]+(?:on|in|at)\s+(youtube|google|maps|google\s+maps|amazon|flipkart|spotify|github)\b[\s.!?]*$", re.I)
SEARCH_URL = {"youtube": "https://www.youtube.com/results?search_query={q}", "google": "https://www.google.com/search?q={q}",
              "maps": "https://www.google.com/maps/search/{q}", "google maps": "https://www.google.com/maps/search/{q}",
              "amazon": "https://www.amazon.in/s?k={q}", "flipkart": "https://www.flipkart.com/search?q={q}",
              "spotify": "https://open.spotify.com/search/{q}", "github": "https://github.com/search?q={q}"}
_MOVE = re.compile(r"^(?:please\s+)?(?:move|put|place|snap|shift|send|drag|keep)\s+(?:the\s+|my\s+)?(.+?)\s+(?:window\s+)?(?:to|in|into|on|at)\s+(?:the\s+)?(.+)$", re.I)
PREFER_APP = {"whatsapp", "spotify", "chatgpt", "claude", "netflix"}      # the desktop app wins when it is installed


_NICE = {"youtube": "YouTube", "github": "GitHub", "github link": "GitHub", "github repo": "GitHub", "line github": "GitHub", "chatgpt": "ChatGPT", "linkedin": "LinkedIn", "whatsapp": "WhatsApp",
         "gmail": "Gmail", "maps": "Maps", "x": "X", "vs code": "VS Code", "premiere pro": "Premiere Pro", "premiere": "Premiere Pro",
         "capcut": "CapCut"}


def _nice(name: str) -> str:
    return _NICE.get(name.strip().lower(), name.strip().title())


def is_move(text: str) -> bool:
    m = _MOVE.match(strip_wake(text).strip(" .!?,;"))
    return bool(m)


def strip_wake(text: str) -> str:
    return WAKE.sub("", text or "", count=1).strip()


def search_parts(clause: str) -> tuple[str, str, bool] | None:
    """(query, site, said_a_web_word) from 'search the web for line agent harness' -> ('line agent harness', '', True).

    The words that asked for a search are not part of the query: 'the web', the 'for' after it, 'online' at either end.
    They used to be searched for verbatim (21 Dec: google.com/search?q=the+web+for+line+agent+harness)."""
    c = clause.strip().strip(" .!?,;")
    m = _SEARCH_VERB.match(c)
    if not m:
        return None
    rest, on_web = c[m.end():], False
    while True:                                  # "the web", "for", "online" in whatever order the person said them
        for pat in (_WEB_NOUN, _FOR_WORD):
            shorter = pat.sub("", rest, count=1)
            if shorter != rest:
                on_web = on_web or pat is _WEB_NOUN
                rest = shorter
                break
        else:
            break
    trimmed = _TRAILING_WEB.sub("", rest)
    on_web = on_web or trimmed != rest
    rest = trimmed.strip(" ,.!?;")
    site = ""
    on_site = _SEARCH_SITE.match(rest)
    if on_site:                                   # "search pizza on maps": the site is not part of the words to search
        rest, site = on_site.group(1).strip(" ,.!?;"), on_site.group(2).lower()
    return (rest, site, on_web) if rest else None


_OPEN_AT = re.compile(r"^(open|launch|start)\s+(.+?)\s+(?:on|at|in|to)\s+(?:the\s+)?((?:top|bottom|upper|lower)[\s-]*(?:left|right)|(?:left|right)[\s-]*(?:top|bottom|upper|lower)|left|right)(?:\s+(?:corner|side|quarter|half))?$", re.I)


_TAB = re.compile(r"\b(?:in|on|at)\s+(?:the\s+)?(?:first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|sixth|6th|next|last|other)\s+(?:tab|window|corner|one)\b[\s,:]*", re.I)
_SITE_WORDS = r"(?:google\s+maps|maps|youtube|google|amazon|flipkart|spotify|github)"


def _tab_clause(seg: str) -> str:
    """One 'In the second tab ...' part -> one clause classify() understands ('search X on youtube')."""
    c = re.sub(r"^(?:you\s+|just\s+|please\s+|and\s+|then\s+)+", "", seg.strip(" .,;"), flags=re.I)
    c = re.sub(r"\b(?:help me|can you|for me|please)\b\s*", "", c, flags=re.I).strip(" .,;")
    m = re.match(rf"^(?:open|go to)\s+(?:the\s+)?{_SITE_WORDS}\s+(?:and\s+)?(?:search|look up|find|show me)\s+(?:for\s+)?(.+)$", c, re.I)
    if m:
        site = re.match(rf"^(?:open|go to)\s+(?:the\s+)?({_SITE_WORDS})", c, re.I).group(1).lower()
        d = re.match(r"^(?:the\s+)?(?:distance|route|directions?|way)\s+(?:from|between)\s+(.+?)\s+(?:to|and)\s+(.+)$", m.group(1), re.I)
        if d and "maps" in site:
            return f"directions from {d.group(1)} to {d.group(2)}"
        return f"search {m.group(1)} on {site}"
    m = re.match(r"^(?:open|play|show me|find)\s+(?:a|an|any|some|the)?\s*(?:youtube\s+)?videos?\s+(?:of|from|by|about|on)\s+(.+?)(?:\s+on\s+youtube)?$", c, re.I)
    if m:
        return f"search {m.group(1)} on youtube"
    m = re.match(r"^open\s+(?:the\s+|a\s+)?(.+)$", c, re.I)
    if m and (len(m.group(1).split()) > 2 or classify(c)["kind"] == "unknown"):    # "open ChatGPT Skydive use cases" is a search
        return f"search {m.group(1)}"
    if not re.match(r"^(?:open|search|find|look up|show|play|go to|directions?)\b", c, re.I):
        # No verb: "Fireship on YouTube" is a search on that site, "GitHub" is a site to open.
        m = re.match(rf"^(.+?)\s+on\s+(?:the\s+)?({_SITE_WORDS})$", c, re.I)
        if m:
            return f"search {m.group(1)} on {m.group(2).lower()}"
        if classify(f"open {c}")["kind"] != "unknown":
            return f"open {c}"
        return f"search {c}"
    return c


_CORNER_END = re.compile(r"[\s,]+(?:on|at|in|to)\s+(?:the\s+)?((?:top|bottom|upper|lower)[\s-]*(?:left|right)|(?:left|right)[\s-]*(?:top|bottom|upper|lower)|left|right)"
                         r"(?:\s+(?:corner|side|quarter|half))?[\s.,;]*$", re.I)


def _window_name(clause: str) -> str:
    """What the window title will contain for a tab clause, to move it afterwards."""
    for pat in (r"^search\s+(.+?)\s+on\s+\S.*$", r"^search\s+(.+)$", r"^directions\s+from\s+(.+?)\s+to\s+", r"^open\s+(?:the\s+)?(.+)$"):
        m = re.match(pat, clause, re.I)
        if m:
            return m.group(1).strip()
    return clause


def _tabs(t: str) -> list[str] | None:
    """'Open 4 tabs in 4 corners. In the first tab ..., in the second tab ...' -> one clause per tab, in order.
    A corner named inside a tab ('... Google Maps on the top right') moves that tab there afterwards."""
    if len(_TAB.findall(t)) < 2:
        return None
    parts = _TAB.split(t)[1:]                     # the part before the first tab ("open 4 tabs in 4 corners") only sets the layout
    out, moves = [], []
    for p in parts:
        if not p.strip(" .,;"):
            continue
        corner = _CORNER_END.search(p)
        if corner:
            p = p[:corner.start()]
        clause = _tab_clause(p)
        out.append(clause)
        if corner:
            moves.append(f"move {_window_name(clause)} to the {corner.group(1)}")
    return out + moves



def split(text: str) -> list[str]:
    t = re.sub(r"[,\s]*\b(?:please|for me|right now)\b[.!]?", "", strip_wake(text), flags=re.I).strip(" .!?,;")
    t = re.sub(r"\band\s+(?!(?:open|launch|start|play|search|move|put|then|also)\b)((?:[\w'.-]+\s+){0,3}?[\w'.-]+)\s+(?:on|at|in)\s+(?:the\s+)?"
               r"((?:top|bottom|upper|lower)[\s-]*(?:left|right)|(?:left|right)[\s-]*(?:top|bottom|upper|lower))\b",
               r"and open \1 on the \2", t, flags=re.I)          # "open YouTube on the top left and Maps on the top right"
    tabs = _tabs(t)
    if tabs:
        return tabs
    parts = [p.strip(" .!?,;") for p in _SPLIT.split(t) if p and p.strip(" .!?,;")]
    out: list[str] = []
    placed = []                                       # "open YouTube on the top left" -> "open YouTube", then "move YouTube to the top left"
    for p in parts:
        m = _OPEN_AT.match(p)
        if m:
            out.append(f"{m.group(1)} {m.group(2)}")
            placed.append(f"move {m.group(2)} to the {m.group(3)}")
            continue                                   # "open A, B and the calculator" -> "open A", "open B", "open the calculator"
        m = _OPEN.match(p)
        items = [i.strip() for i in re.split(r",|\band\b|&", m.group(1)) if i.strip()] if m else []
        if (m and len(items) > 1 and not _ON_PHONE.search(p)
                and not re.search(r"\b(?:side by side|corner|browsers?|windows|quarters|grid|top|bottom|left|right)\b", p, re.I)):
            verb = p[:m.start(1)].strip()
            sub = [f"{verb} {i}" for i in items]
            if all(classify(x)["kind"] != "unknown" for x in sub):
                out += sub
                continue
        out.append(p)
    return out + placed


def classify(clause: str) -> dict:
    """{kind: web|app|phone|unknown, ...}. Pure apart from reading the installed-apps list."""
    from . import app_launch, tile_intent
    c = clause.strip()
    phone = bool(_ON_PHONE.search(c))
    c = _ON_PHONE.sub(" ", c).strip(" ,.")
    c = re.sub(r"\s+(?:on|in)\s+(?:my\s+|the\s+)?(?:pc|laptop|computer|desktop)\b", "", c, flags=re.I)
    # "route the Google Maps from X to Y", "directions from X to Y on Google Maps": the app's name is not a place (18 Dec:
    # the destination became "Hyderabad on Google Maps")
    cm = re.sub(r"\s*\b(?:(?:on|in|using|with|the)\s+)*(?:google\s+maps?|maps)\b", " ", c, flags=re.I).strip(" ,.")
    cm = re.sub(r"\s+", " ", cm)
    cm = re.sub(r"\b(?:road|rout|root|roots|routes)\b", "route", cm, flags=re.I)        # how speech-to-text writes "route" (18 Dec)
    cm = re.sub(r"[\s,.]+(?:right now|now|please|for me|quickly)$", "", cm, flags=re.I)
    rs = re.search(r"\b(?:directions|route|navigate|way|path|distance)\s+(?:from\s+)?([a-z][\w .'-]{1,40}?)\s+to\s+([a-z][\w .'-]{1,40}?)$", cm, re.I)
    if rs and not re.search(r"\b(?:and|also|then)\b", cm[:rs.start()], re.I):
        cm = cm[rs.start():]                       # "In which you have opened, route A to B": the route part
    d = re.match(r"^(?:(?:show|give|get)(?: me)?\s+|open\s+)?(?:the\s+)?(?:directions|route|way|path|distance)\s+"
                 r"(?:from\s+)?(.+?)\s+to\s+(.+)$", cm, re.I) or \
        re.match(r"^(?:show me\s+)?([a-z][\w .'-]{1,40}?)\s+to\s+([a-z][\w .'-]{1,40}?)\s+(?:distance|directions)$", cm, re.I)
    if d and not phone:
        a, b = d.group(1).strip(), d.group(2).strip()
        return {"kind": "web", "urls": [f"https://www.google.com/maps/dir/{quote_plus(a)}/{quote_plus(b)}"], "label": f"Maps: {a} to {b}"}
    mv = _MOVE.match(c)
    if mv:
        from . import windows_layout
        region = windows_layout.region_of(mv.group(2))
        if region:
            return {"kind": "move", "name": re.sub(r"\s+(?:window|tab|browser)$", "", mv.group(1).strip(), flags=re.I), "region": region,
                    "label": f"{_nice(mv.group(1))} to the {region}"}
    m = _PLAY.match(c)
    if m:
        what, site = m.group(1).strip(), (m.group(2) or "youtube").lower()
        if phone:
            return {"kind": "phone", "app": site, "search": what, "play": True, "label": f"{what} on YouTube (phone)"}
        return {"kind": "web", "urls": [SEARCH_URL[site].format(q=quote_plus(what))], "label": f"{what} on {_nice(site)}"}
    sp = search_parts(c)
    if sp and not (app_launch.math_expr(sp[0]) and not sp[1]):
        what, site = sp[0], sp[1] or "google"
        if phone:
            return {"kind": "phone", "app": site if site != "google" else "chrome", "search": what, "play": False, "label": f"{what} (phone)"}
        return {"kind": "web", "engine": site, "urls": [SEARCH_URL[site].format(q=quote_plus(what))],
                "label": f"{what} on {_nice(site)}"}
    if sp or re.match(r"^(?:please\s+)?(?:search|calculate|compute|type|work out)\b", c, re.I):
        return {"kind": "app", "clause": clause, "label": "the calculator"}
    m = _OPEN.match(c)
    if not m:
        return {"kind": "unknown", "label": clause}
    chunk = re.sub(r"^(?:the|my|a)\s+", "", m.group(1).strip(), flags=re.I)
    chunk = re.sub(r"\s+(?:app|application)$", "", chunk, flags=re.I)
    if phone:
        return {"kind": "phone", "app": chunk, "search": "", "play": False, "label": f"{_nice(chunk)} on your phone"}
    sites = tile_intent._sites(chunk)
    names = [p.strip().lower() for p in re.split(r",|\band\b|&|\+", chunk) if p.strip()]
    if sites and not (len(names) == 1 and names[0] in PREFER_APP and app_launch.find(names[0])):
        return {"kind": "web", "urls": sites, "label": ", ".join(_nice(n) for n in names)}
    if app_launch.parse(clause) or app_launch.find(chunk) or chunk.lower() in app_launch.FOLDERS:
        return {"kind": "app", "clause": clause, "label": _nice(chunk)}
    return {"kind": "unknown", "label": clause}


def _step(tool: str, args: dict):
    """One row in the bar's live steps (logo + light), the same events the agent's tools send."""
    import time
    from . import db, sessions
    from .events import bus
    sid, cid = sessions.current_id(), db.new_id("call")
    bus.publish("mcp.call", {"tool": tool, "args": args, "call_id": cid}, actor="mcp", session_id=sid)
    t0 = time.perf_counter()

    def done(ok: bool = True) -> None:
        bus.publish("mcp.result", {"tool": tool, "call_id": cid, "ok": ok, "ms": round((time.perf_counter() - t0) * 1000)},
                    actor="mcp", session_id=sid)
    return done


def _same_site_window(url: str) -> int:
    """A browser window already showing this site (title '... - YouTube - Brave'): a new search there goes in that
    window, not a new one."""
    from . import windows_layout
    from .instant import _BROWSERS, _tool_window
    hints = windows_layout._title_hints(url)
    site = hints[-1] if hints else ""
    if site not in {v.strip(" /") for v in windows_layout._SITE_NAME.values()}:
        return 0
    for hwnd, title in windows_layout.visible_windows():
        t = title.lower()
        if t.endswith(_BROWSERS) and site in t and not _tool_window(hwnd):
            return hwnd
    return 0


def _page_of(win_title: str) -> str:
    """The page's own title, without the ' - Google Chrome' the window adds."""
    t = (win_title or "").strip()
    head, sep, tail = t.rpartition(" - ")
    return head if sep and tail.lower() in ("google chrome", "brave", "microsoft edge", "mozilla firefox", "opera",
                                            "vivaldi", "arc") else t


def showing(url: str, hwnd: int, wait: float = 2.0) -> bool:
    """True once that window's title carries this site (a state read: the page is really up, not just handed to a
    browser). 22 Dec: "Go to YouTube." was answered "Opened YouTube." whether or not anything had opened. A browser's
    own error page is titled with the bare host ("youtube.com"), so a title that is only the host does not count."""
    from urllib.parse import urlsplit
    from . import windows_layout
    from .win_input import title as win_title
    hints = windows_layout._title_hints(url)
    hint = (hints[-1] if hints else "").lower()          # the site's own name, the last hint
    host = (urlsplit(url if "://" in url else "https://" + url).hostname or "").removeprefix("www.").lower()
    end = time.monotonic() + wait
    while True:
        page = _page_of(win_title(hwnd)).strip().lower()
        if hint and hint in page and page not in (host, f"www.{host}"):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)


async def _web(urls: list[str], reuse: bool = True) -> dict:
    """Open the sites and read the windows back: {"shown": [urls on screen], "problem": one sentence or ""}."""
    from . import windows_layout
    if len(urls) == 1:
        hwnd = await asyncio.to_thread(_same_site_window, urls[0])
        if hwnd:
            done = _step("open_site", {"url": urls[0]})
            ok = await asyncio.to_thread(windows_layout.navigate, hwnd, urls[0])
            ok = ok and await asyncio.to_thread(showing, urls[0], hwnd, 3.0)
            done(ok)
            log.info("CHAIN same window for %s: %s", urls[0], "ok" if ok else "FAILED")
            if ok:
                return {"shown": [urls[0]], "problem": ""}
            return {"shown": [], "problem": "the window didn't load it"}
    steps = [_step("open_site", {"url": u}) for u in urls]
    out = await asyncio.to_thread(windows_layout.open_tiled, len(urls), urls, "", 12.0, reuse)
    if out.get("status") == "failed":
        for d in steps:
            d(False)
        return {"shown": [], "problem": out.get("error", "the browser didn't open")}
    hwnds = list(windows_layout.LAST_TILED)[:len(urls)]
    shown = [u for u, h in zip(urls, hwnds) if await asyncio.to_thread(showing, u, h, 3.0)]
    for d in steps:
        d(bool(shown))                       # the bar's light: did the reading show it, not merely did the call return
    return {"shown": shown, "problem": "" if len(shown) == len(urls) else "the window didn't finish loading it"}


async def _apps(items: list[dict], device: str) -> list[str]:
    from . import app_launch
    done = []
    for it in items:
        step = _step("open_app", {"app": it["label"]})
        r = await app_launch.try_handle(it["clause"], device)
        step(bool(r) and not str(r).lower().startswith(("couldn", "i couldn", "no ")))
        done.append(r or "")
    return done


async def _phone(it: dict) -> str:
    from . import devices, mcp_tools
    try:
        with devices.request_device("desktop", allow_phone=True):              # the user named the phone in this clause
            return await mcp_tools.open_on_phone(app=it["app"], search=it.get("search", ""), play=bool(it.get("play")))
    except Exception as e:                                                      # no phone online etc.
        return f"Couldn't use the phone: {e}"


async def try_handle(text: str, device: str) -> str | None:
    if sys.platform != "win32":
        return None
    clauses = split(text)
    if not clauses:
        return None
    if (re.search(r"\b(?:summar\w*|mails?|emails?|remind\w*|schedule\w*|news|weather|explain|tell me)\b", text, re.I)
            or re.match(r"^\s*(?:what|why|how|who|when|where|which|can|could|should|is|are|do|does)\b", strip_wake(text), re.I)):
        return None                                                              # open-ended: the agent takes it
    parsed = [classify(c) for c in clauses]
    if any(p["kind"] == "unknown" for p in parsed):
        return None                                                              # never half-do a sentence we do not fully understand
    from . import webintel
    if len(parsed) == 1 and parsed[0].get("engine") == "google" and webintel.configured():
        return None                       # a search key is connected: search_web answers with sources and dates
                                          # instead of opening a Google page (21 Dec audit)
    single_search = (len(parsed) == 1 and parsed[0]["kind"] == "web"
                     and re.match(r"^(?:search|directions?)\b", clauses[0].strip(), re.I))
    single_site = len(parsed) == 1 and parsed[0]["kind"] == "web"     # "open GitHub": the website, at once (the app
    single_search = single_search or single_site                        # launcher already passed on it)
    if len(parsed) == 1 and parsed[0]["kind"] in ("app", "web", "phone") and not single_search:
        return None                                                              # one plain action: the normal router already does it
                                                                                 # (a site search is done here: ~1 s, no model)
    from . import windows_layout
    web_pairs = [(u, p["label"]) for p in parsed if p["kind"] == "web" for u in p["urls"]][:6]
    web = [u for u, _label in web_pairs]
    apps = [p for p in parsed if p["kind"] == "app"]
    phones = [p for p in parsed if p["kind"] == "phone"]
    moves = [p for p in parsed if p["kind"] == "move"]
    skipped: list[str] = []
    jobs = []
    if web:
        jobs.append(_web(web))
    if apps:
        jobs.append(_apps(apps, device))
    jobs += [_phone(p) for p in phones]
    results = list(await asyncio.wait_for(asyncio.gather(*jobs, return_exceptions=True), timeout=25)) if jobs else []
    said = []
    web_hwnds = list(windows_layout.LAST_TILED) if web else []
    web_shown: list[str] = []
    if web:
        res = results.pop(0)
        if isinstance(res, Exception):
            said.append(f"Couldn't open the sites: {res}")
        else:
            shown = set(res.get("shown") or [])
            web_shown = _uniq([label for url, label in web_pairs if url in shown])
            missing = _uniq([label for url, label in web_pairs if url not in shown])
            if web_shown:
                said.append("Opened " + _join(web_shown))       # only the sites a window is really showing
            if missing:
                said.append(f"Couldn't open {_join(missing)}" + (f": {res['problem']}" if res.get("problem") else ""))
    app_res = []
    if apps:
        res = results.pop(0)
        if isinstance(res, list):
            app_res = [r for r in res if r]
            if any("calculator" in r.lower() and not r.startswith("Opening") for r in app_res):
                app_res = [r for r in app_res if not r.startswith("Opening Calculator")]
            said += [r.rstrip(".") for r in app_res]
    for p, r in zip(phones, results):
        said.append(str(r).rstrip("."))
    # PC windows from one sentence go into quarters, in the order they were asked for (top left, top right, bottom left, ...)
    placed = False
    if apps and len(apps) + len(web) >= 2:
        order, used = [], []
        for p in parsed:
            if p["kind"] == "web":
                order += [web_hwnds.pop(0) for _ in p["urls"] if web_hwnds]
            elif p["kind"] == "app":
                h = await asyncio.to_thread(windows_layout.find_by_title, p["label"], 3.0, tuple(order))
                if h:
                    order.append(h)
        if len(order) >= 2:
            await asyncio.to_thread(windows_layout.tile, order[:6])
            windows_layout.LAST_TILED[:] = order[:6]
            placed = True
    elif web:
        placed = len(web) > 1
    if placed:
        said.append("in quarters" if (len(web) + len(apps)) <= 4 else "in a grid")
    for p in moves:
        step = _step("move_window", {"app": _nice(p["name"]), "region": p["region"]})
        h = await asyncio.to_thread(windows_layout.find_by_title, p["name"], 1.5)
        if h and await asyncio.to_thread(windows_layout.move_to, h, p["region"]):
            said.append(f"moved {_nice(p['name'])} to the {p['region']}")
            step(True)
        else:
            said.append(f"I couldn't find a {p['name']} window")
            step(False)
    problems = [s for s in said if s and re.match(r"(?i)(couldn|i couldn|no |say )", s)]
    # the bar shows each step with its logo; the spoken answer stays short
    opened = web_shown + [p["label"] for p in parsed if p["kind"] == "app"]
    moved = [s for s in said if s.startswith("moved ")]
    done = ("Opened " + _join(opened) if opened else "") + ("; " if opened and moved else "") + "; ".join(moved)
    if problems and done:
        reply = done + "; " + "; ".join(problems) + "."       # what did happen, then what did not
    elif problems:
        reply = "; ".join(problems) + "."
    else:
        reply = (done or "Done") + "."
    if skipped:
        reply += " I didn't understand: " + "; ".join(skipped) + "."
    return reply if any(said) else "I couldn't do any of that."


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _uniq(names: list[str]) -> list[str]:
    out: list[str] = []
    for n in names:
        if n not in out:
            out.append(n)
    return out
