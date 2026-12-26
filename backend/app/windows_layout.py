"""Open windows and arrange them in an exact grid on Windows: "open 4 browsers" -> four windows in quarters.

Plain code, no model and no mouse: the default browser is read from the registry, N new windows are started with
--new-window, the new top-level windows are found by process image, and each is placed with SetWindowPos on the
monitor's work area (so the taskbar stays visible). Windows 11's invisible resize border is compensated, so the
windows meet edge to edge."""
from __future__ import annotations

import ctypes
import math
import os
import re
import shutil
import subprocess
import time
from ctypes import wintypes

BROWSERS = {   # ProgId prefix in UrlAssociations -> exe name and usual install paths
    "ChromeHTML": ("chrome.exe", [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
                                  r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
                                  r"%LocalAppData%\Google\Chrome\Application\chrome.exe"]),
    "BraveHTML": ("brave.exe", [r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
                                r"%LocalAppData%\BraveSoftware\Brave-Browser\Application\brave.exe"]),
    "MSEdgeHTM": ("msedge.exe", [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
                                 r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"]),
    "FirefoxURL": ("firefox.exe", [r"%ProgramFiles%\Mozilla Firefox\firefox.exe"]),
}
NAMES = {"chrome": "ChromeHTML", "google chrome": "ChromeHTML", "brave": "BraveHTML", "edge": "MSEdgeHTM",
         "microsoft edge": "MSEdgeHTM", "firefox": "FirefoxURL"}


USER_DATA = {"chrome.exe": r"%LocalAppData%\Google\Chrome\User Data",
             "brave.exe": r"%LocalAppData%\BraveSoftware\Brave-Browser\User Data",
             "msedge.exe": r"%LocalAppData%\Microsoft\Edge\User Data"}


def last_profile(exe: str) -> str | None:
    """The Chromium profile the user last used (so new windows open signed in, and no 'Who's using?' picker)."""
    base = USER_DATA.get(exe.lower())
    if not base:
        return None
    try:
        import json
        state = json.load(open(os.path.join(os.path.expandvars(base), "Local State"), encoding="utf-8"))
        return state.get("profile", {}).get("last_used") or "Default"
    except Exception:
        return None


def available() -> bool:
    return os.name == "nt"


def _default_progid() -> str:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice") as k:
            return winreg.QueryValueEx(k, "ProgId")[0]
    except OSError:
        return "MSEdgeHTM"


def browser_exe(name: str = "") -> str | None:
    """Full path of the named browser, or of the default browser when name is empty."""
    progid = NAMES.get(name.strip().lower(), "") if name else _default_progid()
    for prefix, (exe, paths) in BROWSERS.items():
        if progid.startswith(prefix):
            for p in paths:
                full = os.path.expandvars(p)
                if os.path.isfile(full):
                    return full
            return shutil.which(exe)
    return None


# ---- Win32 ----
_user32 = ctypes.WinDLL("user32", use_last_error=True) if os.name == "nt" else None
_dwm = ctypes.WinDLL("dwmapi") if os.name == "nt" else None
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
SW_RESTORE, SWP_NOZORDER, SWP_SHOWWINDOW = 9, 0x0004, 0x0040
DWMWA_EXTENDED_FRAME_BOUNDS = 9


def _exe_of(hwnd) -> str:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = _kernel32.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        return os.path.basename(buf.value).lower()
    finally:
        _kernel32.CloseHandle(h)


FRAME_CLASS = "ApplicationFrameWindow"        # the shell window that hosts a Store app (Calculator, Settings, Photos)
CONTENT_CLASS = "Windows.UI.Core.CoreWindow"  # the app's own window inside that frame
NEVER_CLOSE = {"line", "the line", "program manager"}      # Line's own bar, and the desktop itself
WS_EX_TOOLWINDOW, WS_CAPTION, DWMWA_CLOAKED = 0x00000080, 0x00C00000, 14


def _class_of(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _title_of(hwnd) -> str:
    n = _user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _hosted(hwnd) -> str:
    """The exe of the Store app drawn inside a frame window: ApplicationFrameHost.exe owns the frame, but the app
    (calculatorapp.exe) owns what is inside it, so an untitled frame still belongs to a named app."""
    if _class_of(hwnd) != FRAME_CLASS:
        return ""
    exe = ""

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(child, _):
        nonlocal exe
        if not exe and _class_of(child) == CONTENT_CLASS:
            exe = _exe_of(child)
        return True
    _user32.EnumChildWindows(hwnd, cb, 0)
    return exe


def _app_key(name: str) -> str:
    """"CalculatorApp.exe", "calculator.exe" and "Calculator" all key to "calculator": one app said three ways."""
    s = re.sub(r"[^a-z0-9]", "", (name or "").lower().removesuffix(".exe"))
    return s[:-3] if len(s) > 4 and s.endswith("app") else s


def _title_says(title: str, name: str) -> bool:
    """The title ends with the app's name ("... - Notepad", "Calculator"), so a spoken name finds a window whose
    process is called something else."""
    return bool(name) and len(name) >= 3 and bool(
        re.search(rf"(?:^|[\s\-–—:|]+){re.escape(name.strip())}\s*$", (title or "").strip(), re.I))


def _is_app_window(hwnd, title: str) -> bool:
    """A window a person could mean when they name an app: not a tray icon, an overlay, a hidden helper or a
    window on another virtual desktop. Only asked about windows with no title, which is where Windows keeps the
    helpers it never means to be closed."""
    if (title or "").strip().lower() in NEVER_CLOSE or _user32.GetWindow(hwnd, 4):
        return False
    if (_user32.GetWindowLongW(hwnd, -20) & 0xFFFFFFFF) & WS_EX_TOOLWINDOW:
        return False
    cloaked = ctypes.c_int(0)
    if (_dwm.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0
            and cloaked.value):
        return False
    return bool((_user32.GetWindowLongW(hwnd, -16) & 0xFFFFFFFF) & WS_CAPTION) or _class_of(hwnd) == FRAME_CLASS


def windows_of(exe: str) -> list[int]:
    """Visible top-level windows of an app, in Z-order (front first). `exe` is a process image name ("chrome.exe")
    or the app's spoken name ("calculator").

    A Store app is not its own window: ApplicationFrameHost.exe draws the frame and CalculatorApp.exe owns what is
    inside it, so the frame is matched on the process hosted in it, and on the title it shows. A window with no
    title still counts when it is a real app window: the title-only enumeration answered "No open calculator
    windows to close" with the Calculator on screen (22 Dec), because no window of that app is called
    "calculator.exe" and an untitled one was invisible to it."""
    key = _app_key(exe)
    spoken = bool((exe or "").strip()) and not exe.strip().lower().endswith(".exe")
    name = (exe or "").strip().removesuffix(".exe") if spoken else ""
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not _user32.IsWindowVisible(hwnd):
            return True
        title = _title_of(hwnd)
        if not title and not _is_app_window(hwnd, title):
            return True                                            # untitled helper: never an app's window
        if title.strip().lower() in NEVER_CLOSE or _user32.GetWindow(hwnd, 4):    # GW_OWNER: popups, dialogs
            return True
        if (_app_key(_exe_of(hwnd)) == key or _app_key(_hosted(hwnd)) == key
                or _title_says(title, name)):
            found.append(hwnd)
        return True
    _user32.EnumWindows(cb, 0)
    return found


def app_windows(app: str) -> tuple[str, list[int]]:
    """The open windows of a spoken app name, front-most first, and the app's own name for saying so
    ("calc" -> "Calculator", which is what the Start menu and the window title call it)."""
    name = (app or "").strip()
    hs = windows_of(name)
    if not hs:                                     # "calc", "webcam", "alarm": the Start menu knows the real name
        try:
            from . import app_launch
            found = app_launch.find(name)
        except Exception:
            found = None
        if found and found["name"].strip().lower() != name.lower():
            more = windows_of(found["name"])
            if more:
                return found["name"], more
    return name, hs


WM_CLOSE = 0x0010


def close_window(hwnd: int) -> bool:
    """Ask one window to close the way its X button does (WM_CLOSE to the window itself, never a process kill)."""
    if not hwnd or not _user32.IsWindow(hwnd):
        return False
    _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    return True


def gone(hwnds, wait: float = 4.0) -> tuple[int, int]:
    """(closed, still open) once the windows are gone or `wait` s pass, whichever comes first."""
    left = {h for h in hwnds if h}
    end = time.monotonic() + wait
    while left and time.monotonic() < end:
        time.sleep(0.1)
        left = {h for h in left if _user32.IsWindow(h)}
    return len(hwnds) - len(left), len(left)


def exe_name(app: str) -> str:
    """'chrome', 'google chrome', 'edge', 'brave', 'firefox', or an exe name -> the process image name."""
    name = (app or "").strip().lower().replace(".exe", "")
    for prefix, (exe, _paths) in BROWSERS.items():
        if NAMES.get(name, "").startswith(prefix) or exe[:-4] == name:
            return exe
    return name + ".exe"


def close_windows(app: str = "", count: int = 0, wait: float = 4.0) -> dict:
    """Close whole windows like the X button: every window of `app` (default: the default browser), or the
    front-most `count` of them. Returns what really closed."""
    if app.strip():
        shown, hs = app_windows(app)               # a spoken name ("calculator") or an exe name ("chrome.exe")
        shown = shown.replace(".exe", "")
    else:
        exe = os.path.basename(browser_exe("") or "")
        if not exe:
            return {"status": "failed", "error": "I couldn't tell which browser is open on this PC."}
        shown, hs = exe.replace(".exe", ""), windows_of(exe)
    if count:
        hs = hs[:count]
    if not hs:
        return {"status": "failed", "error": f"No open {shown} windows to close."}
    for h in hs:
        close_window(h)
    closed, left = gone(hs, wait)
    return {"status": "closed" if not left else "partly", "app": shown, "closed": closed, "still_open": left}


def _work_area() -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)      # SPI_GETWORKAREA, primary monitor
    return r.left, r.top, r.right, r.bottom


def onto_main_screen(hwnd: int, margin: int = 24) -> bool:
    """Keep a small app window (Calculator) visible on the main screen, in its bottom-right corner, at its own size
    (18 Dec: Calculator reopened where it was last, on the external monitor, so the demo never showed it)."""
    if not _user32 or not hwnd:
        return False
    old = None
    try:
        old = _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    try:
        if _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, SW_RESTORE)
        left, top, right, bottom = _work_area()
        r = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        w, h = 280, 410                                   # hardcoded: half the old 560x820 (user, 18 Dec); Windows keeps it at Calculator's minimum if smaller
        _user32.SetWindowPos(hwnd, None, right - w - margin, bottom - h - margin, w, h, SWP_NOZORDER | SWP_SHOWWINDOW)
        time.sleep(0.15)
        _user32.GetWindowRect(hwnd, ctypes.byref(r))          # the app may refuse to be that small: use its real size
        aw, ah = r.right - r.left, r.bottom - r.top
        return bool(_user32.SetWindowPos(hwnd, None, right - aw - margin, max(top, bottom - ah - margin), aw, ah,
                                         SWP_NOZORDER | SWP_SHOWWINDOW))
    finally:
        if old:
            _user32.SetThreadDpiAwarenessContext(old)


def _border(hwnd) -> tuple[int, int, int, int]:
    """Invisible border widths (left, top, right, bottom) between GetWindowRect and what is drawn."""
    outer, inner = wintypes.RECT(), wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(outer))
    if _dwm.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(inner), ctypes.sizeof(inner)) != 0:
        return 0, 0, 0, 0
    return inner.left - outer.left, inner.top - outer.top, outer.right - inner.right, outer.bottom - inner.bottom


