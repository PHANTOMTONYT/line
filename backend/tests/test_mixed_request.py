import asyncio

from app import agent, devices, email_client, mcp_tools, phone, router
from app.config import settings
from app.supervisor import Plan, supervisor


def test_line_routes_spoken_site_aliases_to_the_desktop_browser(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("A simple site open should be handed to Line bar")

    monkeypatch.setattr(mcp_tools, "send_link_to_laptop", unexpected)
    monkeypatch.setattr(mcp_tools, "open_on_laptop", unexpected)
    monkeypatch.setattr(router, "engage", lambda device: "")
    monkeypatch.setattr(router.bus, "publish", lambda *args, **kwargs: None)

    result = asyncio.run(router.handle(
        "Open Y T, please!", source="voice", device="desktop", desktop_links_on_client=True,
    ))

    assert result["desktop_urls"] == ["https://www.youtube.com/"]
    assert "Opening YouTube" in result["reply"]
    assert result["plan_task"] is None


def test_pc_voice_cleanly_routes_app_and_status_requests(monkeypatch):
    monkeypatch.setattr(agent, "available", lambda: True)
    monkeypatch.setattr(devices, "active", lambda: "phone")
    monkeypatch.setattr(devices, "is_online", lambda device: False)
    monkeypatch.setattr(router.bus, "publish", lambda *args, **kwargs: None)
    monkeypatch.setattr(router.db, "query", lambda *args: [])

    async def unexpected(*args, **kwargs):
        raise AssertionError("A clear desktop voice request should not need a model or phone")

    monkeypatch.setattr(agent, "run", unexpected)
    monkeypatch.setattr(mcp_tools, "open_on_phone", unexpected)
    opened = asyncio.run(router.handle(
        "Hello, hello. Hello. Open YouTube, please. Goa on.",
        source="voice", device="desktop", desktop_links_on_client=True,
    ))
    status = asyncio.run(router.handle("What Care you doing?", source="voice", device="desktop"))

    assert opened["desktop_urls"] == ["https://www.youtube.com/"]
    assert "any tasks running" in status["reply"]

    async def open_on_phone(app, search):
        assert not devices.pc_only()
        assert (app, search) == ("youtube", "")
        return "Opened YouTube on the phone."

    monkeypatch.setattr(phone, "status", lambda: {"online": True})
    monkeypatch.setattr(mcp_tools, "open_on_phone", open_on_phone)
    monkeypatch.setattr(router, "engage", lambda device: "")
    explicit = asyncio.run(router.handle("Open YouTube on my phone", source="voice", device="desktop"))
    assert explicit["reply"] == "Opened YouTube on the phone."
    assert explicit["desktop_urls"] == []
    with devices.request_device("desktop"):
        assert devices.pc_only()


def test_opens_youtube_before_starting_background_inbox_work(monkeypatch):
    actions = []
    monkeypatch.setattr(agent, "available", lambda: True)
    monkeypatch.setattr(email_client, "configured", lambda: True)      # this is about a connected mailbox
    monkeypatch.setattr(phone, "status", lambda: {"online": True})
    monkeypatch.setattr(devices, "status", lambda: {"phone": {"online": True}})
    monkeypatch.setattr(devices, "is_online", lambda device: device == "phone")
    monkeypatch.setattr(router.bus, "publish", lambda *args, **kwargs: None)

    async def open_app(*, app, search):
        actions.append(("open", app, search))
        return f"Opened {app} on the phone."

    def submit(instruction, *, source, plan, **kwargs):
        actions.append((source, plan.steps[0].agent, instruction))
        return {"id": source}

    monkeypatch.setattr(mcp_tools, "open_on_phone", open_app)
    monkeypatch.setattr(supervisor, "submit", submit)
    result = asyncio.run(router.handle(
        "Summarize mail and mean while play some video yt", source="voice", device="phone"
    ))

    assert actions == [
        ("open", "youtube", ""),
        ("media", "phone", "play some video yt"),
        ("background", "email", "Summarize mail"),
    ]
    assert result["plan_task"] == {"id": "background"}


def test_play_asks_the_user_to_pick_and_still_starts_the_inbox_job(monkeypatch):
    actions = []
    monkeypatch.setattr(agent, "available", lambda: True)
    monkeypatch.setattr(router.bus, "publish", lambda *args, **kwargs: None)

    async def play_video(query, device=""):
        actions.append(("play_video", query, device))       # the real tool shows the top results and plays only the user's pick
        return '{"status": "playing", "message": "Playing it: you picked it."}'

    def submit(instruction, *, source, plan, **kwargs):
        actions.append((source, plan.steps[0].agent, instruction))
        return {"id": "inbox", "source": source}

    monkeypatch.setattr(email_client, "configured", lambda: True)
    monkeypatch.setattr("app.tools_ext.play_video", play_video)
    monkeypatch.setattr(supervisor, "submit", submit)
    result = asyncio.run(router.handle(
        "Open MrBeast and play a YT video and summarise all the mails",
        source="voice", device="desktop", desktop_links_on_client=True,
    ))
    assert ("play_video", "mrbeast", "desktop") in actions
    assert ("background", "email", "summarise all the mails") in actions
    assert result["desktop_urls"] == []                          # nothing is opened without the user's choice
    assert result["plan_task"]["id"] == "inbox"


def test_mail_with_no_mailbox_is_one_sentence_and_starts_no_background_job(monkeypatch):
    started = []
    monkeypatch.setattr(agent, "available", lambda: True)
    monkeypatch.setattr(router.bus, "publish", lambda *args, **kwargs: None)
    monkeypatch.setattr(email_client, "configured", lambda: False)
    monkeypatch.setattr(supervisor, "submit", lambda *a, **k: started.append(a) or {"id": "should_not_start"})

    result = asyncio.run(router.handle("summarise my mail", source="text", device="desktop"))

    assert result["plan_task"] is None and started == []          # no background agent for a mailbox that is not there
    assert result["reply"] == ("Gmail isn't connected, so I can't read your mail. "
                              f"Add it in You → API keys (http://localhost:{settings.port}/app2/#you).")


def test_background_notification_contains_the_email_workers_result(monkeypatch):
    notifications = []
    monkeypatch.setattr(router.db, "query", lambda *args: [])
    monkeypatch.setattr(router.bus, "publish", lambda kind, data, **kwargs: notifications.append((kind, data)))
    task = {"id": "task_check", "source": "background", "status": "COMPLETED", "origin_device": "phone",
            "instruction": "Summarize the inbox"}
    plan = Plan(language="en-IN", intent_english=task["instruction"], steps=[])
    results = {"s1": {"role": "email", "title": "Inbox", "status": "COMPLETED",
                      "output": {"summary": "The sender moved the meeting to Thursday."}}}
    task["result"] = asyncio.run(supervisor._synthesize(task, plan, {"s1": {"id": "agent_check"}}, results))
    supervisor._publish_task_status(task)
    assert notifications == [("task.status", {
        "status": "COMPLETED", "source": "background", "origin_device": "phone",
        "instruction": "Summarize the inbox", "spoken": results["s1"]["output"]["summary"], "error": None,
    })]


def test_tools_accept_positional_and_keyword_calls(monkeypatch):
    """Regression: send_link_to_laptop(url) failed with 'takes 0 positional arguments'."""
    import webbrowser
    trace = []
    monkeypatch.setattr(mcp_tools.bus, "publish", lambda kind, data, **kwargs: trace.append((kind, data, kwargs)))
    monkeypatch.setattr(webbrowser, "open", lambda url: True)
    monkeypatch.setattr(devices, "status", lambda: {})
    assert mcp_tools.send_link_to_laptop("https://www.youtube.com/") == "Opened on the laptop."
    assert mcp_tools.send_link_to_laptop(url="https://www.youtube.com/") == "Opened on the laptop."
    assert [kind for kind, _, _ in trace] == ["mcp.call", "mcp.result", "mcp.call", "mcp.result"]
    assert trace[0][1]["call_id"] == trace[1][1]["call_id"]
    assert trace[2][1]["call_id"] == trace[3][1]["call_id"] != trace[0][1]["call_id"]
    assert trace[0][2]["session_id"] == trace[1][2]["session_id"]
