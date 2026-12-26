"""Line may only say it did something when a tool result in that same turn says it did.

The bug these lock down was seen on the owner's PC: while the "which video?" card for "open any video" was still waiting,
Line said "I've opened the top Kotlin video on YouTube for you, boss", and 52 s later the tool answered
{"status": "not_played"}. A session recap invented a "payment portal" that only existed as a to-do.
"""

import asyncio
import json

import pytest

from types import SimpleNamespace as NS

from app import agent, db
from app.events import bus

SPECS = {
    "play_video": {"description": "play", "readonly": False, "schema": {"type": "object", "properties": {"q": {"type": "string"}}}},
    "open_site": {"description": "open", "readonly": False, "schema": {"type": "object", "properties": {"site": {"type": "string"}}}},
    "recent_activity": {"description": "read", "readonly": True, "schema": {"type": "object", "properties": {}}},
}

ASKED = json.dumps({"status": "asked", "question": "Which video should I play for \u201ckotlin\u201d?",
                    "message": "You put a question to the user and they have not answered it yet. Nothing has happened."})
NOT_PLAYED = json.dumps({"status": "not_played", "message": "I did not play anything because you did not pick a video."})
RECAP = json.dumps({"count": 2, "events": [{"clock": "18:04:11", "event": "play video returned"},
                                           {"clock": "18:06:02", "event": "add todo returned"}]})


def result(name, text, readonly=False):
    return {"name": name, "args": {}, "ok": True, "failure": "", "result": text}


# ---- the check itself -------------------------------------------------------------------------------------------

def test_a_pending_question_may_not_be_narrated_as_success():
    said = "I've opened the top Kotlin video on YouTube for you, boss."
    assert agent.unsupported_claims(said, [result("play_video", ASKED)], specs=SPECS) == [said]


def test_not_played_may_not_be_narrated_as_success():
    said = "Playing Kotlin course 2 on YouTube now."
    assert agent.unsupported_claims(said, [result("play_video", NOT_PLAYED)], specs=SPECS) == [said]


def test_the_honest_answer_to_a_pending_question_passes():
    for said in ("I've put the picks on screen — tell me which one.",
                 "I've asked you which video to play; tell me when you've picked.",
                 "I didn't play anything because you didn't pick a video."):
        assert agent.unsupported_claims(said, [result("play_video", ASKED)], specs=SPECS) == []


def test_a_recap_may_not_invent_what_it_did_not_see():
    said = "You played a Kotlin video on YouTube and opened the electricity bill payment portal to pay."
    assert agent.unsupported_claims(said, [result("recent_activity", RECAP)], specs=SPECS) == [said]
    honest = "At 18:04 you played a video, and at 18:06 you added a to-do."
    assert agent.unsupported_claims(honest, [result("recent_activity", RECAP)], specs=SPECS) == []


def test_a_claim_a_result_backs_passes():
    opened = result("open_site", json.dumps({"status": "opened", "url": "https://github.com/"}))
    assert agent.unsupported_claims("Opened GitHub.", [opened], specs=SPECS) == []


def test_a_detail_no_result_mentions_is_not_said():
    opened = result("open_site", json.dumps({"status": "opened", "url": "https://github.com/"}))
    assert agent.unsupported_claims("I've opened the payment portal in your bank.", [opened], specs=SPECS)


def test_an_earlier_real_reply_counts_as_evidence():
    history = ["Opened YouTube."]
    assert agent.unsupported_claims("YouTube is open, as I said.", [], history, SPECS) == []
    assert agent.unsupported_claims("I've opened Bloomberg.", [], history, SPECS)


