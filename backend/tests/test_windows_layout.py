"""Exact window grids for 'open 4 browsers' and 'side by side'."""
import asyncio

from app import windows_layout


def test_grid_shapes():
    assert windows_layout.grid(1) == (1, 1)
    assert windows_layout.grid(2) == (2, 1)
    assert windows_layout.grid(3) == (2, 2)
    assert windows_layout.grid(4) == (2, 2)
    assert windows_layout.grid(6) == (3, 2)
    assert windows_layout.grid(9) == (3, 3)


def test_tools_are_listed_for_the_pc_only():
    from app import devices
    from app.mcp_tools import mcp
    specs = {t.name for t in asyncio.run(mcp.list_tools())}
    assert "open_windows_side_by_side" in specs and "arrange_windows" in specs
    assert "close_tabs" in specs and "close_windows" in specs
    assert {"open_windows_side_by_side", "arrange_windows", "close_tabs", "close_windows"} <= devices.PC_TOOLS


def test_browser_names_map_to_process_images():
    assert windows_layout.exe_name("chrome") == "chrome.exe"
    assert windows_layout.exe_name("Google Chrome") == "chrome.exe"
    assert windows_layout.exe_name("edge") == "msedge.exe"
    assert windows_layout.exe_name("brave") == "brave.exe"
    assert windows_layout.exe_name("firefox.exe") == "firefox.exe"


def test_tile_intent_fast_path():
    from app.tile_intent import parse
    assert parse("open 4 browsers") == {"count": 4, "urls": [], "browser": ""}
    assert parse("open four brave windows")["browser"] == "brave"
    assert parse("open youtube, gmail, maps and github side by side")["count"] == 4
    assert parse("split my screen into 4")["count"] == 4
    assert parse("open 3 browsers on my phone") is None
    assert parse("open youtube") is None
    assert parse("open 4 browsers with my favourite stuff") is None


def test_open_app_parse_and_match(monkeypatch):
    from app import app_launch as a
    monkeypatch.setattr(a, "_apps", [{"name": "Adobe Premiere Pro 2023", "id": "x\\Premiere.exe"},
                                     {"name": "Camera", "id": "Microsoft.WindowsCamera!App"},
                                     {"name": "Calendar", "id": "cal!App"}, {"name": "Uninstall Premiere", "id": "u"}])
    monkeypatch.setattr(a, "_loaded_at", 9e18)
    assert a.parse("open premiere pro") == "premiere pro"
    assert a.find("premiere pro")["name"] == "Adobe Premiere Pro 2023"
    assert a.find("premiere")["name"] == "Adobe Premiere Pro 2023"
    assert a.find("webcam")["name"] == "Camera"
    assert a.parse("open youtube") is None and a.parse("open 4 browsers") is None
    assert a.parse("open zomato on my phone") is None
    assert a.find("photoshop") is None


def test_corners_and_calculator_parsing():
    from app.tile_intent import corners, parse
    from app import app_launch as a
    req = parse("open 4 browsers. On the top left browser open youtube, top right open gmail, "
                "left bottom corner open github and bottom right search for skydive")
    assert req["urls"] == ["https://www.youtube.com/", "https://mail.google.com/", "https://github.com/PHANTOMTONYT/line", "skydive"]
    assert corners("in the bottom right browser search kotlin tutorial") == {3: "kotlin tutorial"}
    assert a.math_expr("30 plus 44") == "30+44" and a._value("30+44") == "74"
    assert a.math_expr("12 times 8") == "12*8" and a.math_expr("kotlin videos") is None
    assert a._CALC_OPEN.match("open calculator and search 30 plus 44")
