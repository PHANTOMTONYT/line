import time

from app import gcal

ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:one@test
DTSTART:20261123T040000Z
DTEND:20261123T050000Z
SUMMARY:Standup
LOCATION:Room 2
END:VEVENT
BEGIN:VEVENT
UID:weekly@test
DTSTART:20261124T043000Z
DTEND:20261124T053000Z
RRULE:FREQ=WEEKLY;COUNT=3
SUMMARY:Gym
END:VEVENT
BEGIN:VEVENT
UID:allday@test
DTSTART;VALUE=DATE:20261125
DTEND;VALUE=DATE:20261126
SUMMARY:Holiday
END:VEVENT
END:VCALENDAR
"""


def _now():
    return time.mktime((2026, 11, 22, 12, 0, 0, 0, 0, 0))


def test_parse_expands_recurring_and_all_day_events():
    ev = gcal.parse(ICS, days=20, now=_now())
    titles = [e["title"] for e in ev]
    assert titles.count("Gym") == 3 and "Standup" in titles and "Holiday" in titles
    assert [e["start"] for e in ev] == sorted(e["start"] for e in ev)
    assert next(e for e in ev if e["title"] == "Standup")["where"] == "Room 2"


def test_not_configured_means_no_events_and_no_network():
    import asyncio
    assert asyncio.run(gcal.events()) == [] and not gcal.configured()


def test_my_calendar_says_it_cannot_see_the_calendar_instead_of_there_are_no_events():
    import asyncio
    import json

    from app import mcp_tools

    out = json.loads(asyncio.run(mcp_tools.my_calendar(days=7)))
    assert out["calendar_connected"] is False
    assert out["events"] == []
    assert out["message"].startswith("Google Calendar isn't connected, so I can't see your calendar")
    assert "You → API keys" in out["message"]
    assert "never say there is nothing scheduled" in out["note"].lower()