def grid(n: int) -> tuple[int, int]:
    """(columns, rows): 1 -> 1x1, 2 -> 2x1, 3-4 -> 2x2 (quarters: top left, top right, bottom left, bottom right), 5-6 -> 3x2."""
    if n <= 2:
        return max(n, 1), 1
    if n <= 4:
        return 2, 2
    cols = math.ceil(math.sqrt(n))
    return cols, math.ceil(n / cols)


def tile(hwnds: list[int]) -> list[dict]:
    """Place the windows in a grid filling the primary monitor's work area, left to right, top to bottom."""
    old = None
    try:
        old = _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))   # per-monitor v2: real pixels
    except Exception:
        pass
    try:
        left, top, right, bottom = _work_area()
        cols, rows = grid(len(hwnds))
        w, h = (right - left) // cols, (bottom - top) // rows
        placed = []
        for i, hwnd in enumerate(hwnds):
            c, r = i % cols, i // cols
            _user32.ShowWindow(hwnd, SW_RESTORE)
            x, y = left + c * w, top + r * h
            bl, bt, br, bb = _border(hwnd)
            _user32.SetWindowPos(hwnd, None, x - bl, y - bt, w + bl + br, h + bt + bb, SWP_NOZORDER | SWP_SHOWWINDOW)
            placed.append({"x": x, "y": y, "w": w, "h": h})
        return placed
    finally:
        if old:
            _user32.SetThreadDpiAwarenessContext(old)


