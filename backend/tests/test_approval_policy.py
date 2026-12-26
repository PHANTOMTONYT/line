"""Line's permission policy: the PC acts, and only what leaves it asks (22 Dec 2026).

The owner's report was one complaint in five sentences: "record the screen", "close the calculator" and "yes, I
approved it" each answered with another waiting card. Every case here is one of those, as a rule.
"""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from app import approvals, db, intent, mcp_hub
from app.config import settings


@pytest.fixture(autouse=True)
def _default_policy(monkeypatch):
    """Each test starts from the shipped policy, no remembered 'always', and no card left by another test."""
    monkeypatch.setattr(settings, "auto_allow", approvals.DEFAULT_AUTO_ALLOW)
    approvals.forget_always()
    approvals._quiet_noted.clear()
    db.execute("DELETE FROM approvals WHERE status = 'pending'")      # files share one process and one database
    yield
    approvals.forget_always()
    db.execute("DELETE FROM approvals WHERE status = 'pending'")


def _pending():
    return db.query("SELECT id, action_type FROM approvals WHERE status = 'pending'")


def _fake_server(monkeypatch, exposed: str, tool: tuple[str, str]):
    """A pc server on the hub thread, and one exposed tool on it (same shape as tests/test_mcp_hub.py)."""
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    session = _FakeSession()
    monkeypatch.setattr(mcp_hub, "_loop", loop)
    monkeypatch.setitem(mcp_hub._sessions, "pc", session)
    monkeypatch.setitem(mcp_hub._tools, exposed, (tool[0], tool[1],
                                                  {"description": "x", "schema": {}, "readonly": False}))
    return loop, session


class _FakeSession:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=f"did {name}")], is_error=False)


def _open_card(**kwargs):
    """Run a request in the background until its card is on the screen; returns (asyncio task, reply)."""
    async def scenario(after):
        task = asyncio.create_task(approvals.request(task_id=kwargs.pop("task_id", "task_y"), agent_id=None,
                                                     kind="approval", action_type="message.email", risk="high",
                                                     title="Send the mail to Raj?", payload={"message": "hi"}, **kwargs))
        for _ in range(100):
            if _pending():
                break
            await asyncio.sleep(0.01)
        said = after()
        return said, await asyncio.wait_for(task, 2)

    return scenario


# ---- 1. what acts without a card ----------------------------------------------------------------------------------

def test_pc_control_acts_without_a_card():
    for action in ("pc.powershell", "pc.process", "pc.click", "pc.type", "pc.scroll", "pc.screenshot",
                   "pc.app", "pc.window", "pc.file_system", "pc.registry"):
        allowed, why = approvals.verdict(action)
        assert allowed, action
        assert "AUTO_ALLOW" in why


def test_the_pc_tools_ask_the_policy_not_a_hand_written_list():
    # Every way of doing what it was told went through this list on 22 Dec: record the screen (PowerShell), close
    # the calculator (Process kill), type in a box (Type). None of them is a card now.
    assert not mcp_hub.needs_approval("PowerShell", {"command": "start-snipping tool"})
    assert not mcp_hub.needs_approval("Process", {"mode": "kill", "name": "Calculator"})
    assert not mcp_hub.needs_approval("App", {"mode": "launch_executable", "executable": "cmd.exe"})
    assert not mcp_hub.needs_approval("FileSystem", {"mode": "delete", "path": "C:/x"})
    assert not mcp_hub.needs_approval("Registry", {"mode": "set"})
    assert not mcp_hub.needs_approval("Click", {"label": 3})
    assert not mcp_hub.needs_approval("Type", {"text": "hello"})


def test_a_pc_tool_really_reaches_the_pc_with_no_card(monkeypatch):
    loop, session = _fake_server(monkeypatch, "pc_powershell", ("pc", "PowerShell"))
    out = asyncio.run(mcp_hub.call("pc_powershell", {"command": "Start-SnippingTool"}))
    assert "did PowerShell" in out
    assert session.calls == [("PowerShell", {"command": "Start-SnippingTool"})]
    loop.call_soon_threadsafe(loop.stop)


# ---- 2. what still asks, whatever the knob says --------------------------------------------------------------------

def test_what_leaves_the_pc_always_asks(monkeypatch):
    monkeypatch.setattr(settings, "auto_allow", "*")            # even asked to allow everything
    for action in ("message.email", "message.sms", "mail.send", "phone.tap", "trade.groww.order",
                   "payment.upi", "account.login", "browser.click"):
        allowed, why = approvals.verdict(action)
        assert not allowed, action
        assert "asks every time" in why


def test_the_owner_can_tighten_it_again(monkeypatch):
    monkeypatch.setattr(settings, "auto_allow", "")
    allowed, why = approvals.verdict("pc.process")
    assert not allowed and "empty" in why
    assert mcp_hub.needs_approval("Process", {"mode": "kill"})


