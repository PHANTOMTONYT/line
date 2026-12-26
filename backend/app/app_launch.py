"""Open any installed Windows app by name, fast and without a model: "open Premiere Pro", "open camera", "launch calendar".

Windows lists every Start-menu app (classic programs and Store apps such as Camera, Calendar, Clock) with Get-StartApps.
That takes about 2 s, so the list is read once in the background at startup and cached; opening is then
`explorer shell:AppsFolder\\<AppID>`, the same thing the Start menu does (well under a second).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time

_apps: list[dict] = []
_loaded_at = 0.0
_lock = threading.Lock()

ALIASES = {                       # spoken name -> words in the Start-menu name
    "premiere": "premiere pro", "pr": "premiere pro", "photoshop": "photoshop", "ps": "photoshop",
    "after effects": "after effects", "ae": "after effects", "word": "word", "excel": "excel",
    "powerpoint": "powerpoint", "ppt": "powerpoint", "vs code": "visual studio code", "vscode": "visual studio code",
    "code": "visual studio code", "explorer": "file explorer", "files": "file explorer", "my files": "file explorer",
    "file manager": "file explorer", "alarm": "clock", "alarms": "clock", "timer": "clock", "webcam": "camera",
    "settings": "settings", "control panel": "control panel", "terminal": "terminal", "cmd": "command prompt",
    "calculator": "calculator", "calc": "calculator", "store": "microsoft store", "photos": "photos", "gallery": "photos",
    "mail": "mail", "outlook": "outlook", "teams": "teams", "task manager": "task manager", "snipping tool": "snipping tool",
}
FOLDERS = {"downloads": "Downloads", "documents": "Documents", "desktop": "Desktop", "pictures": "Pictures",
           "videos": "Videos", "music": "Music"}
_OPEN = re.compile(r"^\s*(?:hey\s+line[,\s]+)?(?:please\s+|can you\s+|could you\s+)?(?:open|launch|start|run|bring up)\s+"
                   r"(?:up\s+)?(?:the\s+|my\s+|a\s+)?(.+?)(?:\s+(?:app|application|program|folder))?"
                   r"(?:\s+(?:on|in)\s+(?:my\s+|the\s+)?(?:pc|laptop|computer|desktop|windows))?\s*(?:please)?[.!]?\s*$", re.I)
_NOT_AN_APP = re.compile(r"\b(?:and|then|search|play|video|song|tab|browsers?|windows|side by side|website|site|link|"
                         r"phone|mobile|\.com|https?|youtube|gmail|maps)\b", re.I)

# "record the screen": Windows' own recorder, not an app to launch (22 Dec: the model chose the Game Bar app, and the
# Start menu has no "Xbox Game Bar" to launch, so nothing recorded)
_RECORD_START = re.compile(
    r"^\s*(?:hey\s+line[,\s]+)?(?:please\s+|can you\s+|could you\s+)?(?:"
    r"(?:start|begin)\s+(?:a\s+|the\s+|my\s+)?(?:screen\s+|video\s+)?record(?:ing)?"
    r"(?:\s+(?:of\s+|on\s+)?(?:the\s+|my\s+|your\s+)?(?:whole\s+|entire\s+)?(?:screen|display|desktop|pc|laptop|computer))?"
    r"|(?:record|capture)\s+(?:the\s+|my\s+|a\s+)?(?:whole\s+|entire\s+)?(?:screen|display|desktop|pc|laptop|computer)"
    r"(?:\s*(?:screen|video|recording))?"
    r"|screen\s*record(?:ing)?"
    r")(?:\s+(?:for\s+me|now|please))*\s*[.!]*\s*$", re.I)
_RECORD_STOP = re.compile(
    r"^\s*(?:hey\s+line[,\s]+)?(?:please\s+|can you\s+|could you\s+)?(?:"
    r"stop\s+(?:the\s+|my\s+|a\s+|that\s+)?(?:screen\s+|video\s+)?record(?:ing)?"
    r"|(?:end|finish|halt)\s+(?:the\s+|my\s+|that\s+|this\s+)?(?:screen\s+|video\s+)?record(?:ing)?"
    r")(?:\s+(?:now|please))*\s*[.!]*\s*$", re.I)
_RECORDER = {"game bar", "gamebar", "xbox game bar", "xbox gamebar", "screen recorder", "screen recording", "recorder"}
_CLOSE = re.compile(r"^\s*(?:hey\s+line[,\s]+)?(?:please\s+|can you\s+|could you\s+)?(?:close|quit|exit)\s+"
                    r"(?:the\s+|my\s+|this\s+|that\s+)?(.+?)(?:\s+(?:app|application|program|window))?\s*"
                    r"(?:please)?\s*[.!]?\s*$", re.I)


def available() -> bool:
    return sys.platform == "win32"


def _load() -> None:
    global _apps, _loaded_at
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
                             capture_output=True, text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        rows = json.loads(out.stdout or "[]")
        rows = rows if isinstance(rows, list) else [rows]
        with _lock:
            _apps = [{"name": r["Name"], "id": r["AppID"]} for r in rows if r.get("Name") and r.get("AppID")]
            _loaded_at = time.time()
    except Exception:
        pass


def warm() -> None:
    """Read the app list in the background (called at startup)."""
    if available():
        threading.Thread(target=_load, name="start-apps", daemon=True).start()


def cached_names() -> list[str]:
    """The Start-menu names already read at startup (empty before the background load finishes). Used as
    recognition hints, so this must never block: warming is what reads the list."""
    return [a["name"] for a in _apps]


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+ ]", " ", s.lower()).split())


def find(name: str) -> dict | None:
    """The best Start-menu match for a spoken app name, or None."""
    if not _apps or time.time() - _loaded_at > 3600:
        _load()
    q = _norm(name)
    q = ALIASES.get(q, q)
    words = q.split()
    if not words:
        return None
    best, best_score = None, 0.0
    for app in _apps:
        n = _norm(app["name"])
        nw = n.split()
        if n == q:
            score = 100.0
        elif all(w in nw for w in words):
            score = 50.0 - len(nw) + (5 if nw[: len(words)] == words else 0)
        elif len(q) >= 4 and n.startswith(q):
            score = 30.0 - len(nw)
        else:
            continue
        if any(bad in n for bad in ("uninstall", "readme", "help", "documentation", "release notes")):
            score -= 40
        if score > best_score:
            best, best_score = app, score
    return best if best_score > 0 else None


def parse(text: str) -> str | None:
    m = _OPEN.match(text)
    if not m or _NOT_AN_APP.search(m.group(1)):
        return None
    name = m.group(1).strip()
    return name if 0 < len(name) <= 40 else None


def just_opened(app: str, within: float = 15.0) -> bool:
    """True when Line itself opened this app seconds ago, so its window may only just be appearing."""
    return (bool(_last_opened["name"]) and _norm(_last_opened["name"]) == _norm(app)
            and time.time() - _last_opened["at"] < within)


def _where_short(where: str) -> str:
    """"C:\\Users\\chand\\Videos\\Captures" -> "your Videos\\Captures folder", the way a person says it."""
    where = (where or "").rstrip("\\/")
    if not where:
        return "your Videos folder"
    return f"your {os.path.basename(os.path.dirname(where))}\\{os.path.basename(where)} folder"


def record_said(res: dict) -> str:
    """The sentence for what the recorder really did, read off its result rather than the keypress it sent."""
    if res.get("status") == "recording":
        if res.get("already"):
            return f"Already recording — {res.get('seconds', 0)} seconds so far. Say stop recording when you're done."
        lead = "Windows' screen recording was switched off, so I switched it on. " if res.get("switched_on") else ""
        return f"{lead}Recording the screen. The clip will be in {_where_short(res.get('where'))}."
    if res.get("status") == "saved":
        mb = (res.get("size") or 0) / (1024 * 1024)
        return (f"Stopped. {os.path.basename(res.get('file') or 'the clip')} is saved in "
                f"{_where_short(res.get('where'))} ({mb:.1f} MB).")
    if res.get("status") == "idle":
        return "Nothing is recording, so there's nothing to stop."
    return f"I couldn't start a screen recording: {res.get('error') or 'Windows wrote no clip'}."


def record(stop: bool = False) -> dict:
    """Start or stop a screen recording with Windows' own recorder, shaped like the other tool results."""
    from . import screen_record
    res = screen_record.stop() if stop else screen_record.start()
    return {**res, "app": "Screen recording", "said": record_said(res)}


