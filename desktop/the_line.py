"""Line bar: Line as a thin floating bar in the top-right corner of the screen, over every app and the desktop.
It stays on top while you work, and keeps running in the background when you hide it from the app.

Drag it to move, use the keyboard button to type, or press Ctrl+Space to mute and unmute.
Uses Windows' built-in Edge WebView2 (via pywebview) —
no Electron.

Run:  desktop/.venv/Scripts/python desktop/the_line.py      (backend must be running on :8080)
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import json
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from urllib.parse import urlsplit

import webview

PORT = int(os.getenv("PORT", "8080"))
BACKEND = os.getenv("LINE_URL", f"http://127.0.0.1:{PORT}").rstrip("/")
TOKEN = os.getenv("APP_TOKEN", "")
HEADERS = {"X-Equal-Token": TOKEN} if TOKEN else {}
W, PILL_H = 440, 46
H_COLLAPSED, H_MAX = PILL_H, 470
RADIUS = 12                      # corner radius in CSS px; overlay.html uses the same value
RIGHT_GAP, TOP_GAP = 16, 12      # the bar opens in the top-right corner, clear of the screen edge
QUIT_WAIT = 12.0                 # how long the server's port may take to close before the stop is forced
TIDY_WAIT = 8.0                  # and then how long its own shutdown may take to finish before what is left is forced


def _shape(win: "webview.Window", sections: list[tuple[int, int]]) -> None:
    """Clip the window to the pill (and the drop-down panel) so nothing but the bar shows on screen."""
    try:
        import ctypes
        from ctypes import wintypes
        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        hwnd = int(win.native.Handle.ToInt64()) if hasattr(win.native, "Handle") else user32.FindWindowW(None, "Line")
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        s = (rect.right - rect.left) / W            # DPI scale (physical px per CSS px)
        w = rect.right - rect.left
        R = int(2 * RADIUS * s)                                            # same corner radius as the page's CSS
        pill = gdi32.CreateRoundRectRgn(0, 0, w + 1, int(PILL_H * s) + 1, R, R)
        for top, bottom in sections:
            panel = gdi32.CreateRoundRectRgn(0, int(top * s), w + 1, int(bottom * s) + 1, R, R)
            gdi32.CombineRgn(pill, pill, panel, 2)  # RGN_OR
            gdi32.DeleteObject(panel)
        if not user32.SetWindowRgn(hwnd, pill, True):
            gdi32.DeleteObject(pill)
    except Exception as e:
        print("shape:", e)


DESKTOP_DIR = pathlib.Path(__file__).resolve().parent


def _line_procs():
    """The rules for "which process is Line's" live once, beside the backend (`backend/app/line_procs.py`), and the bar
    loads that one file: it is standard library only, so this venv can run it on its own."""
    path = DESKTOP_DIR.parent / "backend" / "app" / "line_procs.py"
    spec = importlib.util.spec_from_file_location("line_procs", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["line_procs"] = module          # dataclasses reads its module back from sys.modules
    spec.loader.exec_module(module)
    return module


def _keep_on_top(win: "webview.Window") -> None:
    """Re-assert always-on-top. Windows can drop it after a hide/show or when other apps raise themselves, which left
    the bar under the user's windows; this runs every second and costs nothing when the flag is still set."""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        try:
            hwnd = int(win.native.Handle.ToInt64())
        except Exception:                                   # not on the UI thread, or another GUI backend
            hwnd = user32.FindWindowW(None, "Line")
        if hwnd and user32.IsWindowVisible(hwnd) and not (user32.GetWindowLongW(hwnd, -20) & 0x8):     # WS_EX_TOPMOST
            user32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)    # HWND_TOPMOST, NOSIZE|NOMOVE|NOACTIVATE
    except Exception:
        pass


# Line has two looks, the user's choice (You > Line on desktop, or PUT /api/v1/line {"style": ...}):
#   "bar"   the notification bar in the top-right corner (the default);
#   "round" a small circle in that corner, above every window; click it and it opens into the bar, close the bar and it
#           goes back to the circle. Drag the circle to move it. Both live in this one app.


