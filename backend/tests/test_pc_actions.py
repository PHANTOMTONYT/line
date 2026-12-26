"""The two PC actions that still could not work once Line was allowed to act: recording the screen, and closing an
app whose window Windows does not title (22 Dec: "record the screen" launched nothing, "close the calculator" said
"No open calculator windows to close" with the Calculator on screen)."""
import asyncio
import os
import time

import pytest

from app import app_launch, screen_record, windows_layout


@pytest.fixture
def pc(monkeypatch):
    """The spoken-name path, on whatever machine runs the tests."""
    monkeypatch.setattr(app_launch, "available", lambda: True)
    return app_launch


# ---- one app, one key: "CalculatorApp.exe", "calculator.exe", "Calculator" ----
def test_an_app_is_recognised_by_its_name_its_process_or_its_host():
    assert windows_layout._app_key("CalculatorApp.exe") == "calculator"
    assert windows_layout._app_key("calculator.exe") == "calculator"
    assert windows_layout._app_key("Calculator") == "calculator"
    assert windows_layout._app_key("chrome.exe") == "chrome"


def test_a_window_title_still_names_the_app_when_its_process_does_not():
    # Word's process is winword.exe; its window ends with the name the owner says
    assert windows_layout._title_says("Lab expt 6.docx  -  Protected View - Word", "Word")
    assert windows_layout._title_says("Calculator", "calculator")
    assert not windows_layout._title_says("a song - YouTube - Google Chrome", "Word")
    assert not windows_layout._title_says("Calculator - Google Chrome", "Calculator")   # a tab about it, not the app


class _Enum:
    """Just enough of the Win32 window list to prove the matching rules anywhere."""

    def __init__(self, rows):
        self.rows = rows                              # [(hwnd, title)]

    def EnumWindows(self, cb, _):
        for hwnd, _title in self.rows:
            cb(hwnd, 0)

    def IsWindowVisible(self, hwnd):
        return True

    def GetWindow(self, hwnd, flag):
        return 0

    def GetWindowLongW(self, hwnd, index):
        return 0


def test_windows_of_finds_the_calculator_and_leaves_everything_else_alone(monkeypatch):
    rows, exes, hosted, real = [], {}, {}, {}
    def add(hwnd, title, exe, is_real=True, inner=""):
        rows.append((hwnd, title))
        exes[hwnd], real[hwnd], hosted[hwnd] = exe, is_real, inner
    add(1, "Calculator", "applicationframehost.exe", inner="calculatorapp.exe")   # the Store app's frame
    add(2, "", "calculatorapp.exe")                                              # the same app, untitled
    add(3, "", "calculatorapp.exe", is_real=False)                               # an untitled helper window
    add(4, "Line", "python.exe")                                                 # Line's own bar
    add(5, "a song - YouTube - Google Chrome", "chrome.exe")
    monkeypatch.setattr(windows_layout, "_user32", _Enum(rows))
    monkeypatch.setattr(windows_layout, "_title_of", lambda h: dict(rows)[h])
    monkeypatch.setattr(windows_layout, "_exe_of", lambda h: exes[h])
    monkeypatch.setattr(windows_layout, "_hosted", lambda h: hosted[h])
    monkeypatch.setattr(windows_layout, "_is_app_window", lambda h, title: real[h])
    assert windows_layout.windows_of("calculator") == [1, 2]
    assert windows_layout.windows_of("calculator.exe") == [1, 2]
    assert windows_layout.windows_of("line") == []                  # the bar is never something to close
    assert windows_layout.windows_of("python.exe") == []
    assert windows_layout.windows_of("chrome") == [5]


def test_app_windows_asks_the_start_menu_for_the_real_name(monkeypatch):
    monkeypatch.setattr(windows_layout, "windows_of", lambda name: [] if name.lower() == "calc" else [7])
    monkeypatch.setattr(app_launch, "find", lambda name: {"name": "Calculator", "id": "x"})
    assert windows_layout.app_windows("calc") == ("Calculator", [7])


