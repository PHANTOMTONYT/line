"""Worker contract. Each specialised agent is `async def run(ctx: WorkerContext) -> dict` and returns a
JSON-able output with at least a human-readable `summary`. Workers only get the tools/context the
supervisor scopes for them."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Awaitable, Callable

from .. import approvals, db
from ..config import settings
from ..events import bus


SPOKEN_APPROVAL_S = 20    # a spoken request does not sit on a question card for the full five minutes


class WorkerError(Exception):
    """A worker failed in a way that should be reported (not retried blindly)."""


class WorkerContext:
    def __init__(self, task: dict, run: dict, deps: dict[str, dict], memory_context: dict) -> None:
        self.task = task
        self.run = run
        self.deps = deps                    # step_id -> {"role", "title", "status", "output"|"error"}
        self.memory_context = memory_context
        self.language = task.get("language") or "en-IN"
        self.user_typed: set[str] = set()   # values the USER typed this task (trusted for routing by the gate)
        # How long a question card may hold this task. A spoken turn is a person standing there waiting, so it does not
        # sit on a card for five minutes: it says what it has and the card stays open for later.
        self.approval_s = SPOKEN_APPROVAL_S if task.get("source") in ("voice", "media") else None

    # ---- identity ----------------------------------------------------------------
    @property
    def task_id(self) -> str:
        return self.task["id"]

    @property
    def agent_id(self) -> str:
        return self.run["id"]

    @property
    def instruction(self) -> str:
        return self.run["instruction"]

    @property
    def brief(self) -> str:
        """The slice of the planner's context this agent's role needs (see context.for_agent)."""
        layers = self.task.get("_layers")
        if not layers:
            return ""
        from ..context import for_agent
        return for_agent(self.run.get("role", ""), layers)

    # ---- observability ---------------------------------------------------------
    def emit(self, type: str, **data: Any) -> None:
        bus.publish(type, data, task_id=self.task_id, agent_id=self.agent_id, actor=self.run["role"])

    def op(self, text: str, **data: Any) -> None:
        """Report the current operation (shown live on the agent card)."""
        db.update("agent_runs", "id", self.agent_id, {"current_operation": text[:300]})
        self.emit("agent.progress", operation=text, **data)

    def tool(self, name: str, input_summary: str, output_summary: str = "", status: str = "ok",
             duration_ms: int | None = None, purpose: str = "") -> None:
        self.emit("tool.call", tool=name, input=input_summary[:500], output=output_summary[:800],
                  status=status, duration_ms=duration_ms, purpose=purpose)

    # ---- human in the loop --------------------------------------------------
    async def request_approval(self, *, action_type: str, title: str, target: str, payload: dict,
                               risk: str = "high") -> dict:
        db.update("agent_runs", "id", self.agent_id, {"status": "WAITING"})
        self.emit("agent.status", status="WAITING", reason="approval")
        try:
            decision = await approvals.request(task_id=self.task_id, agent_id=self.agent_id, kind="approval",
                                               action_type=action_type, risk=risk, title=title, target=target,
                                               payload=payload, timeout=self.approval_s)
        finally:
            db.update("agent_runs", "id", self.agent_id, {"status": "RUNNING"})
            self.emit("agent.status", status="RUNNING")
        return decision

    async def ask(self, question: str, *, slot: str, options: list[dict] | None = None, allow_custom: bool = False,
                  input_type: str = "choice", placeholder: str = "", context: str = "") -> dict | None:
        """A placeholder the agent can't fill on its own (which Raj? what's Ankit's email? what time?).

        The phone renders `options` as tappable chips and, if `allow_custom`, an input of `input_type`
        (text | email | phone | datetime). Returns {"choice": option_id} or {"value": typed_text}, or None if skipped."""
        db.update("agent_runs", "id", self.agent_id, {"status": "WAITING"})
        self.emit("agent.status", status="WAITING", reason="needs_input", slot=slot)
        try:
            decision = await approvals.request(
                task_id=self.task_id, agent_id=self.agent_id, kind="clarification", action_type=f"fill.{slot}",
                risk="low", title=question, target=context,
                payload={"slot": slot, "allow_custom": allow_custom, "input_type": input_type, "placeholder": placeholder},
                options=options or [], timeout=self.approval_s)
        except approvals.ApprovalRejected:
            return None
        finally:
            db.update("agent_runs", "id", self.agent_id, {"status": "RUNNING"})
            self.emit("agent.status", status="RUNNING")
        if not decision.get("approved"):
            return None
        value = ((decision.get("payload") or {}).get("value") or "").strip()
        if value:
            self.user_typed.add(value)
            return {"value": value}
        if decision.get("choice"):
            return {"choice": decision["choice"]}
        return None

    async def ask_choice(self, question: str, options: list[dict], slot: str = "entity") -> str | None:
        """Pick one of several candidates (e.g. which 'Raj'?). Returns the chosen option id, or None."""
        ans = await self.ask(question, slot=slot, options=options)
        return (ans or {}).get("choice")

    # ---- artifacts -------------------------------------------------------------
    def artifact_dir(self) -> Path:
        d = settings.artifacts_dir / self.task_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def add_artifact(self, kind: str, path: Path, name: str | None = None, announce: bool = True) -> dict:
        row = {"id": db.new_id("art"), "task_id": self.task_id, "agent_id": self.agent_id, "kind": kind,
               "name": name or path.name, "path": str(path), "created_at": db.now()}
        db.insert("artifacts", row)
        row["url"] = artifact_url(row)
        if announce:
            self.emit("artifact.created", **{k: row[k] for k in ("id", "kind", "name", "url")})
        return row

    # ---- dependency helpers ------------------------------------------------
    def dep_outputs(self) -> list[dict]:
        return [d for d in self.deps.values() if d.get("status") == "COMPLETED"]

    def dep_digest(self, limit: int = 6000) -> str:
        parts = []
        for sid, d in self.deps.items():
            if d.get("status") == "COMPLETED":
                out = d.get("output") or {}
                parts.append(f"### {d['title']} ({d['role']}) — completed\n{_compact(out)}")
            else:
                parts.append(f"### {d['title']} ({d['role']}) — {d.get('status')}: {d.get('error') or 'no result'}")
        text = "\n\n".join(parts)
        return text[:limit]


def artifact_url(row: dict) -> str:
    rel = Path(row["path"]).resolve().relative_to(settings.artifacts_dir.resolve()).as_posix()
    base = settings.public_base_url.rstrip("/")
    return f"{base}/artifacts/{rel}" if base else f"/artifacts/{rel}"


def _compact(out: dict) -> str:
    import json
    clean = {k: v for k, v in out.items() if k not in ("screenshots", "raw")}
    return json.dumps(clean, ensure_ascii=False, indent=1)[:2500]


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "file"


Runner = Callable[[WorkerContext], Awaitable[dict]]