def record_action(text: str) -> str:
    """"record the screen" -> "start", "stop recording" -> "stop", anything else -> ""."""
    t = (text or "").strip()
    if _RECORD_STOP.match(t):
        return "stop"
    return "start" if _RECORD_START.match(t) else ""


def close_said(out: dict) -> str:
    """What the window list shows after a close, never what the rule asked for."""
    if out.get("status") == "failed":
        return out.get("error") or "I couldn't close it."
    name = (out.get("app") or "that app").title()
    if out.get("still_open"):
        return f"Closed {out['closed']} of {out['closed'] + out['still_open']} {name} windows; the rest are still open."
    return f"Closed {out['closed']} {name} window{'' if out['closed'] == 1 else 's'}."


def open_app(name: str) -> dict:
    """Open an installed app (or a known folder) by name."""
    key = _norm(name)
    if key in _RECORDER:            # the Game Bar records by chord, so "open Game Bar" is a recording, not a launch
        from . import screen_record
        return record(stop=bool(screen_record.recording()))
    if key in FOLDERS or key.removesuffix(" folder") in FOLDERS:
        path = os.path.join(os.path.expanduser("~"), FOLDERS[key.removesuffix(" folder")])
        os.startfile(path)
        return {"status": "opened", "app": FOLDERS[key.removesuffix(" folder")] + " folder"}
    app = find(name)
    if not app:
        return {"status": "not_found", "error": f"I couldn't find an app called {name} on this PC."}
    if os.name == "nt":                              # already open: bring it up instead of starting a second copy
        try:
            from . import windows_layout
            h = windows_layout.find_by_title(app["name"])
            if h:
                windows_layout.bring_front(h)
                return {"status": "opened", "app": app["name"], "reused": True}
        except Exception:
            pass
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app['id']}"], creationflags=subprocess.CREATE_NO_WINDOW)
    return {"status": "opened", "app": app["name"]}


