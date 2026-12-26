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
    assert label("close this tab") is None
    assert label("stop") is None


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
