"""Which processes on this PC are Line's own, and how to stop every one of them.

"Close Line" used to mean a taskkill by image name, which also killed the owner's unrelated Python programs
(22 Dec 2026). Nothing here ever goes by image name alone: a process is Line's when it runs one of Line's own program
files from this install, or when the command line names one of them, and everything a matched process started (the venv
launcher stub's child interpreter, the PC-control helper under it, a browser it opened) is Line's too, through its
parent chain.

Nothing in here imports the rest of the app, so the bar (its own venv) can load this file on its own.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("line.procs")

REPO = Path(__file__).resolve().parents[2]
SERVER_ARG = re.compile(r"-m\s+app\.main(?:\s|$)")
PROGRAMS = ("python", "pythonw", "uv", "uvx", "livekit-server")
WINDOWS = sys.platform == "win32"

# Line's own program files, each an absolute path inside this install, with what it is called in words
_OWNED = {"desktop\\the_line.py": "the bar", "desktop\\the_line.pyw": "the bar",
          "backend\\pc_control\\launch.py": "PC control", "backend\\voice_agent.py": "the voice agent",
          "tools\\livekit\\livekit-server.exe": "LiveKit"}
_BACKEND_PYTHON = Path(os.path.normcase(str(REPO / "backend" / ".venv" / "Scripts" / "python.exe")))


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    name: str
    cmd: str
    exe: str
    role: str

    def as_dict(self) -> dict:
        return {"pid": self.pid, "name": self.name, "role": self.role, "cmd": (self.cmd or "")[:300]}


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _query() -> str:
    """Only the candidates: Line's program names, or anything whose command line or program file is in this install."""
    names = "|".join(PROGRAMS)
    return ("Get-CimInstance Win32_Process | Where-Object { "
            f"$_.Name -match '^({names})\\.exe$' "
            f"-or ($_.CommandLine -and $_.CommandLine.Contains({_ps_quote(str(REPO))})) "
            f"-or ($_.ExecutablePath -and $_.ExecutablePath.Contains({_ps_quote(str(REPO))})) "
            "} | Select-Object ProcessId,ParentProcessId,Name,CommandLine,ExecutablePath | ConvertTo-Json -Compress")


def _owned_paths() -> dict[str, str]:
    out = {}
    for rel, role in _OWNED.items():
        path = os.path.normcase(str(REPO.joinpath(*rel.split("\\"))))
        out[path] = role
        out[path.replace("\\", "/")] = role
    return out


def role_of(cmd: str, exe: str) -> str | None:
    """What this process is in Line, or None when it is not Line's."""
    cmd, exe = (cmd or "").lower(), (exe or "").lower()
    for path, role in _owned_paths().items():
        if path in cmd or path in exe:
            return role
    backend = str(_BACKEND_PYTHON).lower()
    if SERVER_ARG.search(cmd) and (backend in cmd or backend in exe):
        return "the server"
    return None


def snapshot() -> dict[int, Proc]:
    """Every process on this PC that could be Line's, by pid."""
    if not WINDOWS:
        return {}
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _query()],
                             capture_output=True, text=True, timeout=30,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        rows = json.loads(out.stdout or "[]")
    except Exception as exc:                       # no PowerShell, a timeout: the caller reports what it could not see
        log.warning("could not list processes: %s", exc)
        return {}
    rows = rows if isinstance(rows, list) else [rows]
    procs: dict[int, Proc] = {}
    for row in rows:
        try:
            cmd, exe = str(row.get("CommandLine") or ""), str(row.get("ExecutablePath") or "")
            procs[int(row["ProcessId"])] = Proc(pid=int(row["ProcessId"]), ppid=int(row.get("ParentProcessId") or 0),
                                                name=str(row.get("Name") or ""), cmd=cmd, exe=exe,
                                                role=role_of(cmd, exe) or "")
        except (KeyError, TypeError, ValueError):
            continue
    return procs


def line_processes(procs: dict[int, Proc] | None = None) -> list[Proc]:
    """Line's own processes: every one that runs a Line program file, and everything those started (by parent chain).

    A process that merely looks like Line (another app's `python -m app.main`, a uvicorn somewhere else) is not in
    here, and nothing outside the tree is ever touched."""
    procs = snapshot() if procs is None else procs
    keep = {pid for pid, p in procs.items() if p.role}
    changed = bool(keep)
    while changed:
        changed = False
        for pid, p in procs.items():
            if pid not in keep and p.ppid in keep:
                keep.add(pid)
                changed = True
    found = []
    for pid in keep:
        p = procs[pid]
        found.append(p if p.role else Proc(p.pid, p.ppid, p.name, p.cmd, p.exe, _child_role(procs, p)))
    return sorted(found, key=lambda p: (p.role != "the bar", p.pid))


def _child_role(procs: dict[int, Proc], p: Proc) -> str:
    """A child with no program file of its own (the venv launcher stub's real interpreter) belongs to its parent."""
    parent = procs.get(p.ppid)
    while parent is not None:
        if parent.role:
            return f"{parent.role}'s own process"
        parent = procs.get(parent.ppid)
    return "a child of Line"


