"""Look once, click once (Windows).

A screenshot of the window in front, one vision call to the quick model ("where is the first video?"), then the real
pointer glides there and clicks, so the viewer sees it move. About 2-3 s, where Windows-MCP spent 20 s+ reading the
screen and still could not see inside Brave's page (it gets ~2 KB of it).
"""
from __future__ import annotations

import asyncio
import base64
import ctypes
import io
import json
import logging
import re
import sys
import time

log = logging.getLogger("line.screen_click")

if sys.platform == "win32":
    _u = ctypes.WinDLL("user32", use_last_error=True)
    _u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    _u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]

_PER_MONITOR_V2 = ctypes.c_void_p(-4)
ALREADY = (-1, -1, "already")      # the screen already shows what they asked for
ALREADY_TEXT = "__already__"
NOT_THERE = (-2, -2, "not there")   # the model answered clearly that it is not on screen


class _Physical:
    """Inside this block the thread works in real screen pixels (the laptop runs at 125% scaling)."""
    def __enter__(self):
        self.old = _u.SetThreadDpiAwarenessContext(_PER_MONITOR_V2)
    def __exit__(self, *exc):
        _u.SetThreadDpiAwarenessContext(ctypes.c_void_p(self.old))


def _grab(hwnd: int):
    """Screenshot of the window (real pixels), its top-left corner, and the mouse pointer position."""
    from PIL import ImageGrab
    with _Physical():
        r = (ctypes.c_long * 4)()
        _u.GetWindowRect(hwnd, ctypes.byref(r))
        img = ImageGrab.grab(bbox=(r[0], r[1], r[2], r[3]), all_screens=True)
        c = (ctypes.c_long * 2)()
        _u.GetCursorPos(ctypes.byref(c))
    return img, (r[0], r[1]), (c[0], c[1])


GRID = 1000
_TRANSIENT = (408, 429, 500, 502, 503, 504)


def _pixels(d: dict, w: int, h: int) -> tuple[int, int] | None:
    """A model's answer on the 0-1000 grid -> pixels in the image it was shown (None when there is no point).

    Vision models do not answer in the pixels of the image you send. Google's endpoint reports points on a 1000x1000
    grid whatever size it is given: a marker at (200, 150) of an 1100x652 image came back as (182, 230) on every try,
    which is exactly 200 * 1000/1100 and 150 * 1000/652. Read as pixels that put every click about a fifth of the
    screen too low (21 Dec: "click on the second video" clicked empty space under the row). Asking for the grid makes
    one answer mean the same thing for every provider."""
    if not isinstance(d.get("x"), (int, float)) or not isinstance(d.get("y"), (int, float)):
        return None
    if isinstance(d["x"], bool) or isinstance(d["y"], bool):
        return None
    return round(d["x"] / GRID * w), round(d["y"] / GRID * h)


async def _ask(p, prompt: str, b64: str, max_tokens: int = 1200, timeout: float = 15.0):
    """One vision question. The fast model first, the smart one if it is unavailable: Google's free tier answers 503
    'high demand' often enough that a single model made every look-and-click a coin toss (21 Dec: three of four looks
    hit it, and the owner was told "I can't see that on your screen" while the page was right there).

    Each attempt gets its own short budget: a look that waits on a busy provider took 160 s for "open new tab" once,
    and a person waiting for a click has no patience for that. A look that runs out of time now says so at once."""
    models = [p._fast] if p._smart == p._fast else [p._fast, p._smart]
    for model in models:
        try:
            return await p._get().chat.completions.create(
                model=model, max_completion_tokens=max_tokens, timeout=timeout,
                extra_body=p.no_think(),          # OpenRouter only: answer, don't think (other endpoints 400 on it)
                messages=[{"role": "user", "content": [{"type": "text", "text": prompt},
                                                       {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}]}])
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "status_code", None)
            busy = code in _TRANSIENT or type(e).__name__ in ("APITimeoutError", "APIConnectionError", "InternalServerError",
                                                              "RateLimitError")
            if model is not models[-1] and busy:
                log.info("LOOK: %s is unavailable (%s %s); asking %s", model, code or type(e).__name__, str(e)[:80], models[-1])
                continue
            raise


