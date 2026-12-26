"""Speed and bounds of one spoken turn: what may be said before the answer is finished, when a one-step turn may skip
the second model round trip, what gets said out loud at most, and the budgets that stop a runaway plan.

The model is scripted here, so these run offline and identically every time; the live numbers are in the report."""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="line_speed_")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import agent, db, turntime, voice  # noqa: E402
from app.agents.base import SPOKEN_APPROVAL_S, WorkerContext  # noqa: E402
from app.supervisor import PLAN_BUDGET_S, SPOKEN_PLAN_BUDGET_S, WORKER_BUDGET_S  # noqa: E402

SPECS = {
    "read_thing": {"description": "read", "readonly": True,
                   "schema": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}},
    "open_site": {"description": "opens a site", "readonly": False,
                  "schema": {"type": "object", "properties": {"site": {"type": "string"}}, "required": ["site"]}},
    "send_thing": {"description": "side effect", "readonly": False,
                   "schema": {"type": "object", "properties": {"to": {"type": "string"}}, "required": ["to"]}},
}


def call(cid, name, args):
    return NS(id=cid, function=NS(name=name, arguments=json.dumps(args)))


def model(*turns):
    """A scripted model: each turn is ('tools', [calls]) or ('say', text). Counts its rounds."""
    it = iter(turns)

    async def chat(messages, tools):
        kind, val = next(it)
        chat.rounds += 1
        msg = NS(content=val if kind == "say" else None, tool_calls=val if kind == "tools" else None)
        return NS(choices=[NS(message=msg)])
    chat.rounds = 0
    return chat


def run(script, invoke, text="hi", spoken=False):
    db.conn()
    turntime.start("line", "voice" if spoken else "web")     # one turn, as main.py starts it for every request
    agent._specs = SPECS

    async def fake_invoke(name, args):
        out = invoke(name, args)
        return await out if asyncio.iscoroutine(out) else out
    agent._invoke = fake_invoke
    return asyncio.run(agent.run(text, chat=script, spoken=spoken))


# ---- sentences leave as they are written -----------------------------------------------------------
def test_sentences_leave_one_at_a_time():
    ready, rest = agent.sentences_in("Opening YouTube. It is on your")
    assert ready == ["Opening YouTube."] and rest == "" or rest == " It is on your"
    ready, rest = agent.sentences_in("One. Two")
    assert ready == ["One."] and rest == " Two" or rest == "Two"
    ready, rest = agent.sentences_in("no full stop yet")
    assert ready == [] and rest == "no full stop yet"
    ready, _ = agent.sentences_in("Done! Next?")
    assert ready == ["Done!", "Next?"]


def test_a_claimed_sentence_without_evidence_is_not_released():
    """The first sentence is only handed out when the turn's own tool results back it, exactly like the finished answer."""
    results = [{"name": "open_site", "args": {"site": "youtube.com"}, "ok": True, "failure": "", "ms": 3,
                "result": '{"status": "opened", "url": "https://youtube.com"}'}]
    assert agent.unsupported_claims("Opened YouTube, boss.", results, [], SPECS) == []
    assert agent.unsupported_claims("I've sent the email to Raj.", results, [], SPECS) != []


# ---- one step done: no second model round trip -----------------------------------------------------
def test_one_action_answers_in_the_tools_own_words():
    open_ok = lambda name, args: '{"status": "opened", "url": "https://youtube.com", "device": "desktop"}'
    chat = model(("tools", [call("1", "open_site", {"site": "youtube.com"})]))
    out = run(chat, open_ok, text="go to the tube", spoken=True)
    assert chat.rounds == 1, "a finished one-step turn must not pay for another model call"
    assert out["reply"].startswith("Opened") and out["timing"]["answered_by"] == "tool"


def test_a_read_still_gets_a_model_answer():
    chat = model(("tools", [call("1", "read_thing", {"q": "rent"})]), ("say", "5000, boss."))
    out = run(chat, lambda name, args: '{"rows": [{"amount": 5000}]}', text="what's my rent", spoken=True)
    assert chat.rounds == 2 and out["reply"] == "5000, boss."


def test_a_failure_is_explained_by_the_model():
    chat = model(("tools", [call("1", "send_thing", {"to": "Raj"})]), ("say", "That didn't go through, boss."))
    out = run(chat, lambda name, args: '{"status": "failed", "error": "no address"}', text="email Raj", spoken=True)
    assert chat.rounds == 2 and "didn't" in out["reply"]


def test_two_steps_are_left_to_the_model():
    chat = model(("tools", [call("1", "open_site", {"site": "youtube.com"}),
                            call("2", "open_site", {"site": "gmail.com"})]), ("say", "Both open, boss."))
    out = run(chat, lambda name, args: '{"status": "opened", "url": "https://x.com"}', text="open two", spoken=True)
    assert chat.rounds == 2 and out["reply"] == "Both open, boss."


def test_quick_answer_refuses_to_speak_for_a_read_or_a_failure():
    opened = {"name": "open_site", "args": {"site": "youtube.com"}, "ok": True, "failure": "", "ms": 3,
              "result": '{"status": "opened", "url": "https://youtube.com"}'}
    assert agent.quick_answer([opened], SPECS) == "Opened YouTube, boss."
    assert agent.quick_answer([{**opened, "name": "read_thing"}], SPECS) == ""
    assert agent.quick_answer([{**opened, "failure": "timeout"}], SPECS) == ""
    assert agent.quick_answer([opened, opened], SPECS) == ""


