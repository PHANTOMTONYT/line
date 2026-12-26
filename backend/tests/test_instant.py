from app import instant


def label(t):
    m = instant.match(t)
    return m[0] if m else None


def test_instant_commands_match_whole_sentences():
    assert label("scroll down") == "Scrolling down"
    assert label("Hey Line, scroll down a bit.") == "Scrolling a little"
    assert label("please go back") == "Going back"
    assert label("next tab") == "Next tab"
    assert label("zoom in") == "Zooming in"
    assert label("pause the video") == "Play / pause"


def test_longer_requests_fall_through_to_the_agent():
    assert label("scroll a bit and open the first video") is None
    assert label("open youtube") is None
    assert label("close the tabs i don't need") is None


def test_stop_is_answered_from_what_is_actually_running():
    """22 Dec: "Okay stop." reached the model, which answered "Stopped, boss." with nothing running."""
    assert label("stop") == "Stopping"
    assert label("Okay stop.") == "Stopping"
    assert instant.match("stop")[1] == ("stop", None)
    assert label("stop the video now") is None          # a video, not a task: the pause rule does not cover "stop"


def test_close_commands_act_on_the_window_in_front():
    assert label("close this tab") == "Closing this tab"
    assert label("Close the tab.") == "Closing this tab"
    assert label("close all tabs") == "Closing all tabs"
    assert label("close every tab") == "Closing all tabs"
    assert label("Close all the 4 Chrome tabs.") == "Closing all tabs"
    assert label("close all the edge tabs") == "Closing all tabs"
    assert label("close chrome") == "Closing Chrome"
    assert label("close all chrome windows") == "Closing Chrome"
    assert label("close microsoft edge") == "Closing Edge"
    assert label("close this window") == "Closing the window"
    assert instant.match("close all tabs")[1] == ("close_tabs", 0)
    assert instant.match("close this tab")[1] == ("close_tabs", 1)
    assert instant.match("close chrome")[1] == ("close_app", "chrome.exe")
    assert instant.match("close this window")[1] == ("close_window", None)


def test_closing_phrases_never_route_to_opening_the_browser():
    from app import intent
    for said in ("Close all the 4 Chrome tabs.", "close chrome", "close all the chrome windows", "close this window"):
        assert intent.classify_clause(said).route != "tool:open_on_laptop", said


def test_more_repeats_only_after_a_recent_command():
    instant._last.update(action=None, at=0.0, label="")
    assert label("a little more") is None
    instant._last.update(action=("wheel", -3), at=__import__("time").monotonic(), label="Scrolling a little")
    assert label("a little more") == "Scrolling a little"


def test_screen_requests_are_told_apart_from_launching_things():
    on = instant.screen_request
    assert on("click this video")
    assert on("Hey Line, open Fireship channel.")
    assert on("open the rust in 100 seconds video")
    assert on("play the second one")
    assert on("click on subscribe")
    assert not on("open YouTube")
    assert not on("open calculator")
    assert not on("open YouTube and GitHub")
    assert not on("search Fireship on YouTube")
    assert not on("open 3 tabs. In the first tab GitHub")
    assert not on("open Google Maps on the top right")


def test_named_video_type_into_and_open_file_shapes():
    assert instant._NAMED_VIDEO.match(instant._norm("play the rust in 100 seconds video by Fireship")).groups() == ("rust in 100 seconds", "fireship")
    m = instant._TYPE_INTO.match(instant._norm("type hello from Line in Notepad"))
    assert m and m.group(2) == "notepad"
    assert instant._OPEN_FILE.match(instant._norm("open my line demo notes file")).group(1) == "line demo notes"


def test_compound_sentences_are_spotted():
    from app import multi
    assert multi.looks_compound("open YouTube and GitHub, then do 35 times 44 on the calculator")
    assert not multi.looks_compound("open YouTube")
    assert not multi.looks_compound("scroll down a bit")