def _glide_click(x: int, y: int, dur: float = 0.45) -> None:
    with _Physical():
        p = (ctypes.c_long * 2)()
        _u.GetCursorPos(ctypes.byref(p))
        sx, sy, n = p[0], p[1], 24
        for i in range(1, n + 1):
            t = i / n
            e = t * t * (3 - 2 * t)
            _u.SetCursorPos(int(sx + (x - sx) * e), int(sy + (y - sy) * e))
            time.sleep(dur / n)
        time.sleep(0.08)
        _u.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.05)
        _u.mouse_event(0x0004, 0, 0, 0, 0)


async def locate(hwnd: int, target: str) -> tuple[int, int, str] | None:
    """Screen position (physical pixels) of `target` in the window, or None when the model cannot see it."""
    from .agent import _provider
    p = _provider()
    if p is None:
        return None
    t0 = time.perf_counter()
    img, (ox, oy), _cur = await asyncio.to_thread(_grab, hwnd)
    scale = img.width / 1100 if img.width > 1100 else 1.0     # smaller image, quicker answer; still enough to find a thumbnail
    small = img.resize((round(img.width / scale), round(img.height / scale))) if scale > 1 else img
    buf = io.BytesIO()
    small.convert("RGB").save(buf, "JPEG", quality=82)
    b64 = base64.b64encode(buf.getvalue()).decode()
    prompt = (f"This screenshot ({small.width}x{small.height} pixels) is the window the user is looking at. Find: {target}. "
              'Reply with JSON only, on one line: {"x": <int>, "y": <int>, "what": "<at most 6 words>"} giving the centre '
              'of the thing to click as a position on a 0-1000 grid, where 0 is the left or top edge and 1000 is the right '
              'or bottom edge (never image pixels). If it is not visible, reply {"x": null}.')
    resp = await _ask(p, prompt, b64)                     # 1200 tokens: room even if the model thinks first (300 ran out: empty answer)
    raw = (resp.choices[0].message.content or "").strip()
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    spot = _pixels(d, img.width, img.height)
    if not spot:
        log.info("LOOK %r: not found in %.2f s (%s)", target[:60], time.perf_counter() - t0, raw[:120])
        return None
    x, y = ox + spot[0], oy + spot[1]
    log.info("LOOK %r -> (%d, %d) %r in %.2f s via %s", target[:60], x, y, str(d.get("what", ""))[:60],
             time.perf_counter() - t0, p._fast)
    return x, y, str(d.get("what") or "")


async def click(hwnd: int, target: str) -> str | None:
    """Find `target` in the window and click it with the real pointer. Returns what was clicked, or None."""
    from .win_input import focus
    await asyncio.to_thread(focus, hwnd)
    await asyncio.sleep(0.15)
    spot = await locate(hwnd, target)
    if not spot:
        return None
    x, y, what = spot
    await asyncio.to_thread(_glide_click, x, y)
    return what or target


async def act(hwnd: int, words: str) -> str | None:
    """The general case: the user's own words ("click this video", "open Fireship's channel", "play the second one")
    and a look at the window; the model decides which one thing they mean, the real pointer clicks it. Returns what was
    clicked, or None when it is not on the screen (the caller then does the normal thing)."""
    from .agent import _provider
    from .win_input import focus
    p = _provider()
    if p is None:
        return None
    await asyncio.to_thread(focus, hwnd)
    await asyncio.sleep(0.15)
    for attempt in (1, 2):           # a page that is still loading gets a second look a moment later
        spot = await _find(p, hwnd, words)
        if spot is ALREADY:
            return ALREADY_TEXT
        if spot is NOT_THERE:
            return None                  # the model looked and said it is not on this screen: no second look
        if spot:
            x, y, what = spot
            await asyncio.to_thread(_glide_click, x, y)
            return what
        if attempt == 1:
            await asyncio.sleep(1.2)     # an unreadable answer (a page still loading): look once more
    return None