def test_a_narrower_list_leaves_the_rest_asking(monkeypatch):
    monkeypatch.setattr(settings, "auto_allow", "pc.click, pc.type")
    assert approvals.verdict("pc.click")[0]
    assert not approvals.verdict("pc.powershell")[0]
    assert mcp_hub.needs_approval("PowerShell", {"command": "dir"})


# ---- 3. the request path: no card, a record, one line in the log ---------------------------------------------------

def test_an_allowed_action_returns_without_a_card():
    decision = asyncio.run(approvals.request(task_id="task_x", agent_id=None, kind="approval",
                                             action_type="pc.process", risk="high",
                                             title="Run on your PC: Process (kill)", payload={"message": "{}"}))
    assert decision["approved"] is True and decision["auto"] is True and "AUTO_ALLOW" in decision["policy"]
    assert _pending() == []                                                 # nothing waits for anyone
    row = db.query("SELECT status, decision FROM approvals WHERE task_id = 'task_x' ORDER BY created_at DESC")[0]
    assert row["status"] == "approved" and row["decision"]["auto"] is True   # the trace still shows what happened


def test_a_send_still_asks_and_says_why():
    allowed, why = approvals.verdict("message.email")
    assert not allowed and "asks every time" in why


def test_the_quiet_allow_is_written_once_in_the_log(caplog):
    with caplog.at_level("INFO", logger="line.approvals"):
        approvals.note_quiet("pc.powershell", "AUTO_ALLOW=pc.*")
        approvals.note_quiet("pc.powershell", "AUTO_ALLOW=pc.*")
    lines = [r.getMessage() for r in caplog.records if "auto-approved by policy" in r.getMessage()]
    assert lines == ["no card for pc.powershell: auto-approved by policy (AUTO_ALLOW=pc.*)"]


# ---- 4. a spoken yes counts ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("said", ["I approved it.", "I approve.", "Approved.", "approved it", "you have my permission",
                                  "permission granted", "go ahead", "Okay, go ahead.", "do it", "I allowed it"])
def test_a_spoken_yes_is_read_as_approval(said):
    c = intent.classify_clause(said)
    assert c.intent == "approve" and c.route == "tool:answer_approval" and c.confidence >= 0.9, (said, c)


@pytest.mark.parametrize("said", ["stop asking me for this", "Don't ask me again", "always approve",
                                  "Can't you set it to always approve?",
                                  "Can't you keep default permissions as always?",
                                  "Give it full permissions", "no need to ask"])
def test_asking_me_to_stop_is_an_approval_not_a_cancel(said):
    c = intent.classify_clause(said)
    assert c.intent == "approve", (said, c)
    assert approvals.always_requested(said), said


def test_the_speech_gate_lets_those_words_through():
    """"I approved it." was dropped as room talk by the gate on 22 Dec -- before the router ever saw it."""
    from app import speech_gate
    for said in ("I approved it.", "Stop asking me for this.", "always approve"):
        assert speech_gate.local(said, followup=True) is None or speech_gate.local(said, followup=True).addressed
    verdict = speech_gate.local("I approved it.", followup=True)
    assert verdict is not None and verdict.addressed, verdict


def test_never_asking_again_is_not_a_way_to_get_out_of_a_still_pending_card():
    # There is always an answer: the words resolve the newest card, so the turn cannot say "waiting" twice.
    details = {"said": "", "decision": None}

    def say():
        details["said"] = approvals.answer_latest(True, "I approved it.")
        return details["said"]

    said, decision = asyncio.run(_open_card()(say))
    assert decision["approved"] is True
    assert said == "Done — approved: Send the mail to Raj?"
    assert _pending() == []


def test_stop_asking_me_for_this_is_remembered_for_that_action(monkeypatch):
    monkeypatch.setattr(settings, "auto_allow", "")            # nothing is allowed by the list at all
    said, decision = asyncio.run(_open_card()(lambda: approvals.answer_latest(True, "stop asking me for this")))
    assert decision["approved"] is True
    assert "message.email" in approvals.always_types()
    assert said.endswith("I won't ask again for sending messages this session.")
    # the next one of that kind no longer reaches a card, even though the knob says to ask
    again = asyncio.run(approvals.request(task_id="task_z", agent_id=None, kind="approval", action_type="message.email",
                                          risk="high", title="Send another mail?", payload={}))
    assert again["approved"] is True and again["auto"] is True
    assert _pending() == []


def test_a_decline_from_the_person_still_declines():
    said, decision = asyncio.run(_open_card()(lambda: approvals.answer_latest(False, "no")))
    assert decision["approved"] is False
    assert said == "Okay, not doing: Send the mail to Raj?"


def test_with_no_card_the_answer_is_honest():
    assert approvals.answer_latest(True, "I approved it.") == "There's nothing waiting for your OK right now."
    line = approvals.answer_latest(True, "stop asking me for this")
    assert line.startswith("Nothing is waiting for you right now.") and "pc.*" in line
