"""Groww: reads are free, every order needs the user's Yes (enforced in code). Web intelligence: Tavily with a safe fallback."""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="line_groww_")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from app import approvals, db, groww, webintel  # noqa: E402
from app.config import settings  # noqa: E402
from app.events import bus  # noqa: E402


class FakeGroww:
    def __init__(self):
        self.calls = []

    def get_ltp(self, exchange_trading_symbols, segment, timeout=None):
        self.calls.append(("get_ltp", exchange_trading_symbols))
        return {k: 100.0 for k in exchange_trading_symbols}

    def get_holdings_for_user(self, timeout=None):
        return {"holdings": [{"trading_symbol": "TCS", "quantity": 2, "average_price": 90.0}]}

    def get_available_margin_details(self, timeout=None):
        return {"clear_cash": 5000.0, "net_margin_used": 0.0, "available_balance": 5000.0}

    def get_order_list(self, page=0, page_size=25, segment=None, timeout=None):
        return {"order_list": [{"groww_order_id": "GMK123456", "trading_symbol": "TCS", "transaction_type": "BUY", "quantity": 1}]}

    def place_order(self, **kw):
        self.calls.append(("place_order", kw))
        return {"groww_order_id": "GMK999", "order_status": "OPEN"}

    def cancel_order(self, groww_order_id, segment, timeout=None):
        self.calls.append(("cancel_order", groww_order_id))
        return {"order_status": "CANCELLATION_REQUESTED"}


@pytest.fixture
def fake(monkeypatch):
    db.conn()
    f = FakeGroww()
    monkeypatch.setattr(settings, "groww_api_key", "k")
    monkeypatch.setattr(settings, "groww_api_secret", "s")
    monkeypatch.setattr(settings, "groww_orders_enabled", True)
    monkeypatch.setattr(settings, "groww_max_order_value", 25000.0)
    monkeypatch.setitem(groww._state, "api", f)
    return f


def run_with_answer(coro_fn, answer):
    """Run a coroutine while a 'user' answers every approval request: True = Yes, False = No, None = silence."""
    async def go():
        q = bus.subscribe("*")
        seen = []

        async def user():
            while True:
                ev = await q.get()
                if ev["type"] == "approval.requested":
                    seen.append(ev["data"])
                    if answer is not None:
                        approvals.decide(ev["data"]["id"], answer)
        t = asyncio.create_task(user())
        try:
            return await coro_fn(), seen
        finally:
            t.cancel()
            bus.unsubscribe(q)
    return asyncio.run(go())


def test_reads_never_ask(fake):
    out, asked = run_with_answer(lambda: groww.portfolio(), True)
    assert asked == [] and out["holdings"][0]["pnl"] == 20.0 and out["totals"]["invested"] == 180.0
    assert out["available_cash"]["available_balance"] == 5000.0
    prices, asked = run_with_answer(lambda: groww.prices(["reliance", "NSE_TCS"]), True)
    assert asked == [] and set(prices) == {"NSE_RELIANCE", "NSE_TCS"}


def test_order_runs_only_after_yes_and_exactly_as_shown(fake):
    res, asked = run_with_answer(lambda: groww.place_order("tcs", 3, "buy", "MARKET"), True)
    assert len(asked) == 1 and asked[0]["action_type"] == "trade.groww.place_order" and asked[0]["risk"] == "high"
    assert "BUY 3 × TCS" in asked[0]["title"].upper().replace("BUY", "BUY") or "Buy 3" in asked[0]["title"]
    assert "₹300.00" in asked[0]["payload"]["message"]                        # the value the user is approving
    placed = [c for c in fake.calls if c[0] == "place_order"]
    assert len(placed) == 1 and res["status"] == "placed" and res["order_id"] == "GMK999"
    kw = placed[0][1]
    assert (kw["trading_symbol"], kw["quantity"], kw["transaction_type"], kw["order_type"]) == ("TCS", 3, "BUY", "MARKET")


def test_no_or_silence_cancels_and_places_nothing(fake, monkeypatch):
    res, asked = run_with_answer(lambda: groww.place_order("TCS", 3, "BUY"), False)
    assert res["status"] == "cancelled" and not [c for c in fake.calls if c[0] == "place_order"]
    monkeypatch.setattr(groww, "APPROVAL_WAIT_S", 0.2)                          # nobody answers
    res, asked = run_with_answer(lambda: groww.place_order("TCS", 3, "BUY"), None)
    assert res["status"] == "cancelled" and len(asked) == 1 and not [c for c in fake.calls if c[0] == "place_order"]


