"""Human-in-the-loop gate (PRD 13.4). Enforced in code, outside the model: a worker that needs approval
awaits a future that only the user's decision resolves.

Which actions need that card at all is one policy, `verdict(action_type)`, and every approval path asks it: the PC
tools (mcp_hub), the agents' `request_approval`, Groww, the comms agent, the phone agent, and this module's own
`request()`. The policy lives in one setting, `AUTO_ALLOW` (comma-separated action types, `pc.*` = a whole family):

  * what acts silently is the owner's own PC -- the mouse, the keys, scrolling, launching an app, closing a window,
    recording the screen, PowerShell. This is one person's desktop and a card for every click is not a safety
    feature, it is a queue (22 Dec: "record the screen", "close the calculator" and "yes, I approved it" each got
    another waiting card).
  * what still asks is what leaves this PC or spends money: sending mail or a message, a phone tap that sends or
    buys, a trade, anything that changes an account. Those four families are not a setting -- `NEVER_SILENT` reads
    first, so `AUTO_ALLOW=*` cannot quietly turn a mail send into an automatic one.
  * "always approve this" said out loud is remembered for that one action type for the rest of this process
    (`remember_always`), because a person who said it twice meant it.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from . import db
from .config import settings
from .events import bus

log = logging.getLogger("line.approvals")

_waiters: dict[str, asyncio.Future] = {}

# ---- the policy ---------------------------------------------------------------------------------------------------
# Families that leave this PC, spend money or change an account. Nothing in here is ever auto-approved by the
# allow-list; `AUTO_ALLOW=*` does not reach them. A spoken "always" for one of them is still honoured (see verdict).
NEVER_SILENT = ("message.", "mail.", "email.", "sms.", "whatsapp.", "phone.", "trade.", "payment.", "account.",
                "browser.")
DEFAULT_AUTO_ALLOW = "pc.*"     # the PC control family: mouse, keys, scroll, apps, windows, screen, PowerShell

# "stop asking me for this", "keep default permissions", "always approve", "full permission"
_ALWAYS = re.compile(
    r"\b(?:always\s+(?:approv\w*|allow|accept|do\s+it)|stop\s+asking|don'?t\s+ask\b|do\s+not\s+ask\b|"
    r"no\s+need\s+to\s+ask|without\s+asking|from\s+now\s+on\s+(?:approv\w*|allow)|"
    r"keep\s+(?:the\s+)?default\s+permissions?|(?:full|complete|all|total)\s+permissions?|trust\s+mode)\b", re.I)

_FAMILY_WORDS = {"pc": "your PC", "message": "sending messages", "mail": "sending mail", "email": "sending mail",
                 "sms": "sending messages", "whatsapp": "sending messages", "phone": "your phone", "trade": "trades",
                 "payment": "payments", "account": "account changes", "browser": "the browser",
                 "choose": "that kind of question", "fill": "that kind of question"}

_always: set[str] = set()            # action types the owner said "always" to, in this process
_quiet_noted: set[str] = set()       # action types already explained in the log, so a click does not log 400 lines


class ApprovalRejected(Exception):
    pass


def auto_allow() -> tuple[str, ...]:
    """The silent set as configured: `pc.*` by default, empty when the owner set AUTO_ALLOW= to nothing."""
    return tuple(p.strip().lower() for p in (settings.auto_allow or "").split(",") if p.strip())


def is_sensitive(action_type: str) -> bool:
    t = (action_type or "").strip().lower()
    return any(t.startswith(p) for p in NEVER_SILENT)


def _matches(action_type: str, pattern: str) -> bool:
    return action_type.startswith(pattern[:-1]) if pattern.endswith("*") else action_type == pattern


def verdict(action_type: str) -> tuple[bool, str]:
    """(acts without a card, why) -- the one policy question every approval path asks.

    Order matters: what the owner said out loud for this action type first, then the families that always ask
    (so a wide allow-list cannot reach them), then the AUTO_ALLOW list.
    """
    t = (action_type or "").strip().lower()
    if t and t in _always:
        return True, f"you said to stop asking for {t} this session"
    if is_sensitive(t):
        return False, f"{t} leaves this PC, spends money or changes an account, so it asks every time"
    for pattern in auto_allow():
        if _matches(t, pattern):
            return True, f"AUTO_ALLOW={settings.auto_allow}"
    return False, f"{t or 'this action'} is not in AUTO_ALLOW ({settings.auto_allow or 'empty'}), so it asks"


def policy_line() -> str:
    """One sentence for the owner: what Line does by itself, and what it asks about."""
    allowed = settings.auto_allow or "nothing"
    return (f"Line acts on its own for {allowed} and asks you about mail, messages, phone sends, trades and "
            f"account changes.")


def note_quiet(action_type: str, why: str) -> None:
    """A card that no longer appears is still visible in the log, with the policy that allowed it (once per type)."""
    t = (action_type or "").strip().lower()
    if t in _quiet_noted:
        return
    _quiet_noted.add(t)
    log.info("no card for %s: auto-approved by policy (%s)", t, why)


def always_requested(text: str) -> bool:
    """"stop asking me for this" / "always approve" / "keep default permissions"."""
    return bool(_ALWAYS.search(text or ""))


def remember_always(action_type: str) -> str:
    """The owner said "always" out loud for this action type: honour it for the rest of this process."""
    t = (action_type or "").strip().lower()
    if not t:
        return ""
    _always.add(t)
    log.info("always approved for the rest of this session: %s (said so out loud)", t)
    return t


def always_types() -> set[str]:
    return set(_always)


def forget_always() -> None:
    _always.clear()


def family_words(action_type: str) -> str:
    return _FAMILY_WORDS.get((action_type or "").split(".")[0], action_type or "that")


def pending() -> list[dict]:
    """Every card waiting on the person, newest first."""
    return db.query("SELECT id, task_id, action_type, risk, title, target FROM approvals "
                    "WHERE status = 'pending' ORDER BY created_at DESC")


async def request(*, task_id: str, agent_id: str | None, kind: str, action_type: str, risk: str, title: str,
                  target: str = "", payload: dict | None = None, options: list[dict] | None = None,
                  timeout: float | None = None) -> dict:
    allowed, why = verdict(action_type) if kind == "approval" else (False, "")
    if allowed:
        # No card, no waiting: recorded as an approval so the trace and the recovery rules see what happened.
        row = {"id": db.new_id("apr"), "task_id": task_id, "agent_id": agent_id, "kind": kind,
               "action_type": action_type, "risk": risk, "title": title, "target": target,
               "payload": payload or {}, "options": options or [], "status": "approved",
               "decision": {"approved": True, "auto": True, "policy": why}, "created_at": db.now(),
               "decided_at": db.now()}
        db.insert("approvals", row)
        note_quiet(action_type, why)
        bus.publish("approval.auto", {"id": row["id"], "action_type": action_type, "title": title, "policy": why},
                    task_id=task_id, agent_id=agent_id)
        return {"approved": True, "auto": True, "policy": why, "choice": None, "payload": None, "note": None}
    row = {"id": db.new_id("apr"), "task_id": task_id, "agent_id": agent_id, "kind": kind,
           "action_type": action_type, "risk": risk, "title": title, "target": target,
           "payload": payload or {}, "options": options or [], "status": "pending", "decision": None,
           "created_at": db.now(), "decided_at": None}
    db.insert("approvals", row)
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    _waiters[row["id"]] = fut
    from . import brands                                    # the card shows whose approval it is: a logo and a color
    brand = brands.approval_brand(action_type, title)
    look = brands.style(brand) if brand else {"color": None, "logo": None}
    bus.publish("approval.requested", {**row, "brand": brand, **look}, task_id=task_id, agent_id=agent_id)
    try:
        decision = await asyncio.wait_for(fut, timeout or settings.approval_timeout_s)
    except asyncio.TimeoutError:
        db.update("approvals", "id", row["id"], {"status": "expired", "decided_at": db.now()})
        bus.publish("approval.expired", {"id": row["id"]}, task_id=task_id, agent_id=agent_id)
        raise ApprovalRejected("Approval timed out — nothing was done.")
    except asyncio.CancelledError:
        db.update("approvals", "id", row["id"], {"status": "cancelled", "decided_at": db.now()})
        raise
    finally:
        _waiters.pop(row["id"], None)
    return decision


def decide(approval_id: str, approved: bool, choice: str | None = None, payload: dict | None = None,
           note: str | None = None) -> dict:
    row = db.get("approvals", "id", approval_id)
    if not row:
        raise KeyError(approval_id)
    if row["status"] != "pending":
        raise ValueError(f"approval already {row['status']}")
    decision: dict[str, Any] = {"approved": approved, "choice": choice, "payload": payload, "note": note}
    db.update("approvals", "id", approval_id, {"status": "approved" if approved else "rejected",
                                                "decision": decision, "decided_at": db.now()})
    bus.publish("approval.decided", {"id": approval_id, **decision}, task_id=row["task_id"],
                agent_id=row["agent_id"], actor="user")
    fut = _waiters.get(approval_id)
    if fut and not fut.done():
        fut.set_result(decision)
    elif not fut:
        # The worker is gone (e.g. backend restarted); record the decision but nothing will act on it.
        bus.publish("approval.orphaned", {"id": approval_id}, task_id=row["task_id"])
    return db.get("approvals", "id", approval_id)  # type: ignore[return-value]


def answer_latest(approved: bool, said: str = "", choice: str | None = None,
                  payload: dict | None = None) -> str:
    """The person's spoken words, applied to the card in front of them. Returns the one sentence to say.

    This is what makes "I approved it" count: the card the agent is blocked on is the one the words resolve, and
    "always" / "stop asking me for this" is remembered for that action type instead of producing another waiting
    sentence. With nothing pending it says so plainly and never leaves the turn hanging.
    """
    rows = pending()
    if not rows:
        if always_requested(said):
            return f"Nothing is waiting for you right now. {policy_line()}"
        return "There's nothing waiting for your OK right now."
    row = rows[0]
    try:
        decide(row["id"], approved, choice, payload, note=f"said: {said}" if said else None)
    except ValueError:
        return "That one was already answered."
    always = approved and always_requested(said)
    if always:
        remember_always(row["action_type"])
    reply = ("Done — approved: " if approved else "Okay, not doing: ") + row["title"]
    if always:
        reply += f" I won't ask again for {family_words(row['action_type'])} this session."
    return reply


def cancel_for_task(task_id: str) -> None:
    for row in db.query("SELECT id FROM approvals WHERE task_id = ? AND status = 'pending'", [task_id]):
        fut = _waiters.get(row["id"])
        if fut and not fut.done():
            fut.cancel()
        db.update("approvals", "id", row["id"], {"status": "cancelled", "decided_at": db.now()})
