"""Reading the vision model's answer off the 0-1000 grid, not as image pixels.

Google's OpenAI-compatible endpoint answers points on a 1000x1000 grid whatever image size it is given: a marker at
(200, 150) of an 1100x652 image came back as (182, 230) on every try. Read as pixels, every click landed about a fifth
of the screen too low, which is why "click on the second video" opened nothing.
"""
from app import screen_click


def test_a_grid_answer_becomes_pixels_of_the_image_it_was_shown():
    assert screen_click._pixels({"x": 500, "y": 500}, 1100, 652) == (550, 326)
    assert screen_click._pixels({"x": 0, "y": 0}, 1936, 1148) == (0, 0)
    assert screen_click._pixels({"x": 1000, "y": 1000}, 560, 400) == (560, 400)


def test_the_measured_gemini_answer_lands_on_the_marker():
    """The real numbers from the probe: a marker at (200, 150) answered as (182, 231)."""
    assert screen_click._pixels({"x": 182, "y": 231}, 1100, 652) == (200, 151)


def test_no_point_is_no_point():
    assert screen_click._pixels({"x": None}, 100, 100) is None
    assert screen_click._pixels({}, 100, 100) is None
    assert screen_click._pixels({"x": True, "y": 5}, 100, 100) is None


class _Busy(Exception):
    """What the OpenAI SDK raises for a 503: it carries the status code."""
    status_code = 503


class _Model:
    """A provider whose fast model fails the way Google's does when it is busy."""

    name = "compat"
    _fast = "fast-model"
    _smart = "smart-model"

    def __init__(self):
        self.calls: list[dict] = []
        self.chat = type("C", (), {"completions": type("D", (), {"create": self._create})()})()

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs["model"] == self._fast:
            raise _Busy("Error code: 503")
        return type("R", (), {"choices": [type("X", (), {"message": type("M", (), {"content": '{"x": 500, "y": 500}'})()})()]})()

    def _get(self):
        return self

    def no_think(self):
        return None


def test_a_busy_model_is_replaced_by_the_smart_one():
    import asyncio
    p = _Model()
    p._smart = "smart-model"
    p.calls.clear()

    async def run():
        return await screen_click._ask(p, "where?", "AAAA")
    resp = asyncio.run(run())
    assert [c["model"] for c in p.calls] == ["fast-model", "smart-model"]
    assert resp is not None


def test_every_attempt_has_its_own_short_budget():
    import asyncio
    p = _Model()
    p.calls.clear()
    asyncio.run(screen_click._ask(p, "where?", "AAAA"))
    assert all(c["timeout"] <= 20 for c in p.calls)
