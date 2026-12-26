"""Instant commands: no model, about 50 ms (idea taken from Freefall's fast path).

"scroll down", "a little more", "next tab", "go back", "zoom in", "pause", "again" act on the
window in front (never the Line bar). Only a whole sentence that is one of these matches; anything
longer falls through to the normal router, so "scroll a bit and open the first video" still goes
to the agent. Closing tabs or windows is deliberately not here: that stays with the agent.
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import re
import sys
import time

log = logging.getLogger("line.instant")

if sys.platform == "win32":
    _u = ctypes.WinDLL("user32", use_last_error=True)
    _dwm = ctypes.WinDLL("dwmapi")

_SKIP_TITLES = {"line", "program manager", "windows input experience", "task switching", "start", "search",
                "notification center", "action center", "system tray overflow window."}

# vk codes used here
VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "tab": 0x09, "t": 0x54, "left": 0x25, "right": 0x27,
      "f5": 0x74, "plus": 0xBB, "minus": 0xBD, "zero": 0x30, "k": 0x4B, "m": 0x4D, "space": 0x20,
      "home": 0x24, "end": 0x23, "f": 0x46}

# phrase -> (label shown in the bar, action)
_FILL = r"(?:please |can you |could you |just |now |ok |okay |and |then )*"
_RULES: list[tuple[str, str, tuple]] = [
    (r"scroll (?:down )?(?:a (?:little|bit|little bit)|slightly|a touch)", "Scrolling a little", ("wheel", -3)),
    (r"scroll (?:up )?(?:a (?:little|bit|little bit)|slightly) up|scroll up a (?:little|bit)", "Scrolling up a little", ("wheel", 3)),
    (r"scroll(?: it)? down|go down|page down|down", "Scrolling down", ("wheel", -8)),
    (r"scroll(?: it)? up|go up|page up|up", "Scrolling up", ("wheel", 8)),
    (r"(?:scroll |go )?(?:to the )?(?:very )?top", "Back to the top", ("keys", ("ctrl", "home"))),
    (r"(?:scroll |go )?(?:to the )?(?:very )?bottom", "To the bottom", ("keys", ("ctrl", "end"))),
    (r"(?:go to (?:the )?)?next tab|switch tabs?", "Next tab", ("keys", ("ctrl", "tab"))),
    (r"(?:go to (?:the )?)?(?:previous|last) tab", "Previous tab", ("keys", ("ctrl", "shift", "tab"))),
    (r"(?:open (?:a )?)?new tab", "New tab", ("keys", ("ctrl", "t"))),
    (r"go back|back", "Going back", ("keys", ("alt", "left"))),
    (r"go forward|forward", "Going forward", ("keys", ("alt", "right"))),
    (r"refresh(?: (?:the|this) page)?|reload(?: (?:the|this) page)?", "Refreshing", ("keys", ("f5",))),
    (r"zoom in", "Zooming in", ("keys", ("ctrl", "plus"))),
    (r"zoom out", "Zooming out", ("keys", ("ctrl", "minus"))),
    (r"reset (?:the )?zoom", "Resetting zoom", ("keys", ("ctrl", "zero"))),
    (r"(?:pause|play|resume)(?: (?:the|this|it))?(?: video)?", "Play / pause", ("video", "k")),
    (r"(?:un)?mute(?: (?:it|the video|video|youtube|the youtube(?: video)?|the sound|sound|the audio|audio|this video|that video))?", "Mute", ("video", "m")),
    (r"full ?screen", "Full screen", ("video", "f")),
]
_MORE = re.compile(r"^(?:again|once more|one more time|(?:a )?(?:little|bit|lil) more|more|keep (?:going|scrolling)|a bit more|do it again)$")
_last: dict = {"action": None, "at": 0.0, "label": ""}


def _norm(text: str) -> str:
    t = (text or "").lower().strip()
    t = re.sub(r"[.!?,]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^(?:(?:hey|hi|ok|okay|hay|a) ?)?line\b ?", "", t)
    t = re.sub(r"^" + _FILL, "", t)
    t = re.sub(r" (?:please|now|for me)$", "", t)
    # how the recognizer writes a short "pause it" over a playing video (18 Dec: "Ozit", "Ozzit")
    t = re.sub(r"^(?:o+z+ ?it|pose it|paws it|pores it|pours it|polls it)$", "pause it", t.strip())
    return t.strip()


def match(text: str) -> tuple[str, tuple] | None:
    """(label, action) when the whole sentence is an instant command, else None."""
    t = _norm(text)
    if not t or len(t) > 40:
        return None
    if _MORE.match(t):
        if _last["action"] and time.monotonic() - _last["at"] < 20:
            return _last["label"], _last["action"]
        return None
    for pat, label, action in _RULES:
        if re.fullmatch(pat, t):
            return label, action
    return None


def _tool_window(hwnd: int) -> bool:
    ex = _u.GetWindowLongW(hwnd, -20)
    if ex & 0x80:            # WS_EX_TOOLWINDOW
        return True
    cloaked = ctypes.c_int(0)
    _dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return bool(cloaked.value)


def target_window() -> tuple[int, str]:
    """The front-most real app window that is not Line's own bar."""
    from .windows_layout import visible_windows
    for hwnd, title in visible_windows():
        if title.strip().lower() in _SKIP_TITLES or _tool_window(hwnd):
            continue
        return hwnd, title
    return 0, ""