LAST_TILED: list[int] = []                       # the windows of the last grid, left to right, top to bottom


def cell_window(index: int) -> int:
    """The window in grid cell `index` of the last grid, if it is still open."""
    if 0 <= index < len(LAST_TILED) and _user32.IsWindow(LAST_TILED[index]):
        return LAST_TILED[index]
    return 0


def navigate(hwnd: int, target: str) -> bool:
    """Show a site (or search for words) in an open browser window: focus it, Ctrl+L, type, Enter."""
    from . import win_input
    if not win_input.focus(hwnd):
        return False
    win_input.key("ctrl", "l")
    time.sleep(0.08)
    before = win_input.title(hwnd)
    win_input.type_text(target + "\n")
    # The keys are queued, not yet typed: hold this window in front until the browser has taken the address (its title
    # changes) so the next step cannot pull focus away mid-address (18 Dec: a click on YouTube cut the Maps route off
    # after "https://www." and Brave autocompleted it to a YouTube link).
    time.sleep(0.25 + 0.006 * len(target))
    end = time.monotonic() + 2.5
    while time.monotonic() < end and win_input.title(hwnd) == before:
        time.sleep(0.05)
    return True


def open_tiled(count: int, urls: list[str] | None = None, browser: str = "", timeout: float = 12.0, reuse: bool = True) -> dict:
    """Open `count` new browser windows (each with a URL if given) and tile them. Returns what happened."""
    count = max(1, min(int(count), 9))
    exe_path = browser_exe(browser)
    if not exe_path:
        return {"status": "failed", "error": f"Couldn't find {'the ' + browser if browser else 'the default browser'} on this PC."}
    exe = os.path.basename(exe_path).lower()
    before = set(windows_of(exe))
    urls = list(urls or [])[:count]              # by position (left to right, top to bottom); "" = a new tab
    profile = last_profile(exe)
    t0 = time.monotonic()
    order: list[int] = []                        # windows in the order they appeared
    reused: dict[int, int] = {}
    for i, u in enumerate(urls):
        h = existing_window(u, exclude=tuple(reused.values())) if u and reuse else 0
        if h:
            reused[i] = h
    for i in range(count):
        if i in reused:
            order.append(reused[i])
            continue
        args = [exe_path, "--new-window"] + ([f"--profile-directory={profile}"] if profile else []) \
            + ([urls[i]] if i < len(urls) and urls[i] else [])        # no URL: the browser's new-tab page
        subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        wait_until = time.monotonic() + (6.0 if i == 0 else 3.0)
        while time.monotonic() < wait_until:     # one window at a time, so window i is the i-th grid cell
            new = [h for h in windows_of(exe) if h not in before and h not in order]
            if new:
                order += new[:1]
                if i == 0 and not before:
                    time.sleep(2.0)              # the browser was not running: let it finish starting, or the next
                                                 # "new window" lands as a tab in this one (18 Dec)
                break
            time.sleep(0.05)
    deadline = time.monotonic() + timeout
    while len(order) < count and time.monotonic() < deadline:
        time.sleep(0.1)
        order += [h for h in windows_of(exe) if h not in before and h not in order]
    if not order:
        return {"status": "failed", "error": "The browser started but no new window appeared in time."}
    order = order[:count]
    LAST_TILED[:] = order
    tile(order)
    time.sleep(0.5)                              # Chromium resizes itself once just after opening: place again after that
    tile(order)
    return {"status": "arranged", "browser": exe.replace(".exe", ""), "windows": len(order), "requested": count,
            "layout": "{} x {}".format(*grid(len(order))), "seconds": round(time.monotonic() - t0, 1)}