class LineApi:
    def __init__(self) -> None:
        self.win: webview.Window | None = None
        self.screen_w = 1920
        self.screen_h = 1080
        self.sections: list[tuple[int, int]] = []
        self.visible = True
        self.orb = None                       # the round look: a native glowing circle (orb.py)
        self.style = "bar"
        self.head_shown = False
        self.quitting = False

    def move_by(self, dx: float, dy: float = 0) -> None:
        """Free drag anywhere on screen, kept fully visible."""
        w = self.win
        if not w:
            return
        height = self.sections[-1][1] if self.sections else H_COLLAPSED
        x = max(0, min(int(w.x + dx), self.screen_w - W))
        y = max(0, min(int(w.y + dy), self.screen_h - height))
        w.move(x, y)

    def resize_sections(self, sections: list[list[int]]) -> None:
        measured = [(top, bottom) for top, bottom in sections if PILL_H <= top < bottom <= H_MAX]
        if not self.win or measured == self.sections:
            return
        self.sections = measured
        height = measured[-1][1] if measured else H_COLLAPSED
        if self.win.y + height > self.screen_h:
            self.win.move(self.win.x, max(0, self.screen_h - height))
        self.win.resize(W, height)
        _shape(self.win, measured)

    def open_link(self, url: str) -> bool:
        link = urlsplit(url)
        if link.scheme not in {"http", "https"} or not link.hostname or link.username or link.password:
            return False
        return webbrowser.open(url, new=2)

    def _apply_head(self) -> None:
        """The circle shows only in the round look, and only while the bar is closed."""
        want = self.style == "round" and not self.visible
        if not self.orb or want == self.head_shown:
            return
        self.orb.show(want)
        self.head_shown = want

    def set_style(self, style: str) -> None:
        if style == self.style:
            return
        self.style = style
        if style == "round" and self.visible:          # switching to the circle: fold the bar into it
            self.head_click(show=False)
        self._apply_head()

    def head_click(self, show: bool = True) -> None:
        """Open the bar from the circle (or fold it back), and tell Line so every surface agrees."""
        self._sync_visibility(show)
        try:
            req = urllib.request.Request(f"{BACKEND}/api/v1/line", data=json.dumps({"visible": show}).encode(), method="PUT",
                                         headers={"content-type": "application/json", **HEADERS})
            urllib.request.urlopen(req, timeout=3).read()
        except OSError:
            pass

    # ---- quitting for real: the bar's menu, and a spoken "close yourself" (Line asks for it on the heartbeat) ----
    def quit_line(self) -> bool:
        """Stop Line completely: this bar, the server, the PC-control helper and the voice agent.

        Called by the bar's right-click menu and by a spoken "close yourself" / "quit" / "shut down". It returns at
        once (the page needs an answer) and the stop runs on its own thread, because the last thing it does is end
        this process."""
        if self.quitting:
            return True
        self.quitting = True
        threading.Thread(target=self._quit, name="line-quit", daemon=False).start()
        return True

    def show_menu(self) -> None:
        """The circle's right-click: open the bar and drop its menu (Hide, Quit Line)."""
        self.head_click(True)
        try:
            if self.win:
                self.win.run_js("void window.showLineMenu?.()")
        except Exception as e:
            print("menu:", e)

    def _quit(self) -> None:
        started = time.monotonic()
        self._note("quit asked")
        procs, mine = None, []
        try:
            procs = _line_procs()
            mine = [p.pid for p in procs.line_processes() if p.role.startswith("the server")]
        except Exception as e:                       # the server's copy is unreadable: still leave nothing running
            self._note(f"line_procs unreadable: {e}")
        tidy = False
        try:                                          # 1. ask the server to stop; it closes voice, agents and MCP itself
            request = urllib.request.Request(f"{BACKEND}/api/v1/line/quit?by=bar", data=b"", method="POST", headers=HEADERS)
            urllib.request.urlopen(request, timeout=5).read()
            tidy = self._wait_port_free(QUIT_WAIT)     # it stops listening first...
            if tidy and procs is not None:
                tidy = self._wait_exit(procs, mine, TIDY_WAIT)    # ...then closes voice and the agents, then goes
        except OSError as e:
            self._note(f"the server did not answer the quit ({e}); stopping what is left")
        if procs is not None:                         # 2. force only what the tidy way out left behind
            try:
                report = procs.stop_line(skip={os.getpid()}, grace=1.5 if tidy else 0.5)
                stopped = ", ".join(f"{p['pid']} {p['role']}" for p in report["stopped"]) or "nothing else"
                self._note(f"server stopped tidily: {tidy}; asked to close: {stopped}; "
                           f"forced: {[f['pid'] for f in report['forced']]}; left: {report['left']}")
            except Exception as e:
                self._note(f"stopping the rest failed: {e}")
        self._note(f"quit took {time.monotonic() - started:.1f}s")
        try:                                          # 3. and the bar itself, last: it is what just did all of that
            if self.win:
                self.win.destroy()
        except Exception as e:
            self._note(f"window: {e}")
        sys.stdout.flush()
        os._exit(0)

    def _wait_exit(self, procs, pids: list[int], seconds: float) -> bool:
        """Give the server the rest of its tidy shutdown before anything is forced."""
        end = time.monotonic() + seconds
        left = [pid for pid in pids if pid != os.getpid()]
        while left and time.monotonic() < end:
            left = [pid for pid in left if procs.alive(pid)]
            time.sleep(0.1)
        return not left

    def _wait_port_free(self, seconds: float) -> bool:
        """uvicorn stops listening before it closes voice and the agents: wait for the port, then a moment more."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.5)
                if probe.connect_ex(("127.0.0.1", PORT)) != 0:
                    time.sleep(0.6)
                    return True
            time.sleep(0.2)
        return False

    def _note(self, what: str) -> None:
        """A .pyw has no console, and a quit that goes wrong must not vanish: one line per step in backend/data/quit.log."""
        try:
            logs = DESKTOP_DIR.parent / "backend" / "data"
            logs.mkdir(parents=True, exist_ok=True)
            with open(logs / "quit.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {what}\n")
        except OSError:
            pass

    def _sync_visibility(self, visible: bool) -> None:
        if not self.win or self.visible == visible:
            return
        if visible:
            self.win.show()
            _shape(self.win, self.sections)
            self.win.run_js("void window.resumeLine?.()")
        else:
            try:
                self.win.run_js("void window.pauseLine?.()")
            finally:
                self.win.hide()
        self.visible = visible
        self._apply_head()


def _follow_visibility(api: LineApi) -> None:
    while True:
        try:
            request = urllib.request.Request(f"{BACKEND}/api/v1/line/heartbeat", method="POST", headers=HEADERS)
            with urllib.request.urlopen(request, timeout=3) as response:
                body = json.load(response)
            visible = body["visible"]
            for command in body.get("commands") or []:          # the server asks this PC to do something
                if command.get("cmd") == "open_url":
                    api.open_link(str(command.get("url") or ""))
                elif command.get("cmd") == "quit":               # a spoken "close yourself": the same stop as the menu
                    api.quit_line()
            api._sync_visibility(visible)
            api.set_style(body.get("style") or "bar")
            if api.orb and api.head_shown:            # brighter, faster glow while agents work
                with urllib.request.urlopen(urllib.request.Request(f"{BACKEND}/api/v1/agents/load", headers=HEADERS), timeout=3) as r:
                    api.orb.set_working(json.load(r).get("active", 0) > 0)
        except (OSError, ValueError, KeyError):
            pass
        if api.win and api.visible:
            _keep_on_top(api.win)
        time.sleep(1)


def _presence() -> None:
    """Tell Line the laptop is online (queued tasks for it get offered the moment this starts)."""
    import platform
    body = json.dumps({"device": "desktop", "name": platform.node() or "Laptop"}).encode()
    while True:
        try:
            req = urllib.request.Request(f"{BACKEND}/api/v1/devices/hello", data=body, method="POST",
                                         headers={"content-type": "application/json", **HEADERS})
            urllib.request.urlopen(req, timeout=5).read()
        except Exception:
            pass
        time.sleep(20)


def _hotkey(api: LineApi) -> None:
    try:
        import keyboard
        def toggle() -> None:
            if api.win and api.visible:
                api.win.run_js("void window.toggleCall?.(true)")
        keyboard.add_hotkey("ctrl+space", toggle)
    except Exception as e:  # global hotkeys may need extra rights on some systems; the mic button still works
        print("Ctrl+Space unavailable:", e)


def _single_instance() -> bool:
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel.CreateMutexW(None, False, "Local\\LineTheLine")
    return bool(handle) and ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def _allow_mic_for_line() -> None:
    """Answer WebView2's microphone question for Line's own page.

    pywebview never answers WebView2's PermissionRequested event, and it runs in private mode, so an earlier
    "Allow" is not remembered. WebView2 then shows its permission prompt inside the small shaped bar, where it is
    clipped out of sight, and getUserMedia waits forever: the mic button turns on but nothing is heard
    (seen 15-18 Dec 2026). Only the backend's own origin is allowed, and only the microphone."""
    try:
        from webview.platforms import edgechromium as ec
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionKind, CoreWebView2PermissionState
    except Exception as exc:                      # another GUI backend: nothing to do
        print("mic permission hook unavailable:", exc)
        return
    own = urlsplit(BACKEND)
    original = ec.EdgeChrome.on_webview_ready

    def ready(self, sender, args):
        original(self, sender, args)
        if not args.IsSuccess:
            return

        def on_permission(_sender, e):
            u = urlsplit(str(e.Uri))
            if e.PermissionKind == CoreWebView2PermissionKind.Microphone and (u.scheme, u.netloc) == (own.scheme, own.netloc):
                e.State = CoreWebView2PermissionState.Allow
        sender.CoreWebView2.PermissionRequested += on_permission

    ec.EdgeChrome.on_webview_ready = ready