def _keys(*names: str) -> None:
    from .win_input import _send, KEYEVENTF_KEYUP
    codes = [VK[n] for n in names]
    _send([(c, 0, 0) for c in codes] + [(c, 0, KEYEVENTF_KEYUP) for c in reversed(codes)])


def _wheel(hwnd: int, notches: int) -> None:
    """Move the real pointer to the window's centre (so you can see it) and turn the wheel."""
    rect = (ctypes.c_long * 4)()
    _u.GetWindowRect(hwnd, ctypes.byref(rect))
    cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
    _u.SetCursorPos(cx, cy)
    step = 1 if notches > 0 else -1
    for _ in range(abs(notches)):
        _u.mouse_event(0x0800, 0, 0, 120 * step, 0)
        time.sleep(0.03)


def run(action: tuple, hwnd: int, title: str) -> bool:
    from .win_input import focus
    focus(hwnd)
    time.sleep(0.08)
    kind, arg = action
    if kind == "wheel":
        _wheel(hwnd, arg)
    elif kind == "keys":
        _keys(*arg)
    elif kind == "video":
        if "youtube" in title.lower():
            _keys(arg)
        elif arg == "k":
            _keys("space")          # most players pause on space
        else:
            return False            # mute / full screen keys only mean that on YouTube
    return True


_BROWSERS = (" - brave", " - google chrome", " - microsoft edge", " - mozilla firefox", " - opera", " - vivaldi", " - arc")
# words that say the user means something ON the screen, not a site or an app to launch
_ON_SCREEN = re.compile(r"\b(?:video|videos|channel|link|result|short|shorts|post|thumbnail|playlist|button|tab|comment|"
                        r"profile|folder|file|repo|repository|menu|option|item|section|card|article|story|image|photo|"
                        r"this|that|it|one|first|second|third|fourth|fifth|last|next|top)\b")
_VERB = re.compile(r"^(?:click|tap|open|play|watch|select|choose|pick|go (?:to|into)|show me)\b(?: on)?\s*(.*)$")


# Words that point at one site, so "the video" looks at the YouTube window even when a Maps window opened on top of it
_SITE_HINTS = (
    (re.compile(r"\b(?:video|videos|channel|shorts?|playlist|subscribe|youtube)\b"), "youtube"),
    (re.compile(r"\b(?:repo|repository|github|folder|commit|pull request|issue)\b"), "github"),
    (re.compile(r"\b(?:route|map|maps|directions)\b"), "maps"),
)


def browser_window(words: str = "") -> tuple[int, str]:
    """The browser window the words are about (a video means the YouTube window), else the front-most browser window,
    even if another app is in front."""
    from .windows_layout import visible_windows
    browsers = [(h, t) for h, t in visible_windows() if t.lower().endswith(_BROWSERS) and not _tool_window(h)]
    w = _norm(words)
    for pattern, site in _SITE_HINTS:
        if pattern.search(w):
            for hwnd, title in browsers:             # front-most first
                if site in title.lower():
                    return hwnd, title
            break
    return browsers[0] if browsers else (0, "")