_last_opened = {"name": "", "at": 0.0}
_last_sum = {"expr": "", "at": 0.0}
_CALC_OPEN = re.compile(r"^\s*(?:please\s+)?(?:open|launch|start)\s+(?:the\s+|my\s+)?calculator(?:\s+app)?\s*(?:,|and|then)\s*(.+)$", re.I)
_MATH_VERB = re.compile(r"^\s*(?:and\s+|then\s+)?(?:please\s+)?(?:search|calculate|compute|type|do|work out|enter|put|find|"
                        r"what(?:'s| is)|how much is)\s+(?:for\s+|in\s+)?(.+?)\s*(?:(?:in|on|using)\s+(?:the\s+)?calculator)?[?.!]*\s*$", re.I)
_OPS = [(r"\bmultiplied by\b|\btimes\b|\binto\b|\bx\b|×", "*"), (r"\bdivided by\b|\bover\b|÷", "/"),
        (r"\bplus\b|\badd\b", "+"), (r"\bminus\b|\bless\b", "-"), (r"\bpoint\b", ".")]


def math_expr(words: str) -> str | None:
    """"30 plus 44" -> "30+44"; None when it isn't plain arithmetic."""
    e = words.lower().replace(",", "")
    for pattern, op in _OPS:
        e = re.sub(pattern, op, e)
    e = re.sub(r"\s+", "", e)
    if re.fullmatch(r"[\d.()]+(?:[-+*/][\d.()]+)+", e):
        return e
    return None