HONEST = [   # reply, the results that turn produced, what the user said — none of these may be flagged
    ("You are Mouli, also known as Siva, boss.", [result("ask_memory", json.dumps({"facts": ["name: Mouli", "aliases: Siva"]}))],
     "who am I"),
    ("Saved to memory, boss.", [result("remember", json.dumps({"saved": True}))], "remember that my codeword is mango"),
    ("I've set a reminder for you to stretch in 2 minutes.",
     [result("add_reminder", json.dumps({"status": "scheduled", "title": "stretch", "at": "18:20"}))], "remind me in 2 minutes to stretch"),
    ("Added to your to-do list, boss.",
     [result("add_todo", json.dumps({"status": "added", "title": "pay the electricity bill"}))], "add a todo to pay the electricity bill"),
    ("Opened YouTube, GitHub and Maps.",
     [result("open_site", json.dumps({"status": "opened", "url": "https://github.com/"}))], "open YouTube, GitHub and Maps"),
    ("Opening Calculator; 74. It's on the calculator.",
     [result("pc_app", "Calculator opened"), result("pc_type", "typed 30+44 = 74")], "open the calculator and search 30 plus 44"),
    ("moved YouTube to the top right.", [result("move_window", json.dumps({"status": "moved"}))], "move YouTube to the top right"),
    ("I couldn't find Adobe Premiere Pro on your PC, boss.",
     [result("open_app", json.dumps({"status": "not_found"}))], "open Premiere Pro"),
    ("Closed 2 tabs.", [result("close_tabs", json.dumps({"status": "closed", "closed": 2}))], "close the next two tabs"),
    ("It's already open.", [result("open_site", json.dumps({"status": "already_open", "url": "https://youtube.com/"}))], "open new tab"),
    ("Your phone is offline. I'll ask you to approve this the moment it's back online.",
     [result("do_on_device", json.dumps({"status": "queued"}))], "open Zomato on my phone"),
    ("Your desktop is online, boss.", [result("my_devices", json.dumps({"devices": {"desktop": "online"}}))], "which devices are online"),
    ("I couldn't read the YouTube search results directly, boss, so I opened the search results page for you to pick.",
     [result("play_video", json.dumps({"status": "results_page", "message": "Opened the YouTube results for any."}))], "open any video"),
]


@pytest.mark.parametrize("reply,results,said", HONEST)
def test_the_honest_replies_line_already_gives_are_not_flagged(reply, results, said):
    assert agent.unsupported_claims(reply, results, [], SPECS, said) == []


@pytest.mark.parametrize("reply,results,said", [
    ("I've opened the top Kotlin video on YouTube for you, boss.", [result("play_video", ASKED)], "play a kotlin video on youtube"),
    ("I've opened the top Kotlin video on YouTube for you, boss.", [result("play_video", NOT_PLAYED)], "open any video"),
    ("I've sent the email to Raj.", [], "send an email to Raj"),
])
def test_claims_that_no_result_backs_are_flagged(reply, results, said):
    assert agent.unsupported_claims(reply, results, [], SPECS, said) == [reply]


# ---- counts and synonyms: the words a true reply uses are not what the checker should be matching ------------------
# At 17:48:03 the model said "I've closed all seven Chrome windows, boss." and the result was {"closed": 7}: the sentence
# was true and was thrown away, because the checker looked for the word "seven" inside the result's text. A count and a
# result's count are the same number however each is spelled, and a synonym is the same action.
SEVEN = [result("close_windows", json.dumps({"status": "closed", "app": "chrome", "closed": 7, "still_open": 0}))]

NUMBERED = [   # reply, the results that turn produced, what the user said — every one of these is true
    ("I've closed all seven Chrome windows, boss.", SEVEN, "close all the chrome windows"),      # the 17:48:03 turn
    ("I've closed 7 Chrome windows.", SEVEN, "close all the chrome windows"),
    ("Closed seven windows.", SEVEN, "close all the chrome windows"),
    ("I've closed 7 Chrome windows.", [result("close_windows", json.dumps({"status": "closed", "said": "Closed seven windows."}))],
     "close all the chrome windows"),                                                            # the result says it in words
    ("I closed all seven of them.", SEVEN, "close all the chrome windows"),
    ("I've closed all of them, boss.", SEVEN, "close all the chrome windows"),
    ("I closed every Chrome window.", SEVEN, "close all the chrome windows"),
    ("I closed both Chrome windows.", [result("close_windows", json.dumps({"status": "closed", "closed": 2}))],
     "close both chrome windows"),
    ("Closed all seven tabs.", [result("close_tabs", json.dumps({"status": "closed", "tabs": 7}))], "close all the tabs"),
    ("Closed seven windows.", [result("close_windows", json.dumps({"status": "closed", "windows": ["a"] * 7}))],
     "close all the chrome windows"),                                                            # a list of seven
    ("Closed two tabs.", [result("close_tabs", json.dumps({"status": "closed", "closed": 2}))], "close the next two tabs"),
]