WM_CLOSE = 0x0010
PROCESS_TERMINATE, SYNCHRONIZE, QUERY, STILL_ACTIVE = 0x0001, 0x00100000, 0x1000, 259
_kernel, _user32 = None, None


def _api():
    """The two Win32 libraries, with signatures declared: without them ctypes hands back a truncated handle and every
    call quietly fails (which read as "that process is already gone" and quietly skipped the whole stop)."""
    global _kernel, _user32
    if _kernel is None:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.GetExitCodeProcess.restype = wintypes.BOOL
        k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.TerminateProcess.restype = wintypes.BOOL
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.WaitForSingleObject.restype = wintypes.DWORD
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        _kernel, _user32 = k, u
    return _kernel, _user32


def _close_windows(pid: int) -> int:
    """Ask a window to close the way the X does: the tidy way out for anything that has one (the bar does)."""
    if not WINDOWS:
        return 0
    try:
        import ctypes
        from ctypes import wintypes
        kernel, user32 = _api()
        found: list[int] = []
        enum = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def each(hwnd, _lparam):
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
            return True

        user32.EnumWindows(enum(each), 0)
        for hwnd in found:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        return len(found)
    except Exception as exc:
        log.warning("could not ask %s to close: %s", pid, exc)
        return 0


def alive(pid: int) -> bool:
    if not WINDOWS or pid <= 0:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel, _ = _api()
        handle = kernel.OpenProcess(QUERY, False, pid)      # SYNCHRONIZE alone cannot read the exit code
        if not handle:
            return False
        try:
            code = wintypes.DWORD(0)
            ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    except Exception:
        return False


def _kill(pid: int, wait: float = 3.0) -> bool:
    """Last resort: end the process, and confirm it is gone."""
    if not WINDOWS or pid <= 4:
        return False
    try:
        kernel, _ = _api()
        handle = kernel.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
        if not handle:                       # gone already, or no right to touch it
            return not alive(pid)
        try:
            kernel.TerminateProcess(handle, 1)
            kernel.WaitForSingleObject(handle, int(wait * 1000))
        finally:
            kernel.CloseHandle(handle)
    except Exception as exc:
        log.warning("could not stop %s: %s", pid, exc)
    return not alive(pid)


def _wait_gone(pids: set[int], seconds: float) -> set[int]:
    end = time.monotonic() + seconds
    left = {pid for pid in pids if alive(pid)}
    while left and time.monotonic() < end:
        time.sleep(0.1)
        left = {pid for pid in left if alive(pid)}
    return left


_PY_PATH = re.compile(r'([A-Za-z]:\\[^"\s]*?\.pyw?)(?=\s|"|$)')


def program_of(cmd: str) -> str:
    """The Line program a command line runs: its script, or `-m app.main` (there is no script path in that one)."""
    found = _PY_PATH.findall(cmd or "")
    if found:
        return os.path.normcase(found[-1])
    return "app.main" if SERVER_ARG.search(cmd or "") else ""


def _above_me(procs: dict[int, Proc]) -> set[int]:
    """The caller, and the launcher stub above it that runs the same program (a venv's python.exe runs the real
    interpreter as its child with the same arguments). They end when the caller ends, and must never be killed out from
    under it.

    Only the same program counts: the bar's parent is the server that started it, and stopping the bar must not excuse
    the server just because it is an ancestor (22 Dec: climbing to the first Line process skipped the whole server)."""
    skip = {os.getpid()}
    proc = procs.get(os.getpid())
    mine = program_of(proc.cmd) if proc else ""
    while proc is not None and mine and proc.ppid in procs:
        parent = procs[proc.ppid]
        if not parent.role or program_of(parent.cmd) != mine:
            break
        skip.add(parent.pid)
        proc = parent
    return skip


def stop_line(*, skip=(), grace: float = 2.5, force_wait: float = 3.0) -> dict:
    """Stop every process of this Line install: ask each one that can be asked to close, give it `grace` seconds, then
    force only what is left. `skip` holds pids that stop themselves (the caller, which must outlive the rest)."""
    found = line_processes()
    skip = set(skip) | _above_me({p.pid: p for p in found})
    targets = [p for p in found if p.pid not in skip]
    started = time.monotonic()
    for p in targets:
        _close_windows(p.pid)
    left = _wait_gone({p.pid for p in targets}, grace)
    forced: list[dict] = []
    for pid in sorted(left):
        _kill(pid, force_wait)
        forced.append({"pid": pid, "role": next((p.role for p in targets if p.pid == pid), "")})
    still = {pid for pid in left if alive(pid)}
    # a child may have been started while the first pass ran (a restart): one more look, only for Line's own
    again = [p for p in line_processes() if p.pid not in skip and p.pid not in {q.pid for q in targets}]
    for p in again:
        _kill(p.pid, force_wait)
        forced.append({"pid": p.pid, "role": p.role})
        if alive(p.pid):
            still.add(p.pid)
        else:
            still.discard(p.pid)
    report = {"stopped": [p.as_dict() for p in targets], "forced": forced,
              "left": sorted(still), "seconds": round(time.monotonic() - started, 2)}
    log.info("Line stopped by pid: %s", report)
    return report