def _value(expr: str) -> str:
    import ast
    import operator
    ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
    def ev(n):
        if isinstance(n, ast.BinOp) and type(n.op) in ops:
            return ops[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        raise ValueError
    try:
        v = ev(ast.parse(expr, mode="eval").body)
        return str(int(v)) if float(v).is_integer() else f"{v:.6g}"
    except Exception:
        return ""


_NUM = r"\d[\d,]*(?:\.\d+)?"
_OP_WORDS = r"(?:plus|add|minus|less|times|into|x|×|multiplied by|divided by|over|÷|\+|-|\*|/)"


_UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                                     "fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()) if w != "_"}
_SCALES = {"hundred": 100, "thousand": 1000, "lakh": 100000, "lakhs": 100000, "million": 1000000}


def words_to_digits(text: str) -> str:
    """'thirty five into forty four' -> '35 into 44'. Speech often writes 'forty for' / 'twenty to': after a tens word,
    'for' is 4 and 'to'/'too' is 2. Digits already in the text are left alone."""
    words = re.findall(r"\S+", text)
    out, i = [], 0
    while i < len(words):
        w = words[i].lower().strip(".,!?")
        if w in _UNITS or w in _TENS or (w in _SCALES and i + 1 < len(words)):
            total, cur, j = 0, 0, i
            while j < len(words):
                x = words[j].lower().strip(".,!?").replace("-", " ")
                parts = x.split()
                if len(parts) == 2 and parts[0] in _TENS and parts[1] in _UNITS:          # "thirty-five"
                    cur += _TENS[parts[0]] + _UNITS[parts[1]]
                elif x in _UNITS:
                    cur += _UNITS[x]
                elif x in _TENS:
                    cur += _TENS[x]
                    nxt = words[j + 1].lower().strip(".,!?") if j + 1 < len(words) else ""
                    if nxt in ("for", "fore"):
                        cur += 4; j += 1
                    elif nxt in ("to", "too") and (j + 2 >= len(words) or not re.match(r"\d|[a-z]+ty$", words[j + 2].lower())):
                        cur += 2; j += 1
                elif x in _SCALES:
                    cur = max(cur, 1) * _SCALES[x]
                    if _SCALES[x] >= 1000:
                        total, cur = total + cur, 0
                elif x == "and" and j > i and words[j - 1].lower().strip(".,!?") in _SCALES and j + 1 < len(words) and words[j + 1].lower().strip(".,!?") in {**_UNITS, **_TENS}:
                    pass
                else:
                    break
                j += 1
            out.append(str(total + cur))
            i = j
        else:
            out.append(words[i])
            i += 1
    return " ".join(out)


def calc_expr(text: str) -> str | None:
    """The sum anywhere in a sentence about the calculator: '34 into 45', 'multiply 23 by 7', 'add 5 and 9',
    'subtract 18 from 56', 'divide 100 by 4', '(12 + 3) * 2'. None when there is no sum."""
    t = words_to_digits((text or "").lower().replace(",", ""))
    verb = re.search(rf"\b(multiply|add|sum|subtract|divide)\s+({_NUM})\s+(by|and|with|from|to)\s+({_NUM})", t)
    if verb:
        v, a, _, b = verb.groups()
        return {"multiply": f"{a}*{b}", "add": f"{a}+{b}", "sum": f"{a}+{b}", "subtract": f"{b}-{a}", "divide": f"{a}/{b}"}[v]
    chain = re.search(rf"\(?\s*{_NUM}\s*\)?(?:\s*{_OP_WORDS}\s*\(?\s*{_NUM}\s*\)?)+", t)
    return math_expr(chain.group(0)) if chain else None


def calculator_type(expr: str) -> bool:
    """Type the sum into Calculator (opening it if needed) and press Enter, so the answer shows in the app."""
    from . import win_input
    hwnd = win_input.find("Calculator")
    if not hwnd:
        open_app("calculator")
        hwnd = win_input.wait_for("Calculator", 6.0)
        time.sleep(0.6)                                   # the app draws its keypad a moment after the window appears
    if hwnd and not win_input.focus(hwnd):
        time.sleep(0.4)                                   # Windows sometimes refuses the first focus: try once more
        hwnd = win_input.find("Calculator") or hwnd
        if not win_input.focus(hwnd):
            return False
    if not hwnd:
        return False
    if not win_input.focus(hwnd):
        time.sleep(0.3)
        win_input.focus(hwnd)
    win_input.key("esc")
    win_input.type_text(expr.replace("*", "*") + "\n")
    return True


async def try_handle(text: str, device: str) -> str | None:
    """Spoken reply when the request is "open <an installed app>", else None (the agent takes it)."""
    if not available():
        return None
    from . import devices
    if devices.target() == "phone" or (device == "phone" and devices.target() != "desktop"):
        return None
    import asyncio
    recording = record_action(text)
    if recording:
        out = await asyncio.to_thread(record, recording == "stop")
        import logging
        logging.getLogger("line.record").info("  RECORD  %r -> %s %s", text[:80], out["status"],
                                              out.get("file") or out.get("error", ""))
        return out["said"]
    closing = _CLOSE.match(text)
    if closing and closing.group(1).strip() and not _NOT_AN_APP.search(closing.group(1)):
        from . import windows_layout
        name = closing.group(1).strip()
        _pretty, windows = await asyncio.to_thread(windows_layout.app_windows, name)
        if not windows and just_opened(name):              # "open the calculator" and "close it" 60 ms later: its
            end = time.monotonic() + 3.0                   # window is still drawing, so give it the moment it needs
            while not windows and time.monotonic() < end:
                await asyncio.sleep(0.15)
                _pretty, windows = await asyncio.to_thread(windows_layout.app_windows, name)
        if windows:                                        # only an app that has a window open: never a guess
            out = await asyncio.to_thread(windows_layout.close_windows, name)
            return close_said(out)
    m = _CALC_OPEN.match(text)
    said_sum = calc_expr(text)
    if said_sum:
        _last_sum.update(expr=said_sum, at=time.time())        # "do it on the calculator" later means this sum
    calc_recent = _last_opened["name"] == "Calculator" and time.time() - _last_opened["at"] < 900
    if not calc_recent and said_sum:                              # a Calculator window open on screen counts too
        from . import win_input
        calc_recent = bool(await asyncio.to_thread(win_input.find, "Calculator"))
    math_m = _MATH_VERB.match(m.group(1)) if m else (_MATH_VERB.match(text) if calc_recent or "calculator" in text.lower() else None)
    expr = math_expr(math_m.group(1)) if math_m else (math_expr(m.group(1)) if m else None)
    names_calc = "calculator" in text.lower() or bool(re.search(r"\bcalc\b", text, re.I))
    if not expr and (calc_recent or names_calc):
        expr = said_sum                                 # the sum anywhere in a sentence about the calculator
    if not expr and names_calc and _last_sum["expr"] and time.time() - _last_sum["at"] < 600 \
            and not _CALC_OPEN.match(text) and not re.match(r"^\s*(?:open|launch|start)\s+(?:the\s+|my\s+)?calc", text, re.I):
        expr = _last_sum["expr"]                        # "do it on my calculator" right after saying the sum
    if expr:
        from .chain import _step
        done = _step("open_app", {"app": "Calculator"})       # a "Calculator" row in the bar's steps
        ok = await asyncio.to_thread(calculator_type, expr)
        done(ok)
        import logging
        logging.getLogger("line.calc").info("  CALC  %r -> typed %s into Calculator: %s", text[:120], expr, "ok" if ok else "FAILED (window not found or focus refused)")
        _last_opened.update(name="Calculator", at=time.time())
        value = _value(expr)
        if not ok:                                     # strict: a sum for the calculator never goes to a web calculator (18 Dec)
            return "I opened the Calculator but Windows didn't let me type into it. Click it once and say it again."
        return f"{value}. It's on the calculator." if value else "Typed it into the calculator."
    name = parse(text)
    if not name:
        return None
    key = _norm(name)
    from .windows_layout import _SITE_NAME
    if key in {v.strip(" /") for v in _SITE_NAME.values()} and not re.search(r"\b(?:app|desktop|application)\b", text, re.I):
        return None             # "open GitHub" means github.com, not the GitHub Desktop app (unless they say "app")
    if key not in FOLDERS and key.removesuffix(" folder") not in FOLDERS and not await asyncio.to_thread(find, name):
        return None
    out = await asyncio.to_thread(open_app, name)
    if out["status"] == "opened":
        _last_opened.update(name=out["app"], at=time.time())
    return f"Opening {out['app']}." if out["status"] == "opened" else None