async def _find(p, hwnd: int, words: str) -> tuple[int, int, str] | None:
    t0 = time.perf_counter()
    img, (ox, oy), (cx, cy) = await asyncio.to_thread(_grab, hwnd)
    scale = img.width / 1100 if img.width > 1100 else 1.0
    small = img.resize((round(img.width / scale), round(img.height / scale))) if scale > 1 else img
    px, py = round((cx - ox) / scale), round((cy - oy) / scale)
    pointer = (f"The mouse pointer is at ({px}, {py}) in this image." if 0 <= px < small.width and 0 <= py < small.height
               else "The mouse pointer is not over this window.")
    buf = io.BytesIO()
    small.convert("RGB").save(buf, "JPEG", quality=82)
    b64 = base64.b64encode(buf.getvalue()).decode()
    prompt = (f'The user is looking at this window ({small.width}x{small.height} pixels) and said: "{words}". '
              "Work out the ONE thing on screen they want clicked: a video, a channel name, a link, a button, a tab. "
              f"{pointer} 'This', 'that' or 'it' means the item under or nearest the pointer, or the most prominent one "
              "if the pointer is not on an item. 'First', 'second' and so on count the normal items of the main list, "
              "top to bottom then left to right (skip ads; skip Shorts only when normal videos are also shown). If the screen already IS what they asked for (that page or video is already open), reply {\"x\": null, \"already\": true}. A name ('the rust in "
              "100 seconds video', 'Fireship channel') means the item whose title or name best matches it. "
              'Reply with JSON only, on one line: {"x": <int>, "y": <int>, "what": "<its title or name as shown, at most 6 words>"} '
              'at the centre of that item as a position on a 0-1000 grid, where 0 is the left or top edge and 1000 is the '
              'right or bottom edge (never image pixels), or {"x": null, "why": "<at most 8 words>"} if it is not on this screen.')
    resp = await _ask(p, prompt, b64)                     # 1200 tokens: room even if the model thinks first (300 ran out: empty answer)
    raw = (resp.choices[0].message.content or "").strip()
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    if d.get("already"):
        log.info("ACT %r: already open (%.2f s)", words[:60], time.perf_counter() - t0)
        return ALREADY
    spot = _pixels(d, img.width, img.height)
    if not spot:
        log.info("ACT %r: not on screen in %.2f s (finish=%s) %s", words[:60], time.perf_counter() - t0,
                 resp.choices[0].finish_reason, raw[:140] or "(empty answer)")
        return NOT_THERE if ("x" in d and d.get("x") is None) else None
    x, y = ox + spot[0], oy + spot[1]
    what = str(d.get("what") or "it")
    t1 = time.perf_counter()
    fine = await _refine(p, img, (ox, oy), (x, y), what, words)     # a close-up at full size: the first guess can be ~40 px off
    if fine:
        log.info("ACT refine %r: (%d, %d) -> (%d, %d) in %.2f s", what[:40], x, y, fine[0], fine[1], time.perf_counter() - t1)
        x, y = fine
    log.info("ACT %r -> click (%d, %d) %r in %.2f s via %s", words[:60], x, y, what[:60], time.perf_counter() - t0, p._fast)
    return x, y, what


async def _refine(p, img, origin, point, what: str, words: str) -> tuple[int, int] | None:
    """Crop 560x400 real pixels around the first guess and ask for the exact centre of `what` inside it."""
    ox, oy = origin
    W, H = 560, 400
    cx, cy = point[0] - ox, point[1] - oy
    left = max(0, min(img.width - W, cx - W // 2))
    top = max(0, min(img.height - H, cy - H // 2))
    crop = img.crop((left, top, left + W, top + H))
    buf = io.BytesIO()
    crop.convert("RGB").save(buf, "JPEG", quality=90)
    b64 = base64.b64encode(buf.getvalue()).decode()
    prompt = (f'Close-up ({crop.width}x{crop.height} px) of part of the screen. The user said "{words}" and the target is: {what}. '
              'Reply with JSON only, on one line: {"x": <int>, "y": <int>} at the centre of the clickable target in THIS '
              'image (for a video, its thumbnail or its title), on a 0-1000 grid where 0 is the left or top edge and 1000 '
              'is the right or bottom edge (never image pixels), or {"x": null} if it is not in this image.')
    try:
        resp = await _ask(p, prompt, b64, 600)
        raw = (resp.choices[0].message.content or "").strip()
        m = re.search(r"\{.*\}", raw, re.S)
        d = json.loads(m.group(0)) if m else {}
    except Exception as e:  # noqa: BLE001
        log.info("ACT refine failed: %s", e)
        return None
    spot = _pixels(d, crop.width, crop.height)
    if not spot:
        return None
    return ox + left + spot[0], oy + top + spot[1]