def tile_existing(app: str = "", count: int = 0) -> dict:
    """Tile the open windows of an app (default: the default browser), front-most first."""
    exe_path = browser_exe(app) if (not app or app.lower() in NAMES) else None
    exe = os.path.basename(exe_path).lower() if exe_path else (app.lower() if app.lower().endswith(".exe") else app.lower() + ".exe")
    hs = windows_of(exe)
    if count:
        hs = hs[:count]
    if not hs:
        return {"status": "failed", "error": f"No open {exe.replace('.exe', '')} windows to arrange."}
    tile(hs[:9])
    return {"status": "arranged", "app": exe.replace(".exe", ""), "windows": min(len(hs), 9), "layout": "{} x {}".format(*grid(min(len(hs), 9)))}



# ---- find and move any open window by (part of) its title: "move YouTube to the top right" -------------------------
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
TITLE_HINT = {"premiere": "premiere", "premiere pro": "premiere", "vs code": "visual studio code", "code": "visual studio code",
              "browser": " - ", "explorer": "file explorer", "files": "file explorer", "maps": "maps", "google maps": "maps"}


def visible_windows() -> list[tuple[int, str]]:
    """[(hwnd, title)] of the visible top-level windows, front-most first."""
    out: list[tuple[int, str]] = []

    def cb(hwnd, _):
        if _user32.IsWindowVisible(hwnd) and not _user32.IsIconic(hwnd):
            n = _user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                _user32.GetWindowTextW(hwnd, buf, n + 1)
                out.append((hwnd, buf.value))
        return True
    _user32.EnumWindows(_ENUM(cb), 0)
    return out