def test_closing_an_app_with_no_window_never_falls_back_to_the_one_in_front(monkeypatch):
    closed = []
    monkeypatch.setattr(windows_layout, "windows_of", lambda name: [])
    monkeypatch.setattr(app_launch, "find", lambda name: None)
    monkeypatch.setattr(windows_layout, "close_window", lambda h: closed.append(h))
    out = windows_layout.close_windows("firefox")
    assert out["status"] == "failed" and "firefox" in out["error"]
    assert closed == []


def test_close_windows_closes_only_the_windows_of_that_app(monkeypatch):
    closed = []
    monkeypatch.setattr(windows_layout, "windows_of", lambda name: [11, 12])
    monkeypatch.setattr(windows_layout, "close_window", lambda h: closed.append(h))
    monkeypatch.setattr(windows_layout, "gone", lambda hs, wait=4.0: (2, 0))
    out = windows_layout.close_windows("calculator")
    assert out == {"status": "closed", "app": "calculator", "closed": 2, "still_open": 0}
    assert closed == [11, 12]


# ---- the recorder: the clip on disk is the truth, not the keypress ----
def test_the_recorder_starts_on_the_chord_and_saves_what_windows_wrote(monkeypatch, tmp_path):
    monkeypatch.setattr(screen_record, "available", lambda: True)
    monkeypatch.setattr(screen_record, "folder", lambda: str(tmp_path))
    monkeypatch.setattr(screen_record, "_capture_enabled", lambda: True)
    lock = {"on": False}
    monkeypatch.setattr(screen_record, "_writing", lambda path: lock["on"])

    def chord():
        clip = tmp_path / "clip.mp4"
        if lock["on"]:
            clip.write_bytes(b"\0" * 64)                 # finished: the file is released
            lock["on"] = False
        else:
            clip.write_bytes(b"\0" * 32)                 # Windows creates the clip as it starts recording
            lock["on"] = True
        return True

    monkeypatch.setattr(screen_record, "chord", chord)
    assert screen_record.recording() is None                     # nothing on disk is being written
    started = screen_record.start(wait=2.0)
    assert started["status"] == "recording" and started["file"].endswith("clip.mp4")
    during = screen_record.recording()
    assert during and during["file"].endswith("clip.mp4")
    assert screen_record.start(wait=2.0)["already"] is True      # never a second clip
    stopped = screen_record.stop(wait=3.0)
    assert stopped["status"] == "saved" and stopped["size"] == 64
    assert screen_record.recording() is None


def test_stopping_when_nothing_is_recording_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(screen_record, "available", lambda: True)
    monkeypatch.setattr(screen_record, "folder", lambda: str(tmp_path))
    monkeypatch.setattr(screen_record, "chord", lambda: pytest.fail("the chord would start a recording"))
    assert screen_record.stop() == {"status": "idle", "error": "Nothing is recording."}
    assert app_launch.record_said({"status": "idle"}) == "Nothing is recording, so there's nothing to stop."


def test_a_recording_that_never_appears_is_reported_as_a_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(screen_record, "available", lambda: True)
    monkeypatch.setattr(screen_record, "folder", lambda: str(tmp_path))
    monkeypatch.setattr(screen_record, "_capture_enabled", lambda: True)
    monkeypatch.setattr(screen_record, "chord", lambda: True)
    out = screen_record.start(wait=0.4)
    assert out["status"] == "failed"
    assert app_launch.record_said(out).startswith("I couldn't start a screen recording")


def test_the_sentences_say_where_the_clip_goes():
    said = app_launch.record_said({"status": "recording", "where": r"C:\Users\me\Videos\Captures"})
    assert said == "Recording the screen. The clip will be in your Videos\\Captures folder."
    saved = app_launch.record_said({"status": "saved", "where": r"C:\Users\me\Videos\Captures",
                                    "file": r"C:\Users\me\Videos\Captures\clip.mp4", "size": 11534336})
    assert "clip.mp4" in saved and "11.0 MB" in saved and "Videos\\Captures" in saved
    assert app_launch.record_said({"status": "recording", "already": True, "seconds": 12}).startswith("Already recording")


# ---- spoken forms ----
@pytest.mark.parametrize("said", ["Record the screen.", "record my screen", "start recording", "start screen recording",
                                  "hey line, record the screen", "capture the screen", "record the screen for me"])
