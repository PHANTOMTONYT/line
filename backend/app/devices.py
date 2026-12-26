"""Devices: which of the user's devices are online, which one they are using right now, and tasks waiting for a
device that is offline.

"Do this on my PC" from the phone while the laptop is closed -> the task is QUEUED for the desktop with the session
context. When the desktop checks in again, Line asks for approval to run the pending tasks; approved tasks start,
declined ones are cancelled. Nothing runs on a device without the user seeing it first."""

from __future__ import annotations

import asyncio
import re
from contextlib import contextmanager
from contextvars import ContextVar

from . import approvals, db
from .events import bus

ONLINE_WINDOW_S = 75
CAPS = {
    "phone": ["open_apps", "read_screen", "tap_type", "notifications", "sms_calls_contacts", "calendar", "voice"],
    "desktop": ["visible_browser", "headless_browser", "documents", "screen_stream", "notifications_bar", "voice"],
}
_last_active: dict[str, str] = {"device": ""}   # the device the user most recently spoke/typed from
_request_device: ContextVar[str] = ContextVar("request_device", default="")
_allow_phone: ContextVar[bool | None] = ContextVar("allow_phone", default=None)
PC_ONLY_MESSAGE = "Say “on my phone” if you want me to use your phone."
PHONE_TARGET = (r"\b(?:(?:on|in) (?:my |the |this )?(?:phone|mobile)|"
                r"(?:phone|mobile) (?:lo|me|pe)|use (?:my |the |this )?(?:phone|mobile)(?: to)?)\b")
PHONE_TOOLS = frozenset({"open_on_phone", "do_on_phone", "read_phone_screen", "send_link_to_phone"})


@contextmanager
def request_device(device: str, *, allow_phone: bool = False):
    token = _request_device.set(device)
    phone_token = _allow_phone.set(allow_phone)
    try:
        yield
    finally:
        _allow_phone.reset(phone_token)
        _request_device.reset(token)


PC_TOOLS = frozenset({"open_on_laptop", "send_link_to_laptop", "open_windows_side_by_side", "arrange_windows", "open_app",
                      "close_tabs", "close_windows"})


def target() -> str:
    """Where the user chose actions to happen, for EVERY surface: "desktop", "phone", "hybrid" (each part of a request goes to the
    device the user names in it: "on my PC play ..., on my phone open ..."), or "" (follow the device you ask from)."""
    row = db.get("app_settings", "key", "act_on")
    value = (row or {}).get("value", "")
    return value if value in ("desktop", "phone", "hybrid") else ""


def set_target(value: str) -> str:
    value = value if value in ("desktop", "phone", "hybrid") else ""
    db.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", ["act_on", value])
    return value


def pc_only() -> bool:
    return _request_device.get() == "desktop" and not _allow_phone.get()


def phone_requested(text: str) -> bool:
    return bool(re.search(PHONE_TARGET, text, re.I)) and not re.search(
        r"\b(?:don['’]t|do not|never|without|not) (?:use |on |in |using )?(?:my |the |this )?(?:phone|mobile)\b",
        text, re.I,
    )


def phone_allowed_for_desktop(instruction: str) -> bool:
    allowed = _allow_phone.get()
    return allowed if allowed is not None else phone_requested(instruction)


def hello(device_id: str, info: dict | None = None) -> dict:
    kind = device_id if device_id in CAPS else "desktop"
    was_online = is_online(device_id)
    row = db.get("devices", "id", device_id)
    values = {"kind": kind, "name": (info or {}).get("model") or (info or {}).get("name") or kind,
              "info": info or {}, "last_seen": db.now(), "capabilities": CAPS.get(kind, [])}
    if row:
        db.update("devices", "id", device_id, values)
    else:
        db.insert("devices", {"id": device_id, **values})
    if not was_online:
        bus.publish("device.online", {"device": device_id, "name": values["name"]}, actor=device_id)
        _offer_pending(device_id)
    return status(device_id)


def seen(device_id: str) -> None:
    """A request just came from this device: it is online. Keeps its name/info; announces it if it was offline."""
    row = db.get("devices", "id", device_id)
    if not row:
        hello(device_id)
        return
    was_online = is_online(device_id)
    db.update("devices", "id", device_id, {"last_seen": db.now()})
    if not was_online:
        bus.publish("device.online", {"device": device_id, "name": row["name"]}, actor=device_id)
        _offer_pending(device_id)


def is_online(device_id: str) -> bool:
    row = db.get("devices", "id", device_id)
    return bool(row and db.now() - row["last_seen"] < ONLINE_WINDOW_S)


def status(device_id: str | None = None) -> dict:
    rows = [db.get("devices", "id", device_id)] if device_id else db.query("SELECT * FROM devices")
    out = {}
    for r in rows:
        if not r:
            continue
        out[r["id"]] = {"online": db.now() - r["last_seen"] < ONLINE_WINDOW_S, "name": r["name"],
                        "last_seen": r["last_seen"], "capabilities": r["capabilities"]}
    return out if not device_id else out.get(device_id, {"online": False})