def find_by_title(name: str, timeout: float = 0.0, exclude: tuple = ()) -> int:
    """The front-most visible window whose title contains `name` (case-insensitive); waits up to `timeout` s for it to appear."""
    key = TITLE_HINT.get(name.strip().lower(), name.strip().lower())
    end = time.monotonic() + timeout
    while True:
        for hwnd, title in visible_windows():
            if hwnd not in exclude and key in title.lower() and title.strip().lower() not in ("line", "the line", "program manager"):
                return hwnd
        if time.monotonic() >= end:
            return 0
        time.sleep(0.1)


REGIONS = {"top left": (0, 0, 2, 2), "top right": (1, 0, 2, 2), "bottom left": (0, 1, 2, 2), "bottom right": (1, 1, 2, 2),
           "left": (0, 0, 2, 1), "right": (1, 0, 2, 1), "top": (0, 0, 1, 2), "bottom": (0, 1, 1, 2), "full": (0, 0, 1, 1)}


def region_of(text: str) -> str:
    """'the right top corner' -> 'top right'; 'left side' -> 'left'; '' when no place is named."""
    import re
    t = text.lower()
    m = re.search(r"\b(top|upper|bottom|lower)[\s-]+(left|right)\b|\b(left|right)[\s-]+(top|upper|bottom|lower)\b", t)
    if m:
        v = next(x for x in (m.group(1), m.group(4)) if x)
        h = next(x for x in (m.group(2), m.group(3)) if x)
        return f"{'top' if v in ('top', 'upper') else 'bottom'} {h}"
    if re.search(r"\b(?:full ?screen|maximi[sz]e|whole screen|entire screen|full)\b", t):
        return "full"
    for word, region in (("left", "left"), ("right", "right"), ("top", "top"), ("upper", "top"), ("bottom", "bottom"), ("lower", "bottom")):
        if re.search(rf"\b{word}\b", t):
            return region
    return ""


