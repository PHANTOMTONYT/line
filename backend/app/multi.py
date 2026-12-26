"""Several requests in one breath: "open YouTube with Fireship, open GitHub and the calculator, then do 35 times 44
on it, play his rust in 100 seconds video and show me Bangalore to Hyderabad".

The model decides WHAT: one quick call rewrites the sentence as short stand-alone commands, in the order they were said.
Code decides HOW: every command that only opens something (a site, an app) runs at the same time; the commands that
act on the screen (type, click, play, a sum on the calculator) run after them, one by one, so they never fight over the
mouse and keyboard. Each command goes through Line's normal route (instant keys, look-and-click, apps, sites, agent),
so nothing here knows about any particular site or app.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

log = logging.getLogger("line.multi")

_JOINERS = re.compile(r"\b(?:and|also|then|after that|plus)\b|,|;")
_VERBS = re.compile(r"\b(?:route|navigate|operate|mute|open|launch|start|play|watch|search|show|find|type|write|use|do|calculate|click|scroll|"
                    r"move|put|go|pause|tell|give|check|close|maximi[sz]e|minimi[sz]e)\b", re.I)


def looks_compound(text: str) -> bool:
    """Two or more requests joined together (cheap test, no model)."""
    return len(_VERBS.findall(text)) >= 2 and bool(_JOINERS.search(text)) and len(text.split()) >= 6


_PROMPT = """Split what the user said into separate short commands for a Windows assistant, in the order they said them.
Rules:
- Each command stands alone: name the app or site in it ("type 35*44 in Calculator", not "type it there").
- Keep the user's names and words (people, videos, places). Fix obvious speech-to-text slips only.
- Use these shapes when they fit: "open <site or app>", "open <name>'s YouTube channel", "search <words> on <site>", "play <video title> video by <channel>",
  "directions from <place> to <place>", "<sum> on the calculator", "type <text> in <app>", "open <name> file",
  "click <thing on screen>", "move <app> to the <corner>".
- A sum to do on the calculator is ONE command ("35 times 44 on the calculator"), even if they also said "open calculator".
- Do not add anything they did not ask for: "click the first video of X" is ONE command (the page is already open),
  never a search plus a click. "the latest video of X" is ONE command: "play the latest video of X". Never add
  "open YouTube" or "search ..." unless they said those words. "side by side" is not a move command.