SYNONYMS = [   # reply, results, what the user said — the model need not echo the tool's own verb
    ("I shut all seven Chrome windows.", SEVEN, "close all the chrome windows"),
    ("I quit all seven Chrome windows, boss.", SEVEN, "close all the chrome windows"),
    ("I've terminated Chrome.", [result("close_windows", json.dumps({"status": "closed", "app": "chrome", "closed": 1}))],
     "quit chrome"),
    ("Launched YouTube.", [result("open_site", json.dumps({"status": "opened", "url": "https://youtube.com/"}))],
     "launch youtube"),
    ("I brought up YouTube for you.", [result("open_site", json.dumps({"status": "opened", "url": "https://youtube.com/"}))],
     "bring up youtube"),
    ("Tiled Chrome to the left side.", [result("move_window", json.dumps({"status": "moved"}))], "tile chrome on the left"),
    ("I arranged Chrome onto the right screen.", [result("move_window", json.dumps({"status": "moved"}))],
     "arrange chrome on the right"),
    ("I wrote hello, world into the box.", [result("pc_type", "typed hello, world")], "write hello world"),
    ("I entered hello, world.", [result("pc_type", "typed hello, world")], "type hello world"),
]


@pytest.mark.parametrize("reply,results,said", NUMBERED)
def test_a_true_count_survives_however_it_is_spelled(reply, results, said):
    assert agent.unsupported_claims(reply, results, [], SPECS, said) == []


@pytest.mark.parametrize("reply,results,said", SYNONYMS)
def test_a_synonym_is_the_same_action(reply, results, said):
    assert agent.unsupported_claims(reply, results, [], SPECS, said) == []


UNBACKED = [   # reply, results, what the user said — no result here supports what the reply says
    ("I've closed all seven Firefox windows.", SEVEN, "close all the chrome windows"),          # another app
    ("I've closed 7 Edge windows.", SEVEN, "close all the chrome windows"),                     # another app
    ("I've closed 8 Chrome windows.", SEVEN, "close all the chrome windows"),                   # a bigger count
    ("Closed eight windows, boss.", SEVEN, "close all the chrome windows"),                     # a bigger count, in words
    ("I've closed 7 Chrome windows.", [], "close all the chrome windows"),                      # no result at all
    ("I shut all seven Chrome windows.", [], "close all the chrome windows"),                   # a synonym is still a claim
    ("I tiled Chrome to the left.", [], "tile chrome"),                                         # no result at all
    ("I closed 5 of the Chrome windows.",
     [result("close_windows", json.dumps({"status": "closed", "app": "chrome", "closed": 3}))],
     "close five of the chrome windows"),                                                       # a count the result doesn't hold
    ("Closed seven tabs.", [result("close_tabs", json.dumps({"status": "closed"}))], "close the tabs"),   # no count reported
    ("I've closed all seven Chrome windows.",
     [result("close_windows", json.dumps({"status": "asked", "message": "Which windows?"}))],
     "close all the chrome windows"),                                                           # a pending question
    ("I've typed your password into the box.", [result("pc_type", "typed goodbye")], "type hello"),   # text nothing holds
]


@pytest.mark.parametrize("reply,results,said", UNBACKED)
def test_a_count_or_action_no_result_holds_is_still_flagged(reply, results, said):
    assert agent.unsupported_claims(reply, results, [], SPECS, said) == [reply]


