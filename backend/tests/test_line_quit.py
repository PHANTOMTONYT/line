"""Quitting Line for real: the whole app goes, in order, and nothing of the owner's own is touched.

The defect these cover (22 Dec 2026): there was no way to quit. × only hid the bar and the server kept listening, so
the owner had to taskkill processes - which matched by image name and also killed their unrelated Python programs.
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import instant, line, line_procs  # noqa: E402

REPO = str(line_procs.REPO)
BAR = f"{REPO}\\desktop\\the_line.py"
BAR_STUB = f"{REPO}\\desktop\\.venv\\Scripts\\python.exe {BAR}"
SERVER_STUB = f"{REPO}\\backend\\.venv\\Scripts\\python.exe -m app.main"
SERVER_CHILD = '"C:\\Programs\\Python311\\python.exe" -m app.main'          # the venv launcher stub's real interpreter
UVX = f"C:\\bin\\uvx.EXE --from windows-mcp@0.9.1 python {REPO}\\backend\\pc_control\\launch.py serve"
UV = f"C:\\bin\\uv.EXE tool uvx --from windows-mcp@0.9.1 python {REPO}\\backend\\pc_control\\launch.py serve"
PC = f'"C:\\uv-cache\\python.exe" {REPO}\\backend\\pc_control\\launch.py serve'
LIVEKIT = f"{REPO}\\tools\\livekit\\livekit-server.exe --dev --bind 127.0.0.1"


def proc(pid: int, ppid: int, cmd: str, exe: str = "C:\\Programs\\Python311\\python.exe", name: str = "python.exe"):
    return line_procs.Proc(pid=pid, ppid=ppid, name=name, cmd=cmd, exe=exe, role=line_procs.role_of(cmd, exe) or "")


@pytest.fixture
def running(monkeypatch):
    """A PC with Line running and the owner's other Python work on it, the way it really looks (22 Dec)."""
    table = {
        100: proc(100, 1, SERVER_STUB),                                     # the server's venv launcher stub
        101: proc(101, 100, SERVER_CHILD),                                  # what it really runs: -m app.main, listener
        102: proc(102, 101, UVX),                                           # PC control (Windows-MCP)
        103: proc(103, 102, UV),
        104: proc(104, 103, PC),
        105: proc(105, 104, PC),
        110: proc(110, 1, BAR_STUB),                                        # the bar
        111: proc(111, 110, f'"C:\\Programs\\Python311\\python.exe" {BAR}'),
        300: proc(300, 1, LIVEKIT, exe=f"{REPO}\\tools\\livekit\\livekit-server.exe", name="livekit-server.exe"),
        # not Line's, and never touched:
        200: proc(200, 1, '"C:\\Twiggy\\.venv\\Scripts\\python.exe" -m uvicorn main:app --port 8000'),
        201: proc(201, 200, '"C:\\Twiggy\\.venv\\Scripts\\python.exe" -m uvicorn main:app --port 8000'),
        202: proc(202, 1, '"C:\\Programs\\Python311\\python.exe" -m app.main'),          # same module name, other app
        203: proc(203, 1, 'C:\\Programs\\Python311\\python.exe -c "import time; time.sleep(600)"'),
        204: proc(204, 1, '"C:\\Other\\.venv\\Scripts\\python.exe" -m uvicorn main:app --port 8004'),
    }
    monkeypatch.setattr(line_procs, "snapshot", lambda: table)
    return table


def test_it_finds_all_of_line_and_nothing_else(running):
    found = {p.pid for p in line_procs.line_processes()}
    assert found == {100, 101, 102, 103, 104, 105, 110, 111, 300}
    assert found.isdisjoint({200, 201, 202, 203, 204})       # the owner's uvicorn servers, a decoy and a script stay


def test_every_part_is_named_for_the_report(running):
    roles = {p.pid: p.role for p in line_procs.line_processes()}
    assert roles[110] == "the bar" and roles[111] == "the bar"
    assert roles[100] == "the server" and "the server" in roles[101]
    assert roles[102] == "PC control" and roles[105] == "PC control"
    assert roles[300] == "LiveKit"


def test_a_decoy_elsewhere_is_not_line():
    other = {1: proc(1, 0, '"C:\\Programs\\Python311\\python.exe" -m app.main')}
    assert line_procs.line_processes(other) == []


def test_stop_asks_first_and_forces_only_what_is_left(running, monkeypatch):
    alive, asked, killed = set(running), [], []

    def close(pid):
        asked.append(pid)
        if pid in (100, 110):                 # the server and the bar close their own way
            alive.discard(pid)
        return 1

    def kill(pid, wait=3.0):
        killed.append(pid)
        alive.discard(pid)
        return True

    monkeypatch.setattr(line_procs, "_close_windows", close)
    monkeypatch.setattr(line_procs, "_kill", kill)
    monkeypatch.setattr(line_procs, "alive", lambda pid: pid in alive)
    report = line_procs.stop_line(skip={110, 111})     # the bar is the caller: it goes last, by itself

    assert 110 not in asked and 111 not in asked
    assert set(asked) == {100, 101, 102, 103, 104, 105, 300}
    assert set(killed) == {101, 102, 103, 104, 105, 300}          # never the ones that closed when asked
    assert report["left"] == [] and report["stopped"]
    assert alive.isdisjoint({100, 101, 102, 103, 104, 105, 300})