def test_asking_to_record_the_screen(said):
    assert app_launch.record_action(said) == "start"


@pytest.mark.parametrize("said", ["Stop recording.", "stop the recording", "end the recording", "finish recording"])
def test_asking_to_stop_recording(said):
    assert app_launch.record_action(said) == "stop"


@pytest.mark.parametrize("said", ["take a screenshot", "record a video of my cat on youtube", "open the calculator"])
def test_not_a_screen_recording(said):
    assert app_launch.record_action(said) == ""


def test_record_the_screen_is_answered_by_the_recorder(pc, monkeypatch):
    monkeypatch.setattr(screen_record, "start",
                        lambda wait=10.0: {"status": "recording", "file": r"C:\Users\me\Videos\Captures\clip.mp4",
                                           "where": r"C:\Users\me\Videos\Captures"})
    reply = asyncio.run(pc.try_handle("Record the screen.", "desktop"))
    assert reply == "Recording the screen. The clip will be in your Videos\\Captures folder."


def test_stop_recording_ends_it_and_names_the_file(pc, monkeypatch):
    monkeypatch.setattr(screen_record, "stop",
                        lambda wait=15.0: {"status": "saved", "file": r"C:\Users\me\Videos\Captures\clip.mp4",
                                           "size": 2097152, "where": r"C:\Users\me\Videos\Captures"})
    reply = asyncio.run(pc.try_handle("Stop recording.", "desktop"))
    assert reply.startswith("Stopped. clip.mp4 is saved in your Videos\\Captures folder")


def test_the_game_bar_name_records_instead_of_launching_an_overlay(monkeypatch):
    monkeypatch.setattr(screen_record, "recording", lambda: None)
    monkeypatch.setattr(screen_record, "start",
                        lambda wait=10.0: {"status": "recording", "file": "clip.mp4", "where": r"C:\Users\me\Videos\Captures"})
    out = app_launch.open_app("Xbox Game Bar")
    assert out["status"] == "recording" and out["said"].startswith("Recording the screen")


def test_close_the_calculator_closes_the_window_it_found(pc, monkeypatch):
    monkeypatch.setattr(windows_layout, "app_windows", lambda name: ("Calculator", [9]))
    monkeypatch.setattr(windows_layout, "close_windows",
                        lambda name, count=0: {"status": "closed", "app": "Calculator", "closed": 1, "still_open": 0})
    assert asyncio.run(pc.try_handle("Close the calculator.", "desktop")) == "Closed 1 Calculator window."


def test_closing_right_after_opening_waits_for_its_window(pc, monkeypatch):
    # "open the calculator", then "close the calculator" 60 ms later: the window is still drawing (22 Dec)
    monkeypatch.setattr(app_launch, "_last_opened", {"name": "Calculator", "at": time.time()})
    asked = []

    def app_windows(name):
        asked.append(name)
        return ("Calculator", [5] if len(asked) > 1 else [])
    monkeypatch.setattr(windows_layout, "app_windows", app_windows)
    monkeypatch.setattr(windows_layout, "close_windows",
                        lambda name, count=0: {"status": "closed", "app": "Calculator", "closed": 1, "still_open": 0})
    assert asyncio.run(pc.try_handle("Close the calculator.", "desktop")) == "Closed 1 Calculator window."
    assert len(asked) >= 2


def test_an_app_Line_did_not_open_gets_no_wait(pc, monkeypatch):
    monkeypatch.setattr(app_launch, "_last_opened", {"name": "", "at": 0.0})
    monkeypatch.setattr(windows_layout, "app_windows", lambda name: ("firefox", []))
    started = time.monotonic()
    assert asyncio.run(pc.try_handle("Close Firefox.", "desktop")) is None      # the agent may know better
    assert time.monotonic() - started < 1.0


def test_close_says_what_the_window_list_shows():
    assert app_launch.close_said({"status": "failed", "error": "No open firefox windows to close."}) == \
        "No open firefox windows to close."
    assert app_launch.close_said({"status": "partly", "app": "chrome", "closed": 1, "still_open": 2}) == \
        "Closed 1 of 3 Chrome windows; the rest are still open."
