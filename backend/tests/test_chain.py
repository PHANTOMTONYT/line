from app import chain


def test_split_and_wake():
    t = "Hey Line, open YouTube, GitHub and Maps, open the calculator and search 30 plus 44, and open Zomato on my phone"
    assert chain.split(t) == ["open YouTube", "open GitHub", "open Maps", "open the calculator", "search 30 plus 44", "open Zomato on my phone"]
    assert chain.split("open youtube and gmail") == ["open youtube", "open gmail"]
    assert chain.strip_wake("hey line open maps") == "open maps"


def test_classify():
    assert chain.classify("open YouTube, GitHub and Maps")["kind"] == "web"
    assert len(chain.classify("open YouTube, GitHub and Maps")["urls"]) == 3
    assert chain.classify("open maps")["urls"] == ["https://maps.google.com/"]
    p = chain.classify("open Zomato on my phone")
    assert p["kind"] == "phone" and p["app"].lower() == "zomato"
    q = chain.classify("play lofi on youtube on my phone")
    assert q["kind"] == "phone" and q["play"] and q["search"] == "lofi"
    assert chain.classify("search pizza on maps")["urls"][0].endswith("pizza")
    assert chain.classify("search 30 plus 44")["kind"] == "app"
    assert chain.classify("dance wildly")["kind"] == "unknown"


def test_move_and_regions():
    from app import windows_layout as wl
    assert wl.region_of("the right top corner") == "top right"
    assert wl.region_of("left side") == "left" and wl.region_of("bottom left") == "bottom left"
    m = chain.classify("move YouTube to the right top")
    assert m["kind"] == "move" and m["region"] == "top right" and m["name"].lower() == "youtube"
    assert chain.is_move("Hey Line, put gmail in the bottom left corner")


def test_open_list_splits_into_sites_and_apps():
    assert chain.split("open YouTube, GitHub, Maps and the calculator") == ["open YouTube", "open GitHub", "open Maps", "open the calculator"]


def test_tabs_any_names_any_count_and_corners():
    from app import chain
    two = chain.split("Hey Line, open 2 tabs. In the first tab open Google Maps and search the distance from Hyderabad to Chennai. "
                      "In the second tab open a YouTube video of MrBeast on the top right.")
    assert two[:2] == ["directions from Hyderabad to Chennai", "search MrBeast on youtube"]
    assert two[2] == "move MrBeast to the top right"
    assert chain.split("hey line, open YouTube on the top left and Google Maps on the top right") == [
        "open YouTube", "open Google Maps", "move YouTube to the top left", "move Google Maps to the top right"]


def test_reuse_title_hints():
    from app import windows_layout as w
    assert w._title_hints("https://www.youtube.com/results?search_query=Fireship") == ["fireship", "youtube"]
    assert w._title_hints("https://github.com/PHANTOMTONYT/line") == ["phantomtonyt/line", "github"]
    assert w._title_hints("https://www.google.com/maps/dir/Bangalore/Faridkot") == ["bangalore", "google maps"]


def test_calculator_sum_anywhere():
    from app.app_launch import calc_expr
    assert calc_expr("use the calculator on screen to do 34 into 45") == "34*45"
    assert calc_expr("Hey Line, open calculator and multiply 23 by 7") == "23*7"
    assert calc_expr("subtract 18 from 56 on the calculator") == "56-18"
    assert calc_expr("open the calculator") is None


def test_calculator_spoken_numbers():
    from app.app_launch import calc_expr
    assert calc_expr("open calculator and search thirty five into forty For into the calculator") == "35*44"
    assert calc_expr("open the calculator and add two hundred and fifty and seventy five") == "250+75"
    assert calc_expr("fifty six minus eighteen in calculator") == "56-18"


def test_search_phrasing_is_not_part_of_the_query():
    """21 Dec: "search the web for line agent harness" opened q=the+web+for+line+agent+harness."""
    assert chain.search_parts("search the web for line agent harness") == ("line agent harness", "", True)
    assert chain.search_parts("look up line agent harness") == ("line agent harness", "", False)
    assert chain.search_parts("google line agent harness") == ("line agent harness", "", False)
    assert chain.search_parts("search for line agent harness on the web") == ("line agent harness", "", True)
    assert chain.search_parts("find line agent harness online") == ("line agent harness", "", True)
    assert chain.search_parts("search online for kotlin coroutines") == ("kotlin coroutines", "", True)
    assert chain.search_parts("search pizza on maps") == ("pizza", "maps", False)
    for said in ("search the web for line agent harness", "look up line agent harness", "google line agent harness",
                 "search for line agent harness on the web", "find line agent harness online"):
        urls = chain.classify(said)["urls"]
        assert urls == ["https://www.google.com/search?q=line+agent+harness"], said
        assert "the+web+for" not in urls[0] and "online" not in urls[0]


def test_a_connected_search_key_answers_with_the_tool_instead_of_opening_google(monkeypatch):
    import asyncio

    from app import intent, webintel

    monkeypatch.setattr(webintel, "configured", lambda: False)
    monkeypatch.setattr(chain.sys, "platform", "win32")
    without_key = asyncio.run(chain.try_handle("search the web for line agent harness", "desktop"))
    assert without_key and "Opened line agent harness on Google" in without_key

    monkeypatch.setattr(webintel, "configured", lambda: True)
    assert asyncio.run(chain.try_handle("search the web for line agent harness", "desktop")) is None   # the router's turn
    clause = intent.classify_clause("search the web for line agent harness", "desktop")
    assert (clause.intent, clause.route, clause.confidence) == ("web_search", "tool:search_web", 0.92)
    assert clause.slots["query"] == "line agent harness"
