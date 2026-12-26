"""Record the screen with Windows' own recorder: the Win+Alt+R capture chord (Xbox Game Bar writes the clip).

"Record the screen" had no action behind it. Once Line was allowed to act on the PC it still could not record
anything: the model chose `open_app("Xbox Game Bar")`, which is a launcher for the Game Bar overlay and not a
recorder at all, and the Start menu does not resolve that name either, so the turn answered "I couldn't find an
app called Xbox Game Bar". Windows can record without any app being launched: Win+Alt+R is handled by Game Bar
itself, and the clip appears in Videos\\Captures the moment the recording starts.

The keypress is never the proof. What proves it is the file: Windows creates the .mp4 as soon as it starts
recording, holds it open for writing while it runs (an append from here is refused), and releases it when the
recording is stopped. `recording()` reads that, so Line can say where the clip is going instead of assuming.
"""
from __future__ import annotations

import ctypes
import glob
import os
import sys
import time

CHORD = (0x5B, 0x12, 0x52)               # LWIN, ALT, R
WRITING_WINDOW = 15.0                    # a recording writes to its file at least this often
CAPTURES = "Captures"
_REGISTRY = ((r"Software\Microsoft\Windows\CurrentVersion\GameDVR", "AppCaptureEnabled"),
             (r"System\GameConfigStore", "GameDVR_Enabled"))


def available() -> bool:
    return sys.platform == "win32"


def folder() -> str:
    """Where Windows saves the clips: the Videos known folder + Captures (as Game Bar names it)."""
    base = ""
    if available():
        try:
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0E, None, 0, buf) == 0:   # CSIDL_MYVIDEO
                base = buf.value
        except Exception:
            base = ""
    return os.path.join(base or os.path.join(os.path.expanduser("~"), "Videos"), CAPTURES)


def _latest() -> str:
    """The most recently written .mp4 in the capture folder, or ''."""
    try:
        files = glob.glob(os.path.join(folder(), "*.mp4"))
    except OSError:
        return ""
    return max(files, key=os.path.getmtime, default="")


def _writing(path: str) -> bool:
    """True while another process holds the file open for writing (Windows refuses an append to it)."""
    try:
        with open(path, "ab"):
            return False
    except OSError:
        return True


def chord() -> bool:
    """Press Win+Alt+R: the system's own record / stop-recording key."""
    if not available():
        return False
    from .win_input import KEYEVENTF_KEYUP, _send
    ext = 0x1                                              # the R key reports the extended flag
    win, alt, r = CHORD
    _send([(win, 0, 0), (alt, 0, 0), (r, 0, ext), (r, 0, ext | KEYEVENTF_KEYUP),
           (alt, 0, KEYEVENTF_KEYUP), (win, 0, KEYEVENTF_KEYUP)])
    return True


def recording() -> dict | None:
    """The recording running right now: its file, its size and how long it has been going; None if none is.
    Works however the recording was started, since it reads the clip instead of remembering a keypress."""
    path = _latest()
    if not path or time.time() - os.path.getmtime(path) > WRITING_WINDOW or not _writing(path):
        return None
    try:
        started = os.path.getctime(path)
        return {"file": path, "size": os.path.getsize(path), "seconds": max(0, int(time.time() - started))}
    except OSError:
        return None


def _capture_enabled() -> bool | None:
    """Whether Windows' capture is switched on; None when the setting cannot be read."""
    try:
        import winreg
    except ImportError:
        return None
    value = None
    for key, name in _REGISTRY:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                value = winreg.QueryValueEx(k, name)[0]
        except OSError:
            continue
        if not value:
            return False
    return True if value is not None else None


def _enable_capture() -> bool:
    """Switch Windows' capture back on (the two toggles Game Bar reads), for a PC where it was turned off."""
    try:
        import winreg
    except ImportError:
        return False
    done = False
    for key, name in _REGISTRY:
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
                winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, 1)
            done = True
        except OSError:
            continue
    return done


def _wait_for_new(before: set[str], wait: float) -> str:
    """The clip Windows starts writing when the recording begins, once it appears (or '' after `wait` s)."""
    end = time.monotonic() + wait
    while time.monotonic() < end:
        path = _latest()
        if path and path not in before:
            try:
                if os.path.getsize(path) or _writing(path):
                    return path
            except OSError:
                pass
        time.sleep(0.2)
    return ""


def start(wait: float = 10.0) -> dict:
    """Start a screen recording and say what Windows really did."""
    if not available():
        return {"status": "failed", "error": "Screen recording only works on the PC."}
    running = recording()
    if running:
        return {"status": "recording", "already": True, "file": running["file"],
                "seconds": running["seconds"], "where": os.path.dirname(running["file"])}
    where = folder()
    try:
        os.makedirs(where, exist_ok=True)
        before = set(glob.glob(os.path.join(where, "*.mp4")))
    except OSError as exc:
        return {"status": "failed", "error": f"I couldn't reach the videos folder ({exc.strerror or exc})."}
    switched_on = False
    if _capture_enabled() is False and _enable_capture():
        switched_on = True
        time.sleep(0.5)                                    # Game Bar reads its toggle when it starts
    chord()
    path = _wait_for_new(before, wait)
    if not path and not switched_on and _capture_enabled() is False and _enable_capture():
        switched_on = True
        chord()
        path = _wait_for_new(before, wait)
    if not path:
        return {"status": "failed", "where": where,
                "error": "Windows' recorder didn't start: no clip appeared in your capture folder."}
    return {"status": "recording", "file": path, "where": where, "switched_on": switched_on,
            "seconds": 0, "size": os.path.getsize(path) if os.path.exists(path) else 0}


def stop(wait: float = 15.0) -> dict:
    """Stop the recording that is running and confirm Windows finished the file."""
    if not available():
        return {"status": "failed", "error": "Screen recording only works on the PC."}
    running = recording()
    if not running:
        return {"status": "idle", "error": "Nothing is recording."}
    path = running["file"]
    chord()
    end = time.monotonic() + wait
    size, stable = -1, 0
    while time.monotonic() < end:
        time.sleep(0.25)
        try:
            size = os.path.getsize(path)
        except OSError:
            return {"status": "failed", "error": "The clip disappeared while I was stopping it."}
        if _writing(path):
            stable = 0
            continue
        if size == stable:
            break
        stable = size
    saved = not _writing(path)
    return {"status": "saved" if saved else "failed", "file": path, "size": size,
            "seconds": running["seconds"], "where": os.path.dirname(path),
            "error": "" if saved else "Windows is still writing the clip, so it is not finished yet."}
