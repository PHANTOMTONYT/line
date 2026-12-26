"""Instant commands: no model, about 50 ms (idea taken from Freefall's fast path).

"scroll down", "a little more", "next tab", "go back", "zoom in", "pause", "again" act on the
window in front (never the Line bar). Only a whole sentence that is one of these matches; anything
longer falls through to the normal router, so "scroll a bit and open the first video" still goes
to the agent. Closing a tab, every tab, the window in front or a whole browser is here too, with
the same rule: only a whole sentence ("close the tabs I don't need" is the agent's).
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
      "home": 0x24, "end": 0x23, "f": 0x46, "f4": 0x73, "w": 0x57}

# "close every tab", "close all the 4 Chrome tabs": Ctrl+Shift+W closes the window with them
_CLOSE_TABS = (r"close (?:all |every )(?:of )?(?:the |my |these |those |open )?(?:\d+ )?"
               r"(?:(?:chrome|google chrome|edge|microsoft edge|brave|firefox|browser|current|active|open) )?tabs?"
               r"(?: in (?:this|that|the) (?:window|browser))?"
               # without "all / every" only the plural means every tab: "close the tab" is one tab, below
               r"|close (?:the |my |these |those |open )?(?:\d+ )?"
               r"(?:(?:chrome|google chrome|edge|microsoft edge|brave|firefox|browser) )?tabs")
# "close chrome", "close all the edge windows": every window of that browser, the way its X button closes it
_BROWSERS_TO_CLOSE = (("chrome.exe", r"chrome|google chrome", "Chrome"), ("msedge.exe", r"edge|microsoft edge", "Edge"),
                      ("brave.exe", r"brave", "Brave"), ("firefox.exe", r"firefox", "Firefox"))

# "close yourself", "quit", "shut down": Line itself goes, not a window on screen (22 Dec: it only hid the bar and the
# server kept listening). Never "close the app"/"close the window" - those belong to the window in front - and never
# "shut down the computer", which is the PC's own power command.
_QUIT = (r"(?:close|quit|exit)\s+(?:down\s+)?(?:yourself|line|the line|the line app|line app)"
         r"|quit|exit"
         r"|shut\s+down(?:\s+(?:yourself|line|the line|the app))?"
         r"|shut\s+(?:yourself|line)\s+down")

# phrase -> (label shown in the bar, action)
_FILL = r"(?:please |can you |could you |just |now |ok |okay |and |then )*"
_RULES: list[tuple[str, str, tuple]] = [
    (_QUIT, "Closing Line", ("quit_line", None)),
    (r"(?:stop|cancel|halt|enough|that'?s enough)"
     r"(?: (?:it|that|this|everything|all|the (?:task|job|request|work)|now|please))*", "Stopping", ("stop", None)),
    (r"skip(?: (?:that|this|it|the ad|ad|the ads|ads|the intro|ahead|forward|now|please))*", "Skipping", ("skip", None)),
    (_CLOSE_TABS, "Closing all tabs", ("close_tabs", 0)),
    (r"close (?:this |the |that |current |active |open )?tab", "Closing this tab", ("close_tabs", 1)),
    (r"close (?:this|the|that|current) (?:window|app)|close (?:it|that|this)", "Closing the window", ("close_window", None)),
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
for _exe, _word, _nice in _BROWSERS_TO_CLOSE:
    _RULES.append((rf"(?:close|exit|quit|shut)(?: (?:all|down))?(?: (?:the|my))? (?:{_word})(?: windows?| browser| tabs?)?",
                   f"Closing {_nice}", ("close_app", _exe)))
_MORE = re.compile(r"^(?:again|once more|one more time|(?:a )?(?:little|bit|lil) more|more|keep (?:going|scrolling)|a bit more|do it again)$")
_last: dict = {"action": None, "at": 0.0, "label": ""}


def _collapse_stutter(t: str) -> str:
    """'close the close the tab' -> 'close the tab': drop a word group said twice in a row (22 Dec: a stutter sent a
    plain "close this tab" to the model, which pressed Ctrl+W blind and answered "Done, boss.")."""
    words = t.split()
    changed = True
    while changed:
        changed = False
        for n in range(min(4, len(words) // 2), 0, -1):
            for i in range(len(words) - 2 * n + 1):
                if words[i:i + n] == words[i + n:i + 2 * n]:
                    del words[i + n:i + 2 * n]
                    changed = True
                    break
            if changed:
                break
    return " ".join(words)


def _norm(text: str) -> str:
    t = (text or "").lower().strip()
    t = re.sub(r"[.!?,]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^(?:(?:hey|hi|ok|okay|hay|a) ?)?line\b ?", "", t)
    t = re.sub(r"^" + _FILL, "", t)
    t = re.sub(r" (?:please|now|for me)$", "", t)
    # how the recognizer writes a short "pause it" over a playing video (18 Dec: "Ozit", "Ozzit")
    t = re.sub(r"^(?:o+z+ ?it|pose it|paws it|pores it|pours it|polls it)$", "pause it", t.strip())
    return _collapse_stutter(t.strip())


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


def _short(title: str) -> str:
    return (title or "that window")[:40]


def _browser(title: str) -> bool:
    return (title or "").lower().endswith(_BROWSERS)


_NEW_TAB_WAIT = 1.5          # Chrome draws its new-tab page in ~31 ms; a browser that never shows one is not assumed to have


def _new_tab(hwnd: int, title: str) -> str:
    """Ctrl+T, then read the title back: a new tab shows its own 'New Tab' page (measured at 31 ms on Chrome)."""
    from .win_input import title as win_title
    if not _browser(title):
        return f"{_short(title)} isn't a browser, so there's no tab strip to add a tab to."
    _keys("ctrl", "t")
    end = time.monotonic() + _NEW_TAB_WAIT
    while time.monotonic() < end:
        now = (win_title(hwnd) or "").lower()
        if "new tab" in now or "newtab" in now:
            return "Opened a new tab."                  # the front tab is a new-tab page: that is the tab they asked for
        time.sleep(0.02)
    return "I pressed Ctrl+T, but no new tab opened."


def _switch_tab(hwnd: int, keys: tuple) -> str:
    """Ctrl+Tab / Ctrl+Shift+Tab, and say so only when the front tab really changed."""
    from .win_input import title as win_title
    before = win_title(hwnd)
    _keys(*keys)
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        if win_title(hwnd) != before:
            return "Switched tabs."
        time.sleep(0.02)
    return "The tab in front didn't change."


# what each plain key action leaves behind, in the words to say (no state is readable for these, so no state is claimed)
_KEYS_SAID = {("ctrl", "home"): "Went to the top.", ("ctrl", "end"): "Went to the bottom.",
              ("alt", "left"): "Went back.", ("alt", "right"): "Went forward.", ("f5",): "Refreshed the page.",
              ("ctrl", "plus"): "Zoomed in.", ("ctrl", "minus"): "Zoomed out.", ("ctrl", "zero"): "Zoom back to normal."}


def run(action: tuple, hwnd: int, title: str) -> str:
    """Do the action on the window in front, and return the sentence to say: it is built from what the action's own
    result shows (the window list, the title, the tab strip), never from what the command was called."""
    from .win_input import focus, title as win_title
    kind, arg = action
    if not focus(hwnd):
        return f"I couldn't bring {_short(title)} to the front, so I didn't touch it."
    time.sleep(0.08)
    if kind == "wheel":
        _wheel(hwnd, arg)
        return "Scrolled down." if arg < 0 else "Scrolled up."
    if kind == "keys":
        keys = tuple(arg)
        if keys == ("ctrl", "t"):
            return _new_tab(hwnd, title)
        if keys in (("ctrl", "tab"), ("ctrl", "shift", "tab")):
            return _switch_tab(hwnd, keys)
        _keys(*keys)
        return _KEYS_SAID.get(keys, "Done.")
    if kind == "close_tabs":
        if not _browser(title):
            return f"{_short(title)} isn't a browser, so it has no tabs to close."     # Ctrl+W there would close a document
        before = win_title(hwnd)
        if arg:
            _keys("ctrl", "w")
            end = time.monotonic() + 1.5
            while time.monotonic() < end and _u.IsWindow(hwnd) and win_title(hwnd) == before:
                time.sleep(0.05)
            if not _u.IsWindow(hwnd) or win_title(hwnd) != before:
                return "Closed that tab."
            return "I pressed Ctrl+W, but that tab is still showing."
        _keys("ctrl", "shift", "w")            # every tab in this window: Windows closes the window with them
        from .windows_layout import gone
        closed, _left = gone([hwnd], 3.0)
        return "Closed every tab, so that window is gone too." if closed else \
            "I sent close to every tab, but that window is still open."
    if kind == "close_window":
        _keys("alt", "f4")
        from .windows_layout import gone
        closed, _left = gone([hwnd], 3.0)
        return "Closed it." if closed else f"I sent close to {_short(title)}, but it is still open."
    if kind == "close_app":
        from .windows_layout import close_windows
        out = close_windows(arg)
        if out["status"] == "failed":
            return out["error"]
        name = out["app"].title()
        if out["still_open"]:
            return f"Closed {out['closed']} of {out['closed'] + out['still_open']} {name} windows; the rest are still open."
        return f"Closed {out['closed']} {name} window{'' if out['closed'] == 1 else 's'}."
    if kind == "video":
        if "youtube" in title.lower():
            _keys(arg)
            return {"k": "Play / pause.", "m": "Mute.", "f": "Full screen."}.get(arg, "Done.")
        if arg == "k":
            _keys("space")          # most players pause on space
            return "Play / pause."
        return f"Mute and full screen only work on a YouTube video, and this is {_short(title)}."
    return "Done."


_STOP_WAIT = 1.0             # the task's own handler writes CANCELLED within a few ms of the cancel


async def stop_running() -> str:
    """Stop the task that is running, and say what really happened (22 Dec: "Okay stop." was answered "Stopped, boss."
    with nothing running at all, because the words never reached a rule that could check)."""
    from . import db
    from .supervisor import supervisor
    # a task row can say RUNNING without anything running (a backend that was killed mid-task left it behind): only what
    # the supervisor still holds is running
    live = {tid for tid, fut in getattr(supervisor, "_tasks", {}).items() if not fut.done()}
    rows = db.query("SELECT id, instruction FROM tasks WHERE status IN ('CREATED','PLANNING','RUNNING','SYNTHESIZING') "
                    "AND COALESCE(target_device, '') != 'phone' ORDER BY created_at DESC LIMIT 10")
    running = [r for r in rows if r["id"] in live]
    if not running:
        return "Nothing was running, so there was nothing to stop."
    task_id = running[0]["id"]
    name = re.sub(r"[\s,;]+(?:and|then|to)?[.!]*$", "", (running[0]["instruction"] or "that task").strip()) or "that task"
    name = name if len(name) <= 60 else name[:57] + "..."
    supervisor.cancel(task_id)
    status = ""
    end = time.monotonic() + _STOP_WAIT
    while time.monotonic() < end:                # the task's own handler writes the new status
        status = str((db.get("tasks", "id", task_id) or {}).get("status") or "")
        if status in ("CANCELLED", "COMPLETED", "FAILED"):
            break
        await asyncio.sleep(0.02)
    if status == "CANCELLED":
        return f"Stopped: {name}."
    if status in ("COMPLETED", "FAILED"):
        return f"I didn't stop anything — {name} had already finished."
    return f"I asked it to stop, but it's still running: {name}."


def close_tabs(count: int = 1) -> dict:
    """Close tabs in the window in front (never the Line bar): 1 is the tab showing, 2 closes it and the next,
    0 closes every tab in that window (Ctrl+Shift+W, so the window goes with them)."""
    hwnd, title = target_window()
    if not hwnd:
        return {"status": "failed", "error": "No app window in front to close tabs in."}
    if not title.lower().endswith(_BROWSERS):
        return {"status": "failed", "error": f"{title[:60]} isn't a browser, so it has no tabs to close."}
    if count <= 0:
        return {"status": "closed", "window": title[:70], "tabs": "all", "said": run(("close_tabs", 0), hwnd, title)}
    said = []
    for _ in range(max(1, min(int(count), 9))):
        if not _u.IsWindow(hwnd):
            break
        said.append(run(("close_tabs", 1), hwnd, title))
    closed = [s for s in said if s.startswith("Closed")]
    return {"status": "closed" if closed else "failed", "window": title[:70], "tabs": len(closed),
            "said": said[-1] if said else "No window left to close tabs in."}


def close_windows(app: str = "", count: int = 0) -> dict:
    """Close whole windows like the X button: every window of `app` ("chrome", "edge", ...), or the front-most
    `count`; an empty `app` closes the window in front (never the Line bar)."""
    if app.strip():
        from .windows_layout import close_windows as _close_app_windows
        return _close_app_windows(app, count)
    hwnd, title = target_window()
    if not hwnd:
        return {"status": "failed", "error": "No app window in front to close."}
    said = run(("close_window", None), hwnd, title)
    return {"status": "closed" if said.startswith("Closed") else "failed", "window": title[:70], "said": said}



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
    if match(text):
        return None        # "open a new tab" is one of the instant commands: a keypress, never a look at the screen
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
    blind = False
    try:
        what = await screen_click.act(hwnd, words)
    except Exception as e:  # noqa: BLE001
        log.warning("INSTANT screen %r failed: %s", words, e)
        what, blind = None, True
    done(bool(what))
    log.info("INSTANT screen %r on %r -> %r in %d ms", words[:60], title[:50], what, (time.perf_counter() - t0) * 1000)
    if what == screen_click.ALREADY_TEXT:
        return "It's already open."
    if what:
        # a control was clicked, not a page opened (22 Dec: "Open a new tab." was answered "Opened plus icon to open new tab.")
        if re.search(r"\b(?:icon|button|menu|checkbox|toggle|switch)\b", what, re.I):
            return f"Clicked {what}."
        return f"Opened {what}."
    if blind:      # the model never answered (a 503): say that, instead of claiming the page is not there (21 Dec)
        return "I couldn't look at your screen just now (the model didn't answer). Ask me again in a moment."
    if re.search(r"\b(?:this|that|it|one|first|second|third|fourth|fifth|last|next|top)\b", _norm(words)):
        return "I can't see that on your screen."    # a pure pointer to the screen: say so at once, no 30 s detour
    return await _play_named(words)                   # a name not on screen: find it (a video) or let the normal route search


async def _screen_skip(text: str) -> str | None:
    """"skip that" / "skip the ad": the only way to know there is a Skip button is to look at the window. Says what it
    found, so a skip is only reported when a click on it really happened (22 Dec: it answered "Understood, skipping that.")."""
    if not re.fullmatch(r"skip(?: (?:that|this|it|the ad|ad|the ads|ads|the intro|ahead|forward|now|please))*", _norm(text)):
        return None
    hwnd, title = browser_window("video")
    if not hwnd:
        return "No browser is open, so nothing is playing and there is nothing to skip."
    from . import screen_click
    from .chain import _step
    done = _step("screen_click", {"target": "the Skip button"})
    t0 = time.perf_counter()
    try:
        what = await screen_click.act(hwnd, "the Skip button on the video (Skip Ad or Skip)")
    except Exception as e:  # noqa: BLE001
        log.warning("INSTANT skip on %r failed: %s", title[:50], e)
        done(False)
        return "I couldn't look at your screen just now (the model didn't answer). Ask me again in a moment."
    done(bool(what) and what != screen_click.ALREADY_TEXT)
    log.info("INSTANT skip on %r -> %r in %d ms", title[:50], what, (time.perf_counter() - t0) * 1000)
    if what == screen_click.ALREADY_TEXT:
        return "There's no ad on screen to skip."
    if what:
        return f"Clicked the Skip button ({what})." if "skip" not in str(what).lower() else f"Clicked {what}."
    return "I don't see a Skip button on screen."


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
    res = await _web([found[0]["url"]])
    done(bool(res["shown"]))
    log.info("INSTANT play named %r -> %s (%s) in %d ms", q, found[0]["title"][:60], found[0]["url"], (time.perf_counter() - t0) * 1000)
    if not res["shown"]:
        return f"I found {found[0]['title'][:60]} on YouTube, but the page didn't open."
    return f"Opened {found[0]['title'][:70]} on YouTube."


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


_NOT_DONE = re.compile(r"^(?:i couldn|i pressed|i sent|i asked|nothing was|no |there|the tab|\S+ isn't a browser)")


def _did(said: str) -> bool:
    """Whether the sentence says the action happened (the bar's step light follows the same words the person hears)."""
    return bool(said) and not _NOT_DONE.match(said)


async def try_handle(text: str) -> str | None:
    if sys.platform != "win32":
        return None
    m = match(text)
    if m and m[1][0] == "quit_line":                  # Line itself: no window to look at, nothing to check first
        from . import line as line_state
        from .chain import _step
        done = _step("instant_command", {"label": m[0]})
        out = line_state.request_quit("Closing Line.")
        done(True)
        log.info("INSTANT %s -> stopping Line", m[0])
        return out
    if m and m[1][0] == "stop":                       # nothing to look at: the running task is the state that changes
        from .chain import _step
        done = _step("instant_command", {"label": m[0]})
        out = await stop_running()
        done(_did(out))
        log.info("INSTANT %s -> %r", m[0], out)
        return out
    picked = (await _screen_skip(text) or await _latest_video(text) or await _open_channel(text)
              or await _type_into(text) or await _open_file(text) or await _screen_pick(text))
    if picked:
        return picked
    if not m:
        if len(text) < 40:
            log.info("INSTANT no match for %r (normalised %r)", text, _norm(text))
        return None
    label, action = m
    hwnd, title = target_window()
    if action[0] == "close_tabs" or (action[0] == "keys" and tuple(action[1]) == ("ctrl", "t")):
        bh, bt = browser_window("")                  # tabs belong to the browser, even when another app is in front
        if bh:
            hwnd, title = bh, bt
    if not hwnd:
        log.info("INSTANT %s skipped: no app window in front", label)
        return None
    from .chain import _step
    done = _step("instant_command", {"label": label, "window": title[:60]})
    t0 = time.perf_counter()
    try:
        out = await asyncio.to_thread(run, action, hwnd, title)
    except Exception as e:  # noqa: BLE001
        log.warning("INSTANT %s FAILED on %r: %s", label, title[:60], e)
        done(False)
        return None
    done(_did(out))
    _last.update(action=action, at=time.monotonic(), label=label)
    log.info("INSTANT %s on %r -> %r in %d ms", label, title[:60], out, (time.perf_counter() - t0) * 1000)
    return out