def place(hwnd: int, region: str) -> bool:
    if region not in REGIONS or not hwnd or not _user32.IsWindow(hwnd):
        return False
    c, r, cols, rows = REGIONS[region]
    old = None
    try:
        old = _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    try:
        left, top, right, bottom = _work_area()
        w, h = (right - left) // cols, (bottom - top) // rows
        _user32.ShowWindow(hwnd, SW_RESTORE)
        x, y = left + c * w, top + r * h
        bl, bt, br, bb = _border(hwnd)
        _user32.SetWindowPos(hwnd, None, x - bl, y - bt, w + bl + br, h + bt + bb, SWP_NOZORDER | SWP_SHOWWINDOW)
        return True
    finally:
        if old:
            _user32.SetThreadDpiAwarenessContext(old)



def _region_at(cx: int, cy: int) -> str:
    left, top, right, bottom = _work_area()
    return f"{'top' if cy < (top + bottom) // 2 else 'bottom'} {'left' if cx < (left + right) // 2 else 'right'}"


def _centre(hwnd: int) -> tuple[int, int]:
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left + r.right) // 2, (r.top + r.bottom) // 2


def move_to(hwnd: int, region: str) -> bool:
    """Place a window; if one of the arranged windows already sits in that quarter, it takes this window's old quarter."""
    if region in ("top left", "top right", "bottom left", "bottom right"):
        old = _region_at(*_centre(hwnd))
        for other in list(LAST_TILED):
            if other != hwnd and _user32.IsWindow(other) and _region_at(*_centre(other)) == region and old != region:
                place(other, old)
    return place(hwnd, region)


# ---- reuse: a site that is already open is brought to the front, never opened a second time ----
_BROWSER_TITLES = (" - brave", " - google chrome", " - microsoft edge", " - mozilla firefox", " - opera", " - vivaldi", " - arc")
_SITE_NAME = {"youtube.com": "youtube", "youtu.be": "youtube", "github.com": "github", "maps.google.com": "google maps",
              "mail.google.com": "gmail", "web.whatsapp.com": "whatsapp", "chatgpt.com": "chatgpt", "x.com": " / x",
              "linkedin.com": "linkedin", "instagram.com": "instagram", "amazon.in": "amazon", "flipkart.com": "flipkart",
              "open.spotify.com": "spotify", "calendar.google.com": "google calendar"}


def _title_hints(url: str) -> list[str]:
    """Words the browser tab title will contain for this URL, e.g. ['fireship', 'youtube']."""
    from urllib.parse import parse_qs, unquote_plus, urlsplit
    u = urlsplit(url if "://" in url else "https://" + url)
    host = (u.hostname or "").removeprefix("www.")
    path = u.path or "/"
    q = parse_qs(u.query)
    query = (q.get("search_query") or q.get("q") or q.get("k") or [""])[0]
    if host == "google.com" and path.startswith("/maps"):
        host = "maps.google.com"
        parts = [unquote_plus(p) for p in path.split("/")[2:] if p]
        if parts and parts[0] == "dir" and len(parts) >= 3:
            query = parts[1]                                  # "Bangalore to Faridkot - Google Maps"
        elif parts and parts[0] == "search" and len(parts) >= 2:
            query = parts[1]
    if host == "google.com" and path.startswith("/search"):
        name = "google search"
    else:
        name = _SITE_NAME.get(host, host.split(".")[0] if host else "")
    if host == "github.com" and path.strip("/") and not query:
        return [path.strip("/").lower(), "github"]            # "GitHub - PHANTOMTONYT/line: ..."
    if host == "open.spotify.com" and "/search/" in path:
        query = unquote_plus(path.split("/search/", 1)[1])
    return [h for h in (query.strip().lower(), name) if h]


def existing_window(url: str, exclude: tuple = ()) -> int:
    """A browser window already showing this page (or this search), else 0."""
    hints = _title_hints(url)
    if not hints:
        return 0
    for hwnd, title in visible_windows():
        t = title.lower()
        if hwnd in exclude or not t.endswith(_BROWSER_TITLES) and " - brave" not in t:
            continue
        if all(h in t for h in hints):
            return hwnd
    return 0


def bring_front(hwnd: int) -> None:
    if not _user32 or not hwnd:
        return
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, 9)                               # SW_RESTORE
    _user32.SetForegroundWindow(hwnd)
