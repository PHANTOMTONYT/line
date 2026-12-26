"""What the agent is doing, in words and logos.

`step_info(tool, args)` turns a raw tool call into a label ("Reading your calendar") and a brand key ("googlecalendar")
for the progress dropdown. The brand comes from the tool itself, or from its arguments when the tool is generic
(open_on_phone(app="youtube") -> youtube). Logo files live in web/public/logos/<brand>.svg (Simple Icons, monochrome)
and are served locally: nothing is fetched from a third party at runtime, so which services you use stays private.
Unknown brands simply show a neutral icon in the UI."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# apps / services the user may name, normalised to a logo key
APP_BRAND = {
    "youtube": "youtube", "yt": "youtube", "gmail": "gmail", "mail": "gmail", "email": "gmail", "whatsapp": "whatsapp",
    "spotify": "spotify", "maps": "googlemaps", "google maps": "googlemaps", "instagram": "instagram", "insta": "instagram",
    "netflix": "netflix", "chrome": "googlechrome", "google": "google", "linkedin": "linkedin", "twitter": "x", "x": "x",
    "amazon": "amazon", "flipkart": "flipkart", "phonepe": "phonepe", "gpay": "googlepay", "google pay": "googlepay",
    "paytm": "paytm", "swiggy": "swiggy", "zomato": "zomato", "uber": "uber", "telegram": "telegram", "calendar": "googlecalendar",
    "groww": "groww", "slack": "slack", "notion": "notion", "github": "github", "wikipedia": "wikipedia", "reddit": "reddit",
    "quora": "quora", "discord": "discord", "figma": "figma", "airbnb": "airbnb", "medium": "medium",
}
CHANNEL_BRAND = {"email": "gmail", "whatsapp": "whatsapp", "sms": "messages"}
DOMAIN_BRAND = {"youtube.com": "youtube", "youtu.be": "youtube", "mail.google.com": "gmail", "groww.in": "groww",
                "zomato.com": "zomato", "swiggy.com": "swiggy", "amazon.in": "amazon", "amazon.com": "amazon",
                "flipkart.com": "flipkart", "spotify.com": "spotify", "linkedin.com": "linkedin", "github.com": "github",
                "instagram.com": "instagram", "x.com": "x", "twitter.com": "x", "netflix.com": "netflix",
                "wikipedia.org": "wikipedia", "reddit.com": "reddit", "quora.com": "quora", "stackoverflow.com": "stackoverflow",
                "medium.com": "medium", "bbc.com": "bbc", "bbc.co.uk": "bbc", "cnn.com": "cnn", "theguardian.com": "theguardian",
                "substack.com": "substack", "discord.com": "discord", "figma.com": "figma", "airbnb.com": "airbnb",
                "airbnb.co.in": "airbnb", "google.com": "google", "maps.google.com": "googlemaps", "calendar.google.com": "googlecalendar"}

# tool -> (label template, brand or None). {placeholders} come from the call's arguments.
TOOLS: dict[str, tuple[str, str | None]] = {
    "ask_memory": ("Looking through your memory", "line"), "about_me": ("Recalling what I know about you", "line"),
    "remember": ("Saving that to your memory", "line"), "whats_due": ("Checking what's due", "line"),
    "pending_tasks": ("Checking your pending work", "line"), "do_pending_tasks": ("Starting your pending work", "line"),
    "add_todo": ("Adding to your to-dos", "line"), "session_recap": ("Recalling our conversation", "line"),
    "my_calendar": ("Reading your calendar", "googlecalendar"), "read_inbox": ("Reading your email", "gmail"),
    "message_someone": ("Drafting a message to {who}", None),
    "open_site": ("Opening {site}", "web"), "pc_snapshot": ("Looking at your screen", "laptop"), "pc_click": ("Clicking on your screen", "laptop"), "pc_scroll": ("Scrolling", "laptop"), "instant_command": ("{label}", "laptop"), "youtube_pick": ("Opening {which} video", "youtube"), "screen_click": ("Looking at your screen", "laptop"), "pc_type": ("Typing", "laptop"), "pc_shortcut": ("Pressing keys", "laptop"), "pc_move": ("Moving the pointer", "laptop"), "pc_app": ("Opening an app", "laptop"), "pc_wait": ("Waiting", "laptop"), "pc_controlstatus": ("Checking the PC", "laptop"), "pc_waitfor": ("Waiting for the screen", "laptop"), "open_app": ("Opening {app}", None), "move_window": ("Moving {app}", None), "close_tabs": ("Closing tabs", "laptop"), "close_windows": ("Closing windows", "laptop"),
    "update_memory": ("Updating your memory", "line"),
    "add_reminder": ("Setting a reminder", "googlecalendar"), "schedule_task": ("Scheduling that", "googlecalendar"),
    "list_schedules": ("Checking your reminders", "googlecalendar"), "cancel_schedule": ("Cancelling a reminder", "googlecalendar"),
    "play_latest_video": ("Opening the latest {channel} video", "youtube"),
    "search_web": ("Searching the web", "web"), "world_news": ("Reading the news", "web"),
    "read_page": ("Reading {site}", None),
    "open_on_phone": ("Opening {app} on your phone", None), "do_on_phone": ("Working on your phone", "phone"),
    "read_phone_screen": ("Looking at your phone screen", "phone"), "send_link_to_phone": ("Sending a link to your phone", "phone"),
    "open_on_laptop": ("Opening {app} on your laptop", "laptop"), "send_link_to_laptop": ("Opening a link on your laptop", "laptop"),
    "browse_in_background": ("Browsing in the background", "laptop"), "do_on_device": ("Handing work to your {device}", None),
    "run_task": ("Starting a team of agents", "agents"), "task_status": ("Checking on a task", "agents"),
    "my_devices": ("Checking your devices", "line"), "answer_approval": ("Recording your answer", "line"),
    "market_today": ("Checking the market on Groww", "groww"), "play_video": ("Finding videos on YouTube", "youtube"), "ask_user": ("Asking you a quick question", None), "update_profile": ("Saving what you told me about you", None), "nearby": ("Looking for places nearby", "googlemaps"), "reschedule": ("Changing the reminder time", "googlecalendar"), "change_calendar_item": ("Updating your schedule", "googlecalendar"), "groww_portfolio": ("Checking your Groww portfolio", "groww"), "groww_price": ("Getting prices from Groww", "groww"),
    "groww_orders": ("Reading your Groww orders", "groww"), "groww_place_order": ("Preparing your Groww order", "groww"),
    "groww_cancel_order": ("Preparing to cancel a Groww order", "groww"),
}


# Single source of truth for how each service looks in every UI (web app, notification bar): the light's color and the
# logo file. Colors are the brands' published ones (Simple Icons data); logos live in web/public/logos (monochrome).
BRAND_COLOR = {
    "amazon": "#FF9900", "flipkart": "#2874F0", "linkedin": "#0A66C2", "slack": "#4A154B", "github": "#181717",
    "gmail": "#EA4335", "google": "#4285F4", "googlecalendar": "#4285F4", "googlechrome": "#4285F4",
    "googlemaps": "#4285F4", "googlepay": "#4285F4", "groww": "#00D09C", "instagram": "#FF0069", "netflix": "#E50914",
    "notion": "#000000", "paytm": "#20336B", "phonepe": "#5F259F", "spotify": "#1ED760", "swiggy": "#FC8019",
    "telegram": "#26A5E4", "uber": "#000000", "whatsapp": "#25D366", "x": "#000000", "youtube": "#FF0000", "zomato": "#E23744",
    "wikipedia": "#000000", "reddit": "#FF4500", "quora": "#B92B27", "stackoverflow": "#F58025", "medium": "#000000",
    "cnn": "#CC0000", "theguardian": "#052962", "substack": "#FF6719", "discord": "#5865F2", "figma": "#F24E1E",
    "airbnb": "#FF5A5F", "bbc": "#000000",
}
LOGO_EXT = {"groww": "ico"}
APPROVAL_BRAND = (("trade.groww", "groww"), ("message.whatsapp", "whatsapp"), ("message.email", "gmail"), ("browser.", "googlechrome"))


def style(brand: str) -> dict:
    """{"color", "logo"} for a brand key. Three kinds of key:
      "youtube"          a known brand: its local logo file and published color
      "site:example.com" any website: that site's own icon (fetched once, cached) and its dominant color
      "app:Name"         an app we have no logo for: a clean letter tile
    `logo` is a URL served by the backend, or None for the neutral icons (memory, web, phone, laptop, agent team)."""
    from urllib.parse import quote

    from . import logos
    from .config import REPO_DIR
    if brand.startswith("site:"):
        d = brand[5:]
        return {"color": logos.cached_color(d), "logo": f"/api/v1/logo?domain={quote(d)}"}
    if brand.startswith("app:"):
        n = brand[4:]
        return {"color": logos.hash_color(n), "logo": f"/api/v1/logo?name={quote(n)}"}
    ext = LOGO_EXT.get(brand, "svg")
    have = (REPO_DIR / "web" / "public" / "logos" / f"{brand}.{ext}").is_file()
    if have and ext == "svg":                      # the monochrome mark, filled with the brand's own color
        return {"color": BRAND_COLOR.get(brand, "#0a0a0a"), "logo": f"/api/v1/logo?brand={brand}"}
    return {"color": BRAND_COLOR.get(brand, "#0a0a0a"), "logo": f"/app2/logos/{brand}.{ext}" if have else None}


def approval_brand(action_type: str, title: str = "") -> str | None:
    action = (action_type or "").lower()
    if "groww" in (title or "").lower():                     # the site named in the title wins over the generic "browser" mark
        return "groww"
    for prefix, brand in APPROVAL_BRAND:
        if action.startswith(prefix):
            return brand
    return "groww" if "groww" in (title or "").lower() else None


ROLE_BRAND = {"memory": "line", "research": "web", "browser": "googlechrome", "webjob": "web", "phone": "phone",
              "document": "agents", "email": "gmail", "comms": "gmail", "reminder": "googlecalendar"}
ROLE_LABEL = {"memory": "Memory", "research": "Research", "browser": "Browser", "webjob": "Web job", "phone": "Phone",
              "document": "Document", "email": "Email", "comms": "Message", "reminder": "Reminder"}


def agent_info(role: str, title: str = "", instruction: str = "") -> dict:
    """The team agents (planner/supervisor) shown next to tool steps: same brand lights, role name as the label."""
    brand = ROLE_BRAND.get(role, "agents")
    text = f"{title} {instruction}".lower()
    if role == "comms" and "whatsapp" in text:
        brand = "whatsapp"
    return {"role": role, "role_label": ROLE_LABEL.get(role, role.capitalize()), "brand": brand, **style(brand)}


def _site(url: str) -> str:
    return (urlsplit(url or "").hostname or "").removeprefix("www.")


def site_brand(domain: str) -> str:
    """Brand key for a website: a known brand if we have one, otherwise its own icon ("site:<domain>")."""
    domain = (domain or "").lower().removeprefix("www.")
    known = next((b for d, b in DOMAIN_BRAND.items() if domain == d or domain.endswith("." + d)), None)
    return known or f"site:{domain}"


def _brand_from_args(args: dict) -> str | None:
    app = str(args.get("app") or "").strip().lower()
    if app in APP_BRAND:
        return APP_BRAND[app]
    ch = str(args.get("channel") or "").strip().lower()
    if ch in CHANNEL_BRAND:
        return CHANNEL_BRAND[ch]
    site = _site(str(args.get("url") or ""))
    if site:
        return site_brand(site)
    if app and app not in ("the app", "app"):
        return f"app:{str(args.get('app')).strip()[:30]}"          # an app we have no logo for: a letter tile
    return None


def step_info(tool: str, args: dict | None) -> dict:
    args = args if isinstance(args, dict) else {}
    template, brand = TOOLS.get(tool, (tool.replace("_", " ").capitalize(), None))
    fill = {**{k: str(v) for k, v in args.items()},          # any argument can be named in a label ({label}, {which})
            "site": args.get("site") or "the site", "channel": args.get("channel") or "YouTube", "who": args.get("who") or "them", "app": str(args.get("app") or "the app").strip() or "the app",
            "site": _site(str(args.get("url") or "")) or "a page", "device": args.get("device") or "device"}
    try:
        label = template.format(**fill)
    except (KeyError, IndexError):
        label = template
    return {"label": label, "brand": brand or _brand_from_args(args) or "line"}


def activity(events: list[dict]) -> list[dict]:
    """Pair mcp.call with its mcp.result (first-in first-out per tool) into display steps, oldest first."""
    steps: list[dict] = []
    open_by_tool: dict[str, list[dict]] = {}
    last_by_tool: dict[str, dict] = {}
    for e in events:
        d = e.get("data") or {}
        if e["type"] == "web.sources":                       # the sites a search/news/read step actually used
            step = last_by_tool.get(d.get("tool", ""))
            if step is not None:
                step["sources"] = [{"domain": dm, "brand": site_brand(dm), **style(site_brand(dm))} for dm in (d.get("domains") or [])[:4]]
            continue
        if e["type"] == "mcp.call":
            info = step_info(d.get("tool", ""), d.get("args") or {})
            step = {"id": e["seq"], "tool": d.get("tool"), **info, **style(info["brand"]), "status": "running", "ms": None, "ts": e["ts"]}
            steps.append(step)
            open_by_tool.setdefault(d.get("tool", ""), []).append(step)
            last_by_tool[d.get("tool", "")] = step
        elif e["type"] == "mcp.result":
            queue = open_by_tool.get(d.get("tool", ""))
            if queue:
                step = queue.pop(0)
                step["status"] = "ok" if d.get("ok") else "failed"
                step["ms"] = d.get("ms")
    return steps


_UNSAFE = re.compile(r"[^\w\s\-.,:'’&/()@₹+%]")


def clean(label: str) -> str:
    return _UNSAFE.sub("", label)[:90]