def screen_request(text: str) -> str | None:
    """The user's words when they ask to click / open / play something that is on the screen; else None.
    'click ...' always is; 'open/play/watch ...' only when it names on-screen things (a video, a channel, this, the second
    one), so 'open YouTube' or 'open Calculator' still launch as before. Several actions in one sentence are not."""
    t = _norm(text)
    m = _VERB.match(t)
    if not m or not m.group(1).strip():
        return None
    if re.search(r"\b(?:and|then)\b|,|\btabs?\b.*\b(?:first|second)\b|\b(?:top|bottom) (?:left|right)\b|\bsearch\b", t):
        return None
    if t.startswith(("click", "tap")) or _ON_SCREEN.search(m.group(1)):
        return text.strip()
    return None


async def _screen_pick(text: str) -> str | None:
    words = screen_request(text)
    if not words:
        return None
    web = bool(re.search(r"\b(?:video|channel|link|result|short|post|thumbnail|playlist|comment|profile|subscribe|tab|repo|repository|article)\b", _norm(text)))
    hwnd, title = browser_window(text) if web else target_window()
    if web and not hwnd:
        return await _play_named(words)               # no browser open: nothing to look at
    if not hwnd:
        hwnd, title = target_window()
    if not hwnd:
        return None
    from . import screen_click
    from .chain import _step
    done = _step("screen_click", {"target": _norm(words)[:50]})
    t0 = time.perf_counter()
    try:
        what = await screen_click.act(hwnd, words)
    except Exception as e:  # noqa: BLE001
        log.warning("INSTANT screen %r failed: %s", words, e)
        what = None
    done(bool(what))
    log.info("INSTANT screen %r on %r -> %r in %d ms", words[:60], title[:50], what, (time.perf_counter() - t0) * 1000)
    if what == screen_click.ALREADY_TEXT:
        return "It's already open."
    if what:
        return f"Opened {what}."
    if re.search(r"\b(?:this|that|it|one|first|second|third|fourth|fifth|last|next|top)\b", _norm(words)):
        return "I can't see that on your screen."    # a pure pointer to the screen: say so at once, no 30 s detour
    return await _play_named(words)                   # a name not on screen: find it (a video) or let the normal route search


_NAMED_VIDEO = re.compile(r"^(?:play|watch|open|show(?: me)?|put on)\s+(?:the\s+|his\s+|her\s+|their\s+)?(.+?)\s+video"
                          r"(?:\s+(?:by|from|of|on)\s+(.+?))?(?:\s+on youtube)?$")


async def _play_named(words: str) -> str | None:
    """'play the rust in 100 seconds video by Fireship' when it is not on screen: YouTube's best match, opened (in a
    YouTube window already open, else a new one). Ordinals and 'this' never get here."""
    m = _NAMED_VIDEO.match(_norm(words))
    if not m or re.search(r"\b(?:this|that|it|first|second|third|last|next)\b", m.group(1)):
        return None
    q = " ".join(x for x in (m.group(1), m.group(2)) if x)
    from . import youtube
    from .chain import _step, _web
    done = _step("youtube_pick", {"which": "the", "query": q})
    t0 = time.perf_counter()
    found = await youtube.search(q, count=1)
    if not found:
        done(False)
        return None
    err = await _web([found[0]["url"]])
    done(not err)
    log.info("INSTANT play named %r -> %s (%s) in %d ms", q, found[0]["title"][:60], found[0]["url"], (time.perf_counter() - t0) * 1000)
    return None if err else f"Playing {found[0]['title'][:70]}."


_CHANNEL = re.compile(r"^(?:open youtube and\s+)?(?:open|go to|show(?: me)?|take me to)\s+(?:the\s+)?"
                      r"(?:youtube\s+channel\s+(?:of|for)\s+(?P<a>.+)|(?P<b>.+?)(?:'s|s')?\s+(?:youtube\s+)?channel)"
                      r"(?:\s+on youtube)?$")


