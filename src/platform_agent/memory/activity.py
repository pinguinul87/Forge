"""A summary of the agent's own work, from the operations ledger."""

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median

from pydantic import BaseModel

from platform_agent.memory.db import connect


class ToolUse(BaseModel):
    tool: str
    calls: int
    failed: int
    retried: int
    """Calls that repeat the same tool right after it failed, within one operation."""
    median_ms: int
    slowest_ms: int


class Activity(BaseModel):
    days: int
    operations: dict[str, int]
    """By status."""
    median_minutes: float | None
    """How long a finished operation took, including the time spent waiting for people."""
    clients: dict[str, int]
    domains: dict[str, int]
    tools: list[ToolUse]
    documents: dict[str, int]
    """How often each skill, runbook, reference and template was read."""
    human_answers: int
    approvals: dict[str, int]


def summarize_activity(path: Path, days: int) -> Activity:
    since = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="milliseconds")
    with connect(path) as db:
        operations = db.execute("SELECT * FROM operations WHERE started_at >= ?", (since,)).fetchall()
        events = db.execute(
            "SELECT * FROM events WHERE at >= ? AND type = 'tool_call' ORDER BY event_id",
            (since,),
        ).fetchall()
        answers = db.execute(
            "SELECT count(*) FROM decisions WHERE at >= ? AND decided_by = 'human'", (since,)
        ).fetchone()[0]
        approvals = db.execute(
            "SELECT coalesce(decision, 'not decided') FROM approvals WHERE requested_at >= ?", (since,)
        ).fetchall()

    durations: dict[str, list[int]] = defaultdict(list)
    failed: Counter[str] = Counter()
    retried: Counter[str] = Counter()
    documents: Counter[str] = Counter()
    last: dict[str, tuple[str, str]] = {}
    for event in events:
        tool, status = event["tool"], event["status"]
        durations[tool].append(event["duration_ms"] or 0)
        failed[tool] += status == "error"
        retried[tool] += last.get(event["operation_id"]) == (tool, "error")
        last[event["operation_id"]] = (tool, status)
        if tool in ("agent_get_skill", "agent_get_document") and status == "ok":
            documents[event["output"]] += 1
    minutes = [
        (datetime.fromisoformat(row["ended_at"]) - datetime.fromisoformat(row["started_at"])).total_seconds() / 60
        for row in operations
        if row["ended_at"]
    ]
    return Activity(
        days=days,
        operations=_count(row["status"] for row in operations),
        median_minutes=round(median(minutes), 1) if minutes else None,
        clients=_count(row["client"] or "unknown" for row in operations),
        domains=_count(domain for row in operations for domain in json.loads(row["domains"])),
        tools=[
            ToolUse(
                tool=tool,
                calls=len(times),
                failed=failed[tool],
                retried=retried[tool],
                median_ms=round(median(times)),
                slowest_ms=max(times),
            )
            for tool, times in sorted(durations.items(), key=lambda item: -len(item[1]))
        ],
        documents=_count(documents.elements()),
        human_answers=answers,
        approvals=_count(row[0] for row in approvals),
    )


def _count(values: Iterable[str]) -> dict[str, int]:
    return dict(Counter(values).most_common())