def test_limits_and_validation_stop_orders_before_asking(fake):
    for args, status in [(("TCS", 300, "BUY"), "blocked"),                      # ₹30,000 > ₹25,000 cap
                         (("TCS", 0, "BUY"), "invalid"), (("TCS", 1, "HOLD"), "invalid"),
                         (("TC S;DROP", 1, "BUY"), "invalid"), (("TCS", 1, "BUY", "LIMIT", 0.0), "invalid")]:
        res, asked = run_with_answer(lambda a=args: groww.place_order(*a), True)
        assert res["status"] == status and asked == [], (args, res)
    assert not [c for c in fake.calls if c[0] == "place_order"]


def test_master_switch_blocks_orders_but_not_reads(fake, monkeypatch):
    monkeypatch.setattr(settings, "groww_orders_enabled", False)
    res, asked = run_with_answer(lambda: groww.place_order("TCS", 1, "BUY"), True)
    assert res["status"] == "blocked" and asked == []
    assert asyncio.run(groww.prices(["TCS"]))


def test_cancel_order_is_gated_too(fake):
    res, asked = run_with_answer(lambda: groww.cancel_order("GMK123456"), False)
    assert res["status"] == "cancelled" and len(asked) == 1 and not [c for c in fake.calls if c[0] == "cancel_order"]
    res, asked = run_with_answer(lambda: groww.cancel_order("GMK123456"), True)
    assert res["status"] == "cancel_sent" and [c for c in fake.calls if c[0] == "cancel_order"] == [("cancel_order", "GMK123456")]


def test_credentials_never_appear_in_errors(monkeypatch):
    monkeypatch.setattr(settings, "groww_api_key", "SUPERSECRETKEY")
    assert "SUPERSECRETKEY" not in groww._scrub("token failed for SUPERSECRETKEY here")


# ---- web intelligence --------------------------------------------------------------------------------------------
def test_page_reader_refuses_internal_addresses():
    for bad in ["http://127.0.0.1:8080/api/v1/tasks", "http://localhost/x", "http://192.168.1.1/", "file:///etc/passwd",
                "http://169.254.169.254/latest/meta-data", "ftp://example.com/x"]:
        with pytest.raises(ValueError):
            webintel.safe_url(bad)


def test_news_uses_tavily_news_mode_with_recency(monkeypatch):
    monkeypatch.setattr(settings, "tavily_api_key", "tvly-test")
    sent = {}

    class R:
        status_code = 200
        text = ""

        def json(self):
            return {"answer": "RBI held rates.", "results": [{"title": "RBI holds", "url": "https://www.example.com/a",
                                                               "content": "x " * 400, "published_date": "2026-11-21T09:00:00Z"}]}

    class C:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            sent.setdefault("calls", []).append(json)
            sent.update(url=url, headers=headers)
            return R()
    monkeypatch.setattr(webintel.httpx, "AsyncClient", C)
    out = asyncio.run(webintel.news("RBI rates", "day"))
    first = sent["calls"][0]
    assert first["topic"] == "news" and first["time_range"] == "day" and first["include_answer"] == "basic"
    assert len(sent["calls"]) == 2 and sent["calls"][1]["time_range"] == "week"       # only 1 result today -> widened once
    assert sent["headers"]["Authorization"] == "Bearer tvly-test"
    assert out["provider"] == "web" and out["answer"] == "RBI held rates."
    assert out["results"][0]["source"] == "example.com" and out["results"][0]["date"] == "2026-11-21"
    assert len(out["results"][0]["snippet"]) <= webintel.SNIPPET


def test_dates_parse_both_iso_and_email_style():
    assert webintel._date("2026-11-21T09:00:00Z") == "2026-11-21"
    assert webintel._date("Sat, 21 Nov 2026 09:00:00 GMT") == "2026-11-21"
    assert webintel._date("garbage") is None and webintel._date(None) is None


def test_world_news_with_no_key_says_no_provider_instead_of_page_titles(monkeypatch):
    import json

    from app import tools_ext

    monkeypatch.setattr(settings, "tavily_api_key", "")

    async def unexpected(*a, **k):
        raise AssertionError("with no key the metasearch fallback must not be presented as news")

    monkeypatch.setattr(webintel, "news", unexpected)
    out = json.loads(asyncio.run(tools_ext.world_news("")))
    assert out["provider"] == "none" and out["configured"] is False and out["results"] == []
    assert out["message"].startswith("No news provider is connected")
    assert "You → API keys" in out["message"]
    assert out["answer"] == out["message"]          # the rule path speaks `answer`
