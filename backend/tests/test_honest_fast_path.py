"""The fast path may only say what the window, the tab strip or the task table shows (22 Dec).

The owner: "sometimes it takes input and says it did but actually doesn't do". Each test here pins one sentence to the
state it must be read from, and the failure case where the action did not happen.
"""
import asyncio

import pytest

from app import chain, instant, win_input


def _titles(monkeypatch, values):
    """win_input.title answers from `values` in turn (the last one sticks)."""
    seq = list(values)

    def title(_hwnd):
        return seq.pop(0) if len(seq) > 1 else seq[0]
    monkeypatch.setattr(win_input, "title", title)


def test_a_stuttered_command_is_read_once():
    assert instant._norm("Close the close the tab.") == "close the tab"
    assert instant._norm("close close the tab") == "close the tab"
    assert instant._norm("close the close the close the tab") == "close the tab"
    assert instant._norm("scroll down") == "scroll down"
    assert instant.match("Close the close the tab.")[1] == ("close_tabs", 1)


def test_new_tab_is_claimed_only_when_a_new_tab_page_is_in_front(monkeypatch):
    monkeypatch.setattr(instant, "_keys", lambda *names: None)
    monkeypatch.setattr(instant, "_NEW_TAB_WAIT", 0.05)
    _titles(monkeypatch, ["New Tab - Google Chrome"])
    assert instant._new_tab(1, "YouTube - Google Chrome") == "Opened a new tab."


def test_new_tab_says_so_when_no_tab_appeared(monkeypatch):
    monkeypatch.setattr(instant, "_keys", lambda *names: None)
    monkeypatch.setattr(instant, "_NEW_TAB_WAIT", 0.05)
    _titles(monkeypatch, ["YouTube - Google Chrome"])
    assert instant._new_tab(1, "YouTube - Google Chrome") == "I pressed Ctrl+T, but no new tab opened."


def test_new_tab_says_there_is_no_tab_strip_on_a_non_browser(monkeypatch):
    monkeypatch.setattr(instant, "_keys", lambda *names: None)
    assert "isn't a browser" in instant._new_tab(1, "Untitled - Notepad")


def test_a_switched_tab_is_a_title_that_changed(monkeypatch):
    monkeypatch.setattr(instant, "_keys", lambda *names: None)
    _titles(monkeypatch, ["A - Google Chrome", "B - Google Chrome"])
    assert instant._switch_tab(1, ("ctrl", "tab")) == "Switched tabs."
    _titles(monkeypatch, ["Only one - Google Chrome"])
    assert instant._switch_tab(1, ("ctrl", "tab")) == "The tab in front didn't change."


def test_stop_with_nothing_running_says_nothing_was_stopped(monkeypatch):
    from app import db
    monkeypatch.setattr(db, "query", lambda *a, **k: [])
    assert asyncio.run(instant.stop_running()) == "Nothing was running, so there was nothing to stop."


class _Live:
    def done(self):
        return False


def test_a_running_row_from_a_dead_backend_is_not_reported_as_running(monkeypatch):
    """A killed backend leaves tasks marked RUNNING: nothing is running, so nothing may be said to have stopped."""
    from app import db, supervisor as sup
    monkeypatch.setattr(db, "query", lambda *a, **k: [{"id": "task_old", "instruction": "price of bitcoin"}])
    monkeypatch.setattr(sup.supervisor, "_tasks", {}, raising=False)
    monkeypatch.setattr(sup.supervisor, "cancel", lambda task_id: pytest.fail("nothing to cancel"))
    assert asyncio.run(instant.stop_running()) == "Nothing was running, so there was nothing to stop."


def test_stop_reports_the_task_only_once_its_status_changed(monkeypatch):
    from app import db, supervisor as sup
    calls = []
    monkeypatch.setattr(db, "query", lambda *a, **k: [{"id": "task_1", "instruction": "summarise my mail"}])
    monkeypatch.setattr(sup.supervisor, "_tasks", {"task_1": _Live()}, raising=False)
    monkeypatch.setattr(sup.supervisor, "cancel", lambda task_id: calls.append(task_id) or True)
    monkeypatch.setattr(instant, "_STOP_WAIT", 0.05)

    monkeypatch.setattr(db, "get", lambda *a, **k: {"status": "CANCELLED"})
    assert asyncio.run(instant.stop_running()) == "Stopped: summarise my mail."
    assert calls == ["task_1"]

    monkeypatch.setattr(db, "get", lambda *a, **k: {"status": "RUNNING"})
    assert asyncio.run(instant.stop_running()).startswith("I asked it to stop")


def test_skip_needs_something_playing(monkeypatch):
    monkeypatch.setattr(instant, "browser_window", lambda words="": (0, ""))
    assert "nothing to skip" in asyncio.run(instant._screen_skip("Skip that."))
    assert asyncio.run(instant._screen_skip("open the first video")) is None       # not a skip at all


def test_showing_reads_the_window_title_not_the_wish(monkeypatch):
    _titles(monkeypatch, ["YouTube - Google Chrome"])
    assert chain.showing("https://www.youtube.com/", 1, 0.05)
    _titles(monkeypatch, ["New Tab - Google Chrome"])
    assert not chain.showing("https://www.youtube.com/", 1, 0.05)


def test_open_says_only_the_sites_a_window_really_shows(monkeypatch):
    monkeypatch.setattr(chain.sys, "platform", "win32")
    monkeypatch.setattr(chain, "_web", lambda urls, reuse=True: _shown([urls[0]], "the window didn't finish loading it"))
    out = asyncio.run(chain.try_handle("open YouTube and GitHub", "desktop"))
    assert out.startswith("Opened YouTube;"), out
    assert "Couldn't open GitHub" in out, out


async def _shown(urls, problem):
    return {"shown": list(urls), "problem": problem}


def test_a_failed_site_is_never_reported_as_opened(monkeypatch):
    monkeypatch.setattr(chain.sys, "platform", "win32")
    monkeypatch.setattr(chain, "_web", lambda urls, reuse=True: _shown([], "the browser didn't open"))
    out = asyncio.run(chain.try_handle("open YouTube and GitHub", "desktop"))
    assert "Opened" not in out and "Couldn't open" in out, out