def set_active(device: str) -> None:
    if device:
        _last_active["device"] = device


def active() -> str:
    return _request_device.get() or _last_active["device"]


def where(explicit: str = "") -> str:
    """Which device an action should happen on: "phone" or "desktop". Order: a device named in the request, then the user's
    "Act on PC | Phone" choice (every surface follows it), then the device they are typing on, then the PC. Asking from the
    phone with PC chosen therefore opens things on the PC, and the other way round."""
    for candidate in (explicit, target(), active()):
        c = (candidate or "").lower()
        if "phone" in c or "mobile" in c:
            return "phone"
        if c in ("desktop", "pc", "laptop", "computer", "mac", "windows"):
            return "desktop"
    return "desktop"


def pending_for(device_id: str) -> list[dict]:
    return db.query("SELECT * FROM tasks WHERE target_device = ? AND status = 'WAITING_DEVICE' ORDER BY created_at",
                    [device_id])


def queue(instruction: str, device_id: str, *, session_id: str, origin_device: str, context: str) -> dict:
    """Park a task until `device_id` is online (and the user approves running it there)."""
    ts = db.now()
    task = {"id": db.new_id("task"), "instruction": instruction.strip(), "language": "en-IN", "source": "queued",
            "status": "WAITING_DEVICE", "plan": None, "result": None, "error": None, "created_at": ts, "updated_at": ts,
            "session_id": session_id, "origin_device": origin_device, "target_device": device_id}
    db.insert("tasks", task)
    db.update("tasks", "id", task["id"], {"result": {"queued_context": context[-4000:]}})
    from . import knowledge
    knowledge.add_commitment(instruction, detail=context[-1500:], device=device_id, session_id=session_id,
                             task_id=task["id"], source=f"asked on {origin_device or 'a device'}")
    bus.publish("task.queued", {"instruction": instruction, "target_device": device_id, "origin_device": origin_device},
                task_id=task["id"], actor=origin_device or "user")
    if is_online(device_id):
        _offer_pending(device_id)
    return task


WAKE_DEFAULT_S = 90       # if the user says nothing, run the pending work in the normal order after this
_offering: set[str] = set()


def _offer_pending(device_id: str) -> None:
    """The device just woke up (or work was queued while it's on): greet the user with the pending work, ranked by
    their personal priorities, and ask if they want to change the order. Silence = do it in the normal order."""
    from . import knowledge
    if device_id in _offering or not knowledge.prioritized(device_id):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _offering.add(device_id)
    loop.create_task(_welcome_back(device_id))


async def _welcome_back(device_id: str) -> None:
    from . import knowledge, router, sessions
    try:
        ranked = knowledge.prioritized(device_id)
        if not ranked:
            return
        anchor = ranked[0].get("task_id") or _anchor_task(device_id, sessions.current_id())
        lines = [f"{i + 1}. {x['title']}" + (f" ({x['why'][0]})" if x["why"] else "") for i, x in enumerate(ranked[:6])]
        options = [{"id": "all", "label": "Do all, in this order", "detail": "Recommended for you"}]
        options += [{"id": x["id"], "label": f"Start with: {x['title'][:60]}", "detail": ", ".join(x["why"][:2])}
                    for x in ranked[:3]]
        options.append({"id": "later", "label": "Not now", "detail": "Keep them pending"})
        title = (f"Welcome back — {len(ranked)} task(s) waiting for your {device_id}. Any priorities? "
                 f"If you don't choose, I'll start in this order in {WAKE_DEFAULT_S} s.")
        try:
            decision = await approvals.request(task_id=anchor, agent_id=None, kind="clarification",
                                               action_type="device.welcome_back", risk="low", title=title,
                                               target=device_id, payload={"message": "\n".join(lines), "slot": "priority"},
                                               options=options, timeout=WAKE_DEFAULT_S)
            choice = decision.get("choice") if decision.get("approved") else "later"
        except approvals.ApprovalRejected:      # no answer -> normal order
            choice = "all"
            bus.publish("pending.default_order", {"device": device_id, "after_s": WAKE_DEFAULT_S}, actor="router")
        if choice == "later":
            return
        if choice and choice != "all":            # user moved one task to the front
            first = next((x for x in ranked if x["id"] == choice), None)
            if first:
                knowledge.log_choice(first["id"], [x["id"] for x in ranked if x["id"] != first["id"]])
                knowledge.set_commitment(first["id"], importance=5)
        router.run_pending(device_id)
    finally:
        _offering.discard(device_id)


def _anchor_task(device_id: str, session_id: str) -> str:
    """Approvals hang off a task; create a small holder task for the welcome-back question."""
    ts = db.now()
    t = {"id": db.new_id("task"), "instruction": f"Pending work for {device_id}", "language": "en-IN", "source": "system",
         "status": "COMPLETED", "plan": None, "result": None, "error": None, "created_at": ts, "updated_at": ts,
         "session_id": session_id, "origin_device": None, "target_device": device_id}
    db.insert("tasks", t)
    return t["id"]