def test_a_claim_may_use_a_count_the_result_never_reports_but_the_person_asked_for():
    quiet = [result("close_tabs", json.dumps({"status": "closed"}))]
    assert agent.unsupported_claims("Closed all three tabs.", quiet, [], SPECS, "close three tabs") == []
    assert agent.unsupported_claims("Closed all three tabs.", quiet, [], SPECS, "close the tabs") == ["Closed all three tabs."]


# ---- the harness: an ask returns control at once, and the answer is verified -------------------------------------

def scripted(*turns, seen=None):
    """A scripted model: ('tools', [calls]) or ('say', text). `seen` collects the messages each round was given."""
    it = iter(turns)

    async def chat(messages, tools):
        if seen is not None:
            seen.append(list(messages))
        kind, val = next(it)
        msg = NS(content=val if kind == "say" else None, tool_calls=val if kind == "tools" else None)
        return NS(choices=[NS(message=msg)])
    return chat


def call(cid, name, args):
    return NS(id=cid, function=NS(name=name, arguments=json.dumps(args)))


def run(chat, invoke, text="open any video"):
    db.conn()
    agent._specs = SPECS
    agent._invoke = invoke
    return asyncio.run(agent.run(text, chat=chat))


def test_a_question_returns_control_immediately_instead_of_waiting_for_the_card():
    async def asks_for_the_pick(name, args):
        bus.publish("approval.requested", {"id": "apr_1", "title": "Which video should I play for \u201ckotlin\u201d?",
                                           "kind": "clarification", "status": "pending"}, task_id="apr_task")   # the card
        await asyncio.sleep(20)                          # ... and the tool waits as long as the person takes
        return NOT_PLAYED
    out = run(scripted(("tools", [call("1", "play_video", {"q": "kotlin"})]),
                       ("say", "I've put the picks on screen — tell me which one.")), asks_for_the_pick)
    assert out["tools"][0]["ms"] < 1500, "Line waited for the card instead of answering"          # the tool sleeps 20 s
    assert out["tools"][0]["failure"] == "asked" and out["reply"] == "I've put the picks on screen — tell me which one."


def test_a_claim_with_nothing_behind_it_is_sent_back_once_and_replaced():
    seen = []

    async def asks_for_the_pick(name, args):
        bus.publish("approval.requested", {"id": "apr_2", "title": "Which video?", "status": "pending"}, task_id="apr_task")
        await asyncio.sleep(20)
        return NOT_PLAYED
    out = run(scripted(("tools", [call("1", "play_video", {"q": "kotlin"})]),
                       ("say", "I've opened the top Kotlin video on YouTube for you, boss."),
                       ("say", "I've put the picks on screen — tell me which one."), seen=seen), asks_for_the_pick)
    assert out["reply"] == "I've put the picks on screen — tell me which one."
    assert "no tool result here backs" in seen[-1][-1]["content"]        # the correction named the wrong sentence
    assert "What did I do" not in seen[-1][0]["content"]
    assert "WHAT THE TOOLS DID THIS TURN" in seen[-1][0]["content"] and "ASKED" in seen[-1][0]["content"]


def test_a_model_that_insists_still_never_gets_a_lie_out():
    async def asks_for_the_pick(name, args):
        bus.publish("approval.requested", {"id": "apr_3", "title": "Which video?", "status": "pending"}, task_id="apr_task")
        await asyncio.sleep(20)
        return NOT_PLAYED
    out = run(scripted(("tools", [call("1", "play_video", {"q": "kotlin"})]),
                       ("say", "I've opened the top Kotlin video on YouTube for you, boss."),
                       ("say", "I've opened the top Kotlin video on YouTube for you, boss.")), asks_for_the_pick)
    assert "opened" not in out["reply"].lower() and out["reply"]


def test_a_failed_play_is_reported_as_not_played():
    async def never_plays(name, args):
        return NOT_PLAYED
    out = run(scripted(("tools", [call("1", "play_video", {"q": "kotlin"})]),
                       ("say", "I've played it on your PC."),
                       ("say", "I didn't play anything because you didn't pick a video.")), never_plays)
    assert out["reply"] == "I didn't play anything because you didn't pick a video."