def test_only_the_launcher_stub_above_the_caller_is_spared(running, monkeypatch):
    monkeypatch.setattr(line_procs.os, "getpid", lambda: 111)              # the bar's own interpreter
    assert line_procs._above_me(running) == {111, 110}                     # and the stub that started it, nothing more
    monkeypatch.setattr(line_procs.os, "getpid", lambda: 101)              # the server's own interpreter
    assert line_procs._above_me(running) == {101, 100}


def test_stopping_from_the_bar_stops_the_server_that_started_it(running, monkeypatch):
    """The bar is started *by* the server, so the server is its ancestor: that must not excuse it (22 Dec: it did)."""
    monkeypatch.setattr(line_procs.os, "getpid", lambda: 111)
    asked, killed = [], []
    monkeypatch.setattr(line_procs, "_close_windows", lambda pid: asked.append(pid) or 1)
    monkeypatch.setattr(line_procs, "alive", lambda pid: False)
    monkeypatch.setattr(line_procs, "_kill", lambda pid, wait=3.0: killed.append(pid) or True)
    line_procs.stop_line(grace=0.0)
    assert {100, 101} <= set(asked)
    assert 110 not in asked and 111 not in asked


@pytest.mark.parametrize("said", ["close yourself", "Quit", "quit line", "quit the line", "shut down",
                                  "shut yourself down", "shut line down", "exit Line", "Close Line",
                                  "close down yourself", "hey line, please close yourself.", "Quit please."])
def test_the_words_that_quit_line(said):
    matched = instant.match(said)
    assert matched and matched[1][0] == "quit_line", said


@pytest.mark.parametrize("said,action", [("close the tabs", "close_tabs"), ("close this tab", "close_tabs"),
                                         ("close chrome", "close_app"), ("close it", "close_window"),
                                         ("close the window", "close_window")])
def test_closing_windows_on_screen_is_untouched(said, action):
    matched = instant.match(said)
    assert matched and matched[1][0] == action, said


@pytest.mark.parametrize("said", ["close the door", "shut down the computer", "shut down the pc", "quit the meeting",
                                  "close the tabs I don't need", "stop"])
def test_only_line_itself_is_quit(said):
    matched = instant.match(said)
    assert matched is None or matched[1][0] != "quit_line", said


def test_quit_says_one_line_and_hands_it_to_the_bar_once(monkeypatch):
    monkeypatch.setattr(line, "_quit", {"said": "", "ready": 0.0, "taken": False})
    monkeypatch.setattr(line, "QUIT_GRACE", 30.0)
    assert line.request_quit() == "Closing Line."
    assert line.take_commands() == []                  # the sentence plays first: the bar must still exist to play it
    monkeypatch.setattr(line, "QUIT_GRACE", 0.0)
    monkeypatch.setattr(line, "_quit", {"said": "Closing Line.", "ready": 0.0, "taken": False})
    assert [c["cmd"] for c in line.take_commands()] == ["quit"]
    assert line.take_commands() == []                  # one bar, one quit, never a second


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process handles")
def test_a_real_process_can_be_seen_and_stopped():
    """The stop is only as good as these two calls: a truncated handle made every one of them read "already gone"."""
    import subprocess

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert line_procs.alive(child.pid)
        assert line_procs._kill(child.pid)
        assert not line_procs.alive(child.pid)
    finally:
        child.kill()


def test_the_quit_endpoint_answers_and_stops_the_server_tidily(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr(line, "_quit", {"said": "", "ready": 0.0, "taken": False})
    monkeypatch.setattr(main, "line_local", lambda request: True)      # TestClient is not on loopback
    tidy = []
    monkeypatch.setattr(line, "stop_serving", lambda delay=0.4, force_after=None: tidy.append((delay, force_after)))
    with TestClient(main.app) as client:
        response = client.post("/api/v1/line/quit")
        assert response.status_code == 200
        assert response.json() == {"quitting": True, "said": "Closing Line."}
        assert tidy == [(0.4, line.SERVER_FORCE)]           # nothing else runs the stop: this server finishes it
        tidy.clear()
        assert client.post("/api/v1/line/quit?by=bar").status_code == 200
        assert tidy == [(0.4, line.SERVER_FORCE_BAR)]       # the bar is stopping it: the fallback waits for it
    assert line.quit_requested()
    assert line.SERVER_FORCE_BAR > line.SERVER_FORCE > 0, "the fallback is a timeout, never the first move"