def main() -> None:
    if not _single_instance():
        return
    api = LineApi()
    try:
        api.screen_w, api.screen_h = webview.screens[0].width, webview.screens[0].height
    except Exception:
        pass
    url = f"{BACKEND}/overlay?v={int(time.time())}" + (f"&token={TOKEN}" if TOKEN else "")      # fresh each start: no stale bar
    win = webview.create_window("Line", url, width=W, height=H_COLLAPSED,
                                x=max(0, api.screen_w - W - RIGHT_GAP), y=TOP_GAP, frameless=True,   # top-right corner
                                on_top=True, transparent=False, background_color="#FFFFFF",   # shape = SetWindowRgn, never a black backdrop
                                easy_drag=False, resizable=False, shadow=False, focus=True, min_size=(W, H_COLLAPSED))
    api.win = win
    win.expose(api.move_by, api.resize_sections, api.open_link, api.quit_line)
    win.events.shown += lambda: _shape(win, api.sections)
    try:
        from orb import Orb
        api.orb = Orb(lambda: api.head_click(True), diameter=58, on_right_click=api.show_menu)
    except Exception as exc:                      # Pillow missing etc.: the bar still works, the round look falls back to it
        print("round look unavailable:", exc)

    def started() -> None:
        _shape(win, api.sections)
        threading.Thread(target=_hotkey, args=(api,), daemon=True).start()
        threading.Thread(target=_presence, daemon=True).start()
        threading.Thread(target=_follow_visibility, args=(api,), daemon=True).start()

    _allow_mic_for_line()
    webview.start(started, gui="edgechromium")


if __name__ == "__main__":
    main()