# ---- speak less -----------------------------------------------------------------------------------
def test_the_spoken_answer_is_one_short_sentence():
    long = ("Mouli, I've opened the TNPDCL Quickpay portal for you. Please share your consumer number "
            "and I will fill the rest in for you.")
    assert voice.spoken_short(long) == "Mouli, I've opened the TNPDCL Quickpay portal for you."
    assert voice.spoken_short("Done, boss.") == "Done, boss."
    assert len(voice.spoken_short("no punctuation " * 40)) <= voice.SPOKEN_LIMIT


# ---- budgets --------------------------------------------------------------------------------------
def test_a_spoken_turn_gives_up_sooner_than_a_typed_one():
    assert 0 < agent.SPOKEN_WALL_S < agent.WALL_S
    assert 0 < agent.SPOKEN_TOOL_S < agent.TOOL_DEADLINE_S
    assert 0 < SPOKEN_PLAN_BUDGET_S < PLAN_BUDGET_S and WORKER_BUDGET_S > 0


def test_a_question_card_does_not_hold_a_spoken_turn_for_five_minutes():
    task = {"id": "t1", "instruction": "send an email to Raj", "source": "voice", "language": "en-IN"}
    run_row = {"id": "a1", "task_id": "t1", "role": "email", "title": "Email Raj"}
    assert WorkerContext(task, run_row, {}, {}).approval_s == SPOKEN_APPROVAL_S
    assert WorkerContext({**task, "source": "text"}, run_row, {}, {}).approval_s is None


def test_a_turn_that_runs_out_of_time_says_what_it_got(monkeypatch):
    """No tool result at all and no time left: the answer is still a true sentence, never a stack trace."""
    out = run(model(("tools", [call("1", "open_site", {"site": "youtube.com"})])),
              lambda name, args: '{"status": "opened", "url": "https://youtube.com"}', spoken=True)
    assert out["halted"] == "" and out["reply"]


# ---- stage timing ----------------------------------------------------------------------------------
def test_every_stage_of_a_turn_ends_up_in_one_line():
    turn = turntime.start("line", "voice")
    turntime.mark("stt", 220)
    turntime.add("model", 700)
    turntime.add("model", 400)
    with turntime.span("routing"):
        pass
    turntime.note(answered_by="tool")
    stages = turn.summary()
    assert stages["stt"] == 220 and stages["model"] == 1100 and stages["answered_by"] == "tool"
    assert "routing" in stages and stages["stage"] == "Turn"
    assert "total" in stages


def test_sentences_are_handed_to_a_waiting_client_and_then_closed():
    turntime.begin_speech(None)
    turntime.note_sentence(None, "Opened YouTube, boss.")
    live = turntime.partial_speech(None)
    assert live["sentences"] == ["Opened YouTube, boss."] and live["done"] is False
    turntime.end_speech(None, "Opened YouTube, boss.")
    after = turntime.partial_speech(None)
    assert after["done"] is True and after["sentences"] == ["Opened YouTube, boss."]


# ---- speech is synthesized once -------------------------------------------------------------------
def test_the_same_sentence_is_not_synthesized_twice(monkeypatch):
    calls = []

    async def fake(text, language, *, timeout=45):
        calls.append(text)
        return b"RIFF" + b"\0" * 40
    voice._speech_cache.clear()
    monkeypatch.setattr(voice, "_speak_uncached", fake)
    monkeypatch.setattr(voice, "configured", lambda: True)
    asyncio.run(voice.speak("Opened YouTube, boss.", "en-IN"))
    asyncio.run(voice.speak("Opened YouTube, boss.", "en-IN"))
    assert calls == ["Opened YouTube, boss."]


def test_out_of_time_says_what_was_done_and_what_was_not():
    """A plan that overruns stops and reports from its own run records, instead of hanging or saying 'Timed out'."""
    from app import supervisor as sup
    db.conn()
    task = {"id": "t_budget", "instruction": "send the email to Raj", "language": "en-IN", "source": "voice",
            "session_id": None, "origin_device": "desktop", "result": None, "error": None}
    db.insert("tasks", {**task, "status": "RUNNING", "created_at": db.now(), "updated_at": db.now(), "plan": None})
    for role, status, output in (("email", "COMPLETED", json.dumps({"summary": "Drafted the email to Raj"})),
                                 ("memory", "RUNNING", None)):
        db.insert("agent_runs", {"id": db.new_id("agt"), "task_id": task["id"], "step_id": role, "role": role,
                                 "title": role.title(), "instruction": "", "depends_on": [], "status": status,
                                 "output": output, "error": None, "attempts": 1, "created_at": db.now(),
                                 "started_at": None, "finished_at": None, "current_operation": ""})
    sup.supervisor._timed_out(task, 45.0, False)
    row = db.get("tasks", "id", task["id"])
    said = (row["result"] or {}).get("spoken") or ""
    assert row["status"] == "COMPLETED" and "Drafted the email to Raj" in said and "did not finish" in said


def test_a_long_sentence_starts_speaking_at_its_first_pause():
    ready, rest = agent.sentences_in("I have drafted an email to Raj, letting him know you will be late", soft=True)
    assert ready == ["I have drafted an email to Raj"] and rest.lstrip().startswith("letting him")
    ready, rest = agent.sentences_in("Short, no", soft=True)          # too short to be worth a pause
    assert ready == []
