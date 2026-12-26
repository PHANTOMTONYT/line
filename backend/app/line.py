"""Visibility and launch state for the local Windows floating bar."""

import logging
import os
import subprocess
import threading
import time

from . import db
from .config import REPO_DIR

log = logging.getLogger("line.line")
DESKTOP = REPO_DIR / "desktop"
SCRIPT = DESKTOP / "the_line.py"
PYTHON = DESKTOP / ".venv" / "Scripts" / "python.exe"
_last_seen = None
_launch = None


def available() -> bool:
    return os.name == "nt" and SCRIPT.is_file() and PYTHON.is_file()


def visible() -> bool:
    setting = db.get("app_settings", "key", "line_visible")
    return setting is None or setting["value"] == "1"


def style() -> str:
    """How Line shows on the desktop, the user's choice: "bar" (the notification bar) or "round" (a floating circle
    that opens the bar when clicked)."""
    setting = db.get("app_settings", "key", "line_style")
    return setting["value"] if setting and setting["value"] in ("bar", "round") else "bar"


def set_style(value: str) -> str:
    value = value if value in ("bar", "round") else "bar"
    db.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", ["line_style", value])
    return value


def heartbeat() -> bool:
    global _last_seen
    _last_seen = time.monotonic()
    return visible()


def running() -> bool:
    return ((_last_seen is not None and time.monotonic() - _last_seen <= 5)
            or (_launch is not None and _launch.poll() is None))


_commands: list[dict] = []


def relay_ready() -> bool:
    """True on a server with no Windows desktop of its own (the cloud) while Line bar is connected: PC actions are then sent to the bar."""
    return not available() and running()


def open_url(url: str) -> bool:
    """Open a link on the user's PC. On this PC's own backend that is the local browser; on a hosted server the link goes to
    Line bar, which picks it up on its next heartbeat (within a second) and opens it on the PC."""
    import sys
    if sys.platform == "win32":                   # already open on this PC: bring that window up instead of opening it again
        try:
            from . import windows_layout
            h = windows_layout.existing_window(url)
            if h:
                windows_layout.bring_front(h)
                return True
        except Exception:
            pass
    if relay_ready():
        _commands.append({"cmd": "open_url", "url": url})
        del _commands[:-20]                       # never let a disconnected bar build up a pile of old links
        return True
    import webbrowser
    return webbrowser.open(url)


QUIT_GRACE = 2.5          # the sentence that says Line is closing has to be heard before the bar goes and plays nothing
QUIT_FALLBACK = 12.0      # no bar picked the quit up: this copy stops itself, from the server down
SERVER_FORCE = 6.0        # a server asked to stop gets this long to finish tidily, then what is left is stopped by pid
SERVER_FORCE_BAR = 20.0   # the same, when the bar is running the stop: it is expected to end this process first
_quit: dict = {"said": "", "ready": 0.0, "taken": False}
_server = None


def take_commands() -> list[dict]:
    out = list(_commands)
    _commands.clear()
    if _quit["said"] and not _quit["taken"] and time.monotonic() >= _quit["ready"]:
        _quit["taken"] = True                     # the bar has it; it runs the same stop the menu runs
        out.append({"cmd": "quit", "said": _quit["said"]})
    return out


def _under_tests() -> bool:
    import sys
    return "pytest" in sys.modules or bool(os.getenv("PYTEST_CURRENT_TEST"))


def attach_server(server) -> None:
    """The running uvicorn server, so quitting can stop it the tidy way: finish, then close voice and agents."""
    global _server
    _server = server


def request_quit(said: str = "Closing Line.") -> str:
    """Quit Line for real: the bar stops everything Line started (this server included), and this copy of the server
    stops itself if no bar is there to do it. Returns the one short line to say before going."""
    if not _quit["said"]:
        _quit.update(said=said, ready=time.monotonic() + QUIT_GRACE, taken=False)
        log.info("QUIT asked (%s)", said)
        if not _under_tests():
            threading.Thread(target=_quit_watchdog, daemon=True, name="line-quit").start()
    return _quit["said"]


def quit_requested() -> bool:
    return bool(_quit["said"])


def stop_serving(delay: float = 0.4, force_after: float | None = SERVER_FORCE) -> None:
    """Ask uvicorn to stop in the tidy way: it finishes what it is serving, then the lifespan closes voice, the agent
    runners and MCP. A no-op before the server exists (tests, or a request handled by a different process).

    A tidy stop is not guaranteed - uvicorn waits for open connections, and the bar holds one - so after `force_after`
    seconds whatever is still running is stopped by pid (the bar included) and this process ends. That is the timeout
    fallback, never the first move."""
    def later() -> None:
        time.sleep(delay)
        if _server is not None:
            _server.should_exit = True
        if force_after is None:
            return
        time.sleep(force_after)
        from . import line_procs
        report = line_procs.stop_line(skip={os.getpid()}, grace=1.0)
        log.warning("QUIT: the tidy stop did not finish; what was left was stopped: %s", report)
        os._exit(0)

    threading.Thread(target=later, daemon=True, name="line-stop").start()


def _quit_watchdog() -> None:
    time.sleep(QUIT_FALLBACK)
    if _quit["taken"]:
        return                                    # the bar has it and is running the same stop: two actors would race
    log.warning("no Line bar took the quit; stopping this copy of Line itself")
    stop_serving(0)


def set_visible(show: bool, *, launch_local: bool = True) -> None:
    global _launch
    if show and launch_local and not running():
        _launch = subprocess.Popen(
            [str(PYTHON), str(SCRIPT)], cwd=DESKTOP,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    db.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", ["line_visible", "1" if show else "0"])