Reply with JSON only: {"commands": ["...", "..."]}"""


async def split(text: str) -> list[str]:
    from .agent import _provider
    p = _provider()
    if p is None:
        return []
    t0 = time.perf_counter()
    resp = await p._get().chat.completions.create(
        model=p._fast, max_completion_tokens=500,
        extra_body={"reasoning": {"enabled": False}} if p.name == "compat" else None,
        messages=[{"role": "system", "content": _PROMPT}, {"role": "user", "content": text}])
    raw = (resp.choices[0].message.content or "").strip()
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        cmds = [str(c).strip() for c in json.loads(m.group(0)).get("commands", []) if str(c).strip()] if m else []
    except ValueError:
        cmds = []
    log.info("MULTI split in %.2f s: %r -> %s", time.perf_counter() - t0, text[:160], cmds)
    kept = [c for c in cmds if _asked_for(c, text)]
    if kept != cmds:
        log.info("MULTI dropped steps nobody asked for: %s", [c for c in cmds if c not in kept])
    return kept[:8]


def _asked_for(cmd: str, said: str) -> bool:
    """The splitting model sometimes adds steps (18 Dec: "open YouTube", "search Fireship on YouTube", "move Google
    Maps to the left" for "side by side"). Code keeps only what the user's own words ask for."""
    c, s = cmd.lower(), said.lower()
    if re.match(r"^\s*(?:search|look up|find)\b", c) and not re.search(r"\b(?:search|look up|find)\b", s):
        return False
    if re.match(r"^\s*move\b", c) and not re.search(r"\b(?:left|right|top|bottom|corner|half|move|put)\b", s):
        return False
    m = re.match(r"^\s*open\s+(?:the\s+)?([a-z][\w .'-]*?)\s*(?:app)?$", c)
    if m:
        main = m.group(1).replace("'s", "").split()
        if main and not any(w in s for w in main if len(w) > 2 and w not in ("youtube", "channel", "google")) \
                and not all(w in s for w in main):
            return False                              # "open YouTube" when they never said YouTube
    return True


def _is_opener(cmd: str) -> bool:
    """Only opens something (can run alongside others) - not typing, clicking or a sum."""
    from . import chain, instant
    if re.search(r"\b(?:type|write|click|tap|calculate|times|plus|minus|divided|scroll|pause|move)\b", cmd, re.I):
        return False
    if re.search(r"\b(?:latest|newest|recent|first|second|third|last)\s+(?:video|short|one)\b", cmd, re.I):
        return False                                 # clicks on a page: after the pages are open (18 Dec)
    if re.search(r"\bcalculator\b", cmd, re.I) and re.search(r"\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|fifty|hundred)\b", cmd, re.I):
        return False                                 # a sum on the calculator; a plain "open calculator" opens alongside the rest
    if instant.screen_request(cmd):
        return False                                 # looks at the screen: wait until the new windows have opened (18 Dec: a Maps
                                                     # window opening at the same moment hid the YouTube page it was looking at)
    parts = chain.split(cmd)
    if parts and all(chain.classify(c)["kind"] in ("web", "app") for c in parts):
        return True
    # "open YouTube with Fireship", "show me directions from A to B": opening or searching something, nothing on screen
    return bool(re.match(r"^\s*(?:open|launch|start|search|look up|show(?: me)?|go to|take me to|directions)\b", cmd, re.I))


async def _site_url(cmd: str) -> tuple[str, str] | None:
    """(url, label) when the command only opens a web page: "open Fireship's YouTube channel", "open Google Maps",
    "directions from A to B". None for apps, sums, clicks and typing."""
    from . import chain, instant
    if re.search(r"\b(?:type|write|click|tap|scroll|pause|calc(?:ulator)?)\b", cmd, re.I):
        return None
    m = instant._CHANNEL.match(instant._norm(cmd))
    if m:
        name = (m.group("a") or m.group("b") or "").strip()
        if name and name not in ("my", "the", "this", "that", "his", "her", "their"):
            import httpx
            from . import youtube
            async with httpx.AsyncClient(timeout=8, follow_redirects=True, headers=youtube.HEADERS) as c:
                cid = await youtube.channel_id(c, name)
            if cid:
                from . import recent_names
                recent_names.remember(name)
                return f"https://www.youtube.com/channel/{cid}/videos", f"{name.title()}'s YouTube channel"
        return None
    parts = chain.split(cmd)
    if len(parts) == 1:
        p = chain.classify(parts[0])
        if p["kind"] == "web" and len(p.get("urls") or []) == 1:
            return p["urls"][0], p.get("label") or p["urls"][0]
    return None


def _site_key(url: str) -> str:
    from . import windows_layout
    hints = windows_layout._title_hints(url)
    return hints[-1] if hints else url


def _is_home(url: str) -> bool:
    from urllib.parse import urlsplit
    u = urlsplit(url)
    return u.path.strip("/") in ("", "maps") and not u.query


def _open_window_for(url: str, label: str) -> int:
    """A browser window already showing this site (for a channel: a YouTube window with the channel's name), else 0."""
    from . import windows_layout
    from .chain import _same_site_window
    if "/channel/" in url:
        name = label.split("'s YouTube channel")[0].lower()
        for hwnd, title in windows_layout.visible_windows():
            t = title.lower()
            if "youtube" in t and name and name in t:
                return hwnd
        return 0
    return _same_site_window(url)


def _calculator_front() -> None:
    from . import win_input
    hwnd = win_input.find("Calculator")
    if hwnd:
        win_input.focus(hwnd)


async def run(text: str, handle) -> dict | None:
    """`handle(cmd)` runs one command through the normal router and returns its result dict. None when this is not a
    compound request after all (then the caller carries on as usual)."""
    cmds = await split(text)
    if len(cmds) < 2:
        return None
    t0 = time.perf_counter()
    # Websites asked for in one breath open TOGETHER, side by side (18 Dec: the channel and Maps opened one by one and
    # landed on top of each other). Their addresses are worked out first, then one tiled open.
    resolved = await asyncio.gather(*(_site_url(c) for c in cmds), return_exceptions=True)
    all_sites = [(c, r) for c, r in zip(cmds, resolved) if isinstance(r, tuple)]
    # A site that is already open is used, never opened again (18 Dec: the channel and Maps were opened a second time
    # and the route went to a third window). A route goes into the open Maps window; a plain "open Google Maps" next to
    # a route in the same sentence is dropped.
    skipped: list[tuple[str, str]] = []
    into_open: list[str] = []
    fresh: list[tuple[str, tuple[str, str]]] = []
    routed = {_site_key(u) for _c, (u, _l) in all_sites if not _is_home(u)}
    for c, (u, label) in all_sites:
        hwnd = await asyncio.to_thread(_open_window_for, u, label)
        if _is_home(u) and (hwnd or _site_key(u) in routed):
            skipped.append((c, f"{label} is already open" if hwnd else ""))
        elif hwnd and "/channel/" in u:
            skipped.append((c, f"{label} is already open"))
        elif hwnd:
            into_open.append(c)                               # e.g. a route: the open Maps window shows it
        else:
            fresh.append((c, (u, label)))
    sites = fresh if len(fresh) >= 2 else []
    site_cmds = {c for c, _ in sites} | {c for c, _ in skipped}
    openers = into_open + [c for c in cmds if c not in site_cmds and c not in into_open and _is_opener(c)]
    actions = [c for c in cmds if c not in site_cmds and c not in openers]
    results: list[tuple[str, dict | BaseException]] = [(c, {"reply": m}) for c, m in skipped if m]
    # Typing into an open window's address bar uses the keyboard: two at once collide (18 Dec: the route lost and
    # opened a new window). Apps and brand-new windows go at once; the rest one by one, before the clicks.
    from . import chain as _chain
    in_turn = [c for c in openers if c in into_open or _chain.classify(c)["kind"] == "web"
               or not re.match(r"^\s*(?:open|launch|start)\b", c, re.I)]
    openers = [c for c in openers if c not in in_turn]
    actions = in_turn + actions
    jobs = [handle(c) for c in openers]
    if sites:
        from .chain import _web
        jobs.append(_web([u for _, (u, _l) in sites], reuse=False))   # always fresh windows, never an old one with other tabs (18 Dec)
    if jobs:                                                  # all at once
        done = await asyncio.gather(*jobs, return_exceptions=True)
        if sites:
            err = done.pop()
            for c, (_u, label) in sites:
                results.append((c, err if isinstance(err, BaseException) else
                                {"reply": f"Opened {label}" if not err else f"couldn't open {label}"}))
        results = list(zip(openers, done)) + results
        if actions:
            await asyncio.sleep(1.5)                          # let the windows appear before acting in them
    for c in actions:                                         # one by one: they use the mouse and the keyboard
        try:
            results.append((c, await handle(c)))
        except Exception as e:  # noqa: BLE001
            results.append((c, e))
    if any(re.search(r"\bcalc(?:ulator)?\b", c, re.I) for c in cmds):
        await asyncio.to_thread(_calculator_front)            # the real Calculator stays visible over the browsers
    said = []
    for c, r in results:
        if isinstance(r, BaseException):
            log.warning("MULTI %r FAILED: %s", c, r)
            said.append(f"couldn't {c}")
        else:
            said.append((r.get("reply") or "").rstrip(".") or c)
    log.info("MULTI done in %.2f s: %d at once, %d in turn", time.perf_counter() - t0, len(openers), len(actions))
    # clauses in the router's shape, so the task is saved like any other (plain strings broke record_quick_task, and the
    # bar showed "Line request failed" after every multi-part request had already been done, 18 Dec)
    clauses = [{"text": c, "intent": "multi_part", "route": "multi", "device": "desktop"} for c in cmds]
    return {"understood": {"tier": "multi", "clauses": clauses}, "reply": "; ".join(s for s in said if s)[:400] + ".",
            "task_ids": [], "plan_task": None, "desktop_urls": [], "agent": None}
