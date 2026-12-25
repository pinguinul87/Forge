"""The agent reports on its own work, and forgets what the user does not want to keep."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from platform_agent.config import Config
from platform_agent.memory.activity import summarize_activity
from platform_agent.memory.db import connect
from platform_agent.memory.ledger import Ledger
from platform_agent.server import build_server


@pytest.fixture
def ledger(config: Config) -> Ledger:
    return Ledger(config.db_path)


def call(ledger: Ledger, operation: str, tool: str, status: str = "ok", ms: int = 100, output: str = "") -> None:
    ledger.record_event(operation, type="tool_call", status=status, tool=tool, duration_ms=ms, output=output)


def test_activity_counts_failures_retries_documents_and_people(config: Config, ledger: Ledger, workspace: Path) -> None:
    first = ledger.start(workspace, "x", ["terraform", "cloud"], "claude-code 2").operation_id
    second = ledger.start(workspace, "y", ["terraform"], None).operation_id
    call(ledger, first, "terraform_plan", "error", 300)
    call(ledger, second, "terraform_plan", "ok", 100)  # another operation, so not a retry
    call(ledger, first, "terraform_plan", "ok", 500)
    call(ledger, first, "terraform_plan", "ok", 300)  # after a success, so not a retry
    call(ledger, first, "agent_get_skill", output="skills/terraform/SKILL.md")
    ledger.record_event(first, type="command", status="error", origin="reported by agent", output="not a tool of ours")
    ledger.record_decision(first, "eu-central-1", "asked", "human", "Which region?")
    ledger.record_decision(first, "S3", "simpler", "agent", None)
    ledger.finish(first, "completed", "done", None)

    activity = summarize_activity(config.db_path, days=7)
    assert activity.operations == {"completed": 1, "in_progress": 1}
    assert activity.clients == {"claude-code 2": 1, "unknown": 1}
    assert activity.domains == {"terraform": 2, "cloud": 1}
    assert activity.documents == {"skills/terraform/SKILL.md": 1}
    assert activity.human_answers == 1
    plan = activity.tools[0]
    assert (plan.tool, plan.calls, plan.failed, plan.retried) == ("terraform_plan", 4, 1, 1)
    assert (plan.median_ms, plan.slowest_ms) == (300, 500)
    assert len(activity.tools) == 2


def test_activity_without_history(config: Config) -> None:
    activity = summarize_activity(config.db_path, days=7)
    assert (activity.operations, activity.tools, activity.median_minutes) == ({}, [], None)


def test_retention_removes_what_was_not_used_when_the_server_starts(
    config: Config, ledger: Ledger, workspace: Path
) -> None:
    old, used, recent = (ledger.start(workspace, name, ["other"], None).operation_id for name in ("a", "b", "c"))
    plans = ledger.artifact_folder(old)
    (plans / "tfplan").write_text("secret")
    ledger.record_event(used, type="note", status="ok")
    long_ago = (datetime.now(UTC) - timedelta(days=40)).isoformat(timespec="milliseconds")
    with connect(config.db_path) as db:
        db.execute("UPDATE operations SET started_at = ? WHERE operation_id != ?", (long_ago, recent))

    build_server(config)
    assert len(ledger.recent()) == 3, "kept without a retention period"
    build_server(config.model_copy(update={"memory_retention_days": 30}))
    assert {operation.operation_id for operation in ledger.recent()} == {used, recent}
    assert not plans.exists()