async def _open_channel(text: str) -> str | None:
    """'open Fireship's YouTube channel': the channel's real page (its handle, else YouTube's channel search), straight
    to its videos, with no agent detour (18 Dec: the agent took 5 model calls and 16 s for this)."""
    if re.search(r"\b(?:and|also|then)\b|,", re.sub(r"^open youtube and\s+", "", _norm(text))):
        return None                                   # several requests: the multi split takes it (18 Dec)
    m = _CHANNEL.match(_norm(text))
    if not m:
        return None
    name = (m.group("a") or m.group("b") or "").strip()
    if not name or name in ("my", "the", "this", "that", "his", "her", "their"):
        return None
    import httpx
    from . import youtube
    from .chain import _step, _web
    done = _step("open_site", {"site": f"{name} on YouTube"})
    t0 = time.perf_counter()
    async with httpx.AsyncClient(timeout=8, follow_redirects=True, headers=youtube.HEADERS) as c:
        cid = await youtube.channel_id(c, name)
    if not cid:
        done(False)
        return None                                   # let the normal route try
    from . import recent_names
    recent_names.remember(name)
    err = await _web([f"https://www.youtube.com/channel/{cid}/videos"])
    done(not err)
    log.info("INSTANT channel %r -> %s in %d ms", name, cid, (time.perf_counter() - t0) * 1000)
    return None if err else f"Opened {name.title()}'s YouTube channel."


_LATEST = re.compile(r"^(?:open|play|show(?: me)?|click(?: on)?|watch|put on)\s+(?:the\s+)?(?:(?P<a>.+?)(?:'s|s')\s+"
                     r"(?:latest|newest|last|most recent|recent|new)\s+video|(?:latest|newest|last|most recent|recent|new)"
                     r"\s+video\s+(?:of|by|from)\s+(?P<b>.+?))(?:\s+on youtube)?$")


async def _latest_video(text: str) -> str | None:
    """'open Fireship's latest video': his channel's Videos page (opened if it is not on screen), then the first
    video there clicked like a person would (18 Dec: the agent's feed lookup failed and it pasted a link instead)."""
    t = re.sub(r"^(?:(?:so|yeah|now|okay|ok|and|then|please|great|nice|also|just)[\s,.!]+)+", "", _norm(text).rstrip(" .!"))
    if re.search(r"\b(?:and|also|then)\b|,", t):
        return None                                   # several requests: the multi split takes it (18 Dec)
    m = _LATEST.match(t)
    if not m:
        return None
    name = (m.group("a") or m.group("b") or "").strip()
    if not name:
        return None
    hwnd, title = browser_window("video youtube")
    if not (hwnd and name.split()[0] in title.lower()):
        opened = await _open_channel(f"open {name}'s youtube channel")
        if not opened:
            return None
        await asyncio.sleep(3.0)                          # let the Videos page draw its thumbnails
    return await _screen_pick("click the latest video")


_TYPE_INTO = re.compile(r"^(?:type|write|enter)\s+(.+?)\s+(?:in|into|on|inside)\s+(?:the\s+|my\s+)?([a-z][\w .+-]{1,30}?)(?:\s+app)?$")


async def _type_into(text: str) -> str | None:
    """'type hello from Line in Notepad': find that app's window, bring it up, type like a person. (Sums for the
    calculator are not here: the calculator path does those.)"""
    m = _TYPE_INTO.match(_norm(text))
    if not m or "calculator" in m.group(2) or "calc" == m.group(2).strip():
        return None
    words, app = m.group(1).strip(" '\""), m.group(2).strip()
    from .chain import _step
    from .windows_layout import find_by_title
    from .win_input import focus, type_text
    hwnd = await asyncio.to_thread(find_by_title, app, 5.0)
    if not hwnd:
        log.info("INSTANT type: no %r window", app)
        return None
    done = _step("instant_command", {"label": f"Typing in {app.title()}"})
    keep = re.search(r"'([^']+)'|\"([^\"]+)\"", text)          # their exact words if they quoted them
    if keep:
        words = keep.group(1) or keep.group(2)
    else:
        raw = re.search(r"(?:type|write|enter)\s+(.+?)\s+(?:in|into|on|inside)\s+", text, re.I)
        words = raw.group(1) if raw else words                    # keep their capitals
    from .win_input import key, title as win_title
    # Never type into one of the user's own files. Windows 11 Notepad reopens old tabs, so "open Notepad" can land on
    # a window showing links.txt (18 Dec). A named file the user did not mention gets a fresh blank tab first.
    named = re.match(r"^\*?\s*([^\\/]+?\.\w{1,5})\s+-\s", win_title(hwnd) or "")
    foreign = bool(named) and named.group(1).rsplit(".", 1)[0].lower() not in text.lower()
    if foreign and "notepad" not in app:
        done(False)
        log.info("INSTANT type: %r shows the file %r, not typing into it", app, named.group(1))
        return f"{app.title()} has {named.group(1)} open, so I didn't type into it."

    def go() -> bool:
        if not focus(hwnd):
            return False
        time.sleep(0.25)
        if foreign:
            key("ctrl", "t")                          # Notepad: a new blank tab
            time.sleep(0.6)
            if not re.match(r"^\*?\s*untitled", (win_title(hwnd) or "").lower()):
                return False                          # the blank tab did not come up: type nothing
        type_text(words)
        return True
    ok = await asyncio.to_thread(go)
    done(ok)
    log.info("INSTANT typed %r into %r: %s", words[:60], app, ok)
    return f"Typed it in {app.title()}." if ok else None


