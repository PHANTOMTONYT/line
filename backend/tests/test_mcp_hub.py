"""The MCP hub that connects outside servers (Windows-MCP for PC control) to the agent."""
import asyncio
import json
import threading
from types import SimpleNamespace

from app import mcp_hub


def test_pc_control_does_not_need_an_approval():
    """This is the owner's own PC: record the screen, close the calculator and type in a box act (see the policy
    rules in tests/test_approval_policy.py, which own the knob and the sensitive families)."""
    assert not mcp_hub.needs_approval("PowerShell", {"command": "dir"})
    assert not mcp_hub.needs_approval("FileSystem", {"mode": "delete", "path": "C:/x"})
    assert not mcp_hub.needs_approval("Registry", {"mode": "set"})
    assert not mcp_hub.needs_approval("Process", {"mode": "kill"})
    assert not mcp_hub.needs_approval("Click", {"label": 3})
    assert not mcp_hub.needs_approval("Type", {"text": "hello"})
    assert not mcp_hub.needs_approval("App", {"mode": "launch_executable", "executable": "cmd.exe", "args": ["/c", "x"]})


def test_a_tightened_policy_puts_the_card_back(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "auto_allow", "")
    assert mcp_hub.needs_approval("Process", {"mode": "kill"})
    assert mcp_hub.needs_approval("PowerShell", {"command": "dir"})


def test_start_does_nothing_under_tests():
    mcp_hub.start()
    assert mcp_hub._thread is None


class _FakeSession:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=f"did {name}")], is_error=False)


def _with_fake_server(monkeypatch):
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    session = _FakeSession()
    monkeypatch.setattr(mcp_hub, "_loop", loop)
    monkeypatch.setitem(mcp_hub._sessions, "pc", session)
    spec = {"description": "x", "schema": {"type": "object"}, "readonly": False}
    monkeypatch.setitem(mcp_hub._tools, "pc_filesystem", ("pc", "FileSystem", spec))
    monkeypatch.setitem(mcp_hub._tools, "pc_click", ("pc", "Click", spec))
    return loop, session


def test_declined_change_never_reaches_the_pc(monkeypatch):
    """A card only exists when the owner tightened AUTO_ALLOW; if they then say no, nothing runs."""
    from app.config import settings
    monkeypatch.setattr(settings, "auto_allow", "")
    loop, session = _with_fake_server(monkeypatch)

    async def no(*a):
        return False
    monkeypatch.setattr(mcp_hub, "_approved", no)
    out = json.loads(asyncio.run(mcp_hub.call("pc_filesystem", {"mode": "delete", "path": "C:/notes.txt"})))
    assert out["status"] == "cancelled" and session.calls == []
    loop.call_soon_threadsafe(loop.stop)


def test_plain_action_runs_on_the_hub_thread(monkeypatch):
    loop, session = _with_fake_server(monkeypatch)
    assert mcp_hub.has("pc_click") and mcp_hub.is_pc_tool("pc_click") and "pc_click" in mcp_hub.specs()
    assert asyncio.run(mcp_hub.call("pc_click", {"label": 4})) == "did Click"
    assert session.calls == [("Click", {"label": 4})]
    loop.call_soon_threadsafe(loop.stop)


class _BusySession:
    """Windows-MCP while the person is at the keyboard: every direct action is refused with its own JSON code."""

    def __init__(self):
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        text = '{"code": "USER_CONTROL", "status": {"state": "user", "wait_seconds": 9.9, "policy": "relaxed"}}'
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], is_error=True)


def _with_busy_server(monkeypatch):
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    session = _BusySession()
    monkeypatch.setattr(mcp_hub, "_loop", loop)
    monkeypatch.setitem(mcp_hub._sessions, "pc", session)
    spec = {"description": "x", "schema": {"type": "object"}, "readonly": False}
    monkeypatch.setitem(mcp_hub._tools, "pc_type", ("pc", "Type", spec))
    return loop, session


def test_type_without_a_target_types_at_the_pointer(monkeypatch):
    """The quick model drops loc/label on a page it was just handed; that must not become a 5.6 s failure."""
    loop, session = _with_fake_server(monkeypatch)
    monkeypatch.setitem(mcp_hub._tools, "pc_type", ("pc", "Type", {"description": "x", "schema": {}, "readonly": False}))
    monkeypatch.setattr(mcp_hub, "_pointer", lambda: (1263, 186))
    out = asyncio.run(mcp_hub.call("pc_type", {"text": "music", "press_enter": True}))
    assert session.calls == [("Type", {"text": "music", "press_enter": True, "loc": [1263, 186]})]
    assert "did Type" in out and "1263, 186" in out
    loop.call_soon_threadsafe(loop.stop)


def test_a_given_target_is_left_alone(monkeypatch):
    loop, session = _with_fake_server(monkeypatch)
    monkeypatch.setitem(mcp_hub._tools, "pc_type", ("pc", "Type", {"description": "x", "schema": {}, "readonly": False}))
    monkeypatch.setattr(mcp_hub, "_pointer", lambda: (1, 1))
    asyncio.run(mcp_hub.call("pc_type", {"text": "hi", "label": 7}))
    assert session.calls == [("Type", {"text": "hi", "label": 7})]
    loop.call_soon_threadsafe(loop.stop)


def test_a_control_refusal_reads_as_a_sentence(monkeypatch):
    """`USER_CONTROL` is the person using their own PC, not a broken tool: it used to surface as 'a system restriction'."""
    loop, _ = _with_busy_server(monkeypatch)
    out = asyncio.run(mcp_hub.call("pc_type", {"text": "music", "loc": [10, 20]}))
    assert out.startswith("ERROR: NOT DONE")
    assert "using the PC" in out and "{" not in out
    loop.call_soon_threadsafe(loop.stop)