_OPEN_FILE = re.compile(r"^(?:open|show(?: me)?)\s+(?:my\s+|the\s+)?(.+?)\s+(?:file|document|doc|pdf|sheet|spreadsheet|notes?|presentation|deck)$")


def _find_file(name: str) -> str | None:
    """The newest file whose name has every word of `name`, in the usual places (Desktop, Documents, Downloads...)."""
    import os
    from pathlib import Path
    home = Path.home()
    roots = [home / d for d in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "OneDrive/Desktop", "OneDrive/Documents")]
    want = [w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in ("my", "the", "a")]
    best, best_t = None, 0.0
    for root in roots:
        if not root.is_dir():
            continue
        for dirpath, dirnames, files in os.walk(root):
            if dirpath.count(os.sep) - str(root).count(os.sep) >= 2:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames if not d.startswith((".", "node_modules", "$"))]
            for f in files:
                low = f.lower()
                if all(w in low for w in want):
                    full = os.path.join(dirpath, f)
                    try:
                        mt = os.path.getmtime(full)
                    except OSError:
                        continue
                    if mt > best_t:
                        best, best_t = full, mt
    return best


async def _open_file(text: str) -> str | None:
    m = _OPEN_FILE.match(_norm(text))
    if not m:
        return None
    from .chain import _step
    path = await asyncio.to_thread(_find_file, m.group(1))
    if not path:
        log.info("INSTANT open file: nothing named like %r", m.group(1))
        return None
    import os
    from pathlib import Path
    done = _step("open_app", {"app": Path(path).name})
    try:
        await asyncio.to_thread(os.startfile, path)
        ok = True
    except OSError as e:
        log.warning("INSTANT open file %s FAILED: %s", path, e)
        ok = False
    done(ok)
    log.info("INSTANT opened file %s", path)
    return f"Opened {Path(path).name}." if ok else None


async def try_handle(text: str) -> str | None:
    if sys.platform != "win32":
        return None
    picked = await _latest_video(text) or await _open_channel(text) or await _type_into(text) or await _open_file(text) or await _screen_pick(text)
    if picked:
        return picked
    m = match(text)
    if not m:
        if len(text) < 40:
            log.info("INSTANT no match for %r (normalised %r)", text, _norm(text))
        return None
    label, action = m
    hwnd, title = target_window()
    if not hwnd:
        log.info("INSTANT %s skipped: no app window in front", label)
        return None
    from .chain import _step
    done = _step("instant_command", {"label": label, "window": title[:60]})
    t0 = time.perf_counter()
    try:
        ok = await asyncio.to_thread(run, action, hwnd, title)
    except Exception as e:  # noqa: BLE001
        log.warning("INSTANT %s FAILED on %r: %s", label, title[:60], e)
        done(False)
        return None
    done(ok)
    _last.update(action=action, at=time.monotonic(), label=label)
    log.info("INSTANT %s on %r in %d ms", label, title[:60], (time.perf_counter() - t0) * 1000)
    return f"{label}."
