"""Behaviour an AI client sees through MCP."""

import json
import shlex
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from mcp import Client

from platform_agent.config import Config, save_config
from platform_agent.knowledge import Knowledge
from platform_agent.server import build_server
from platform_agent.snapshot import git_info

pytestmark = pytest.mark.anyio

SECRET = "hunter2" + "-very-secret"


async def test_client_sees_the_tools_and_self_contained_instructions(agent) -> None:
    tools = {tool.name: tool for tool in (await agent.client.list_tools()).tools}
    assert set(tools) == {
        "agent_get_guidance", "agent_list_skills", "agent_get_skill", "agent_search_knowledge",
        "agent_get_document", "agent_start_operation", "agent_record_event", "agent_record_decision",
        "agent_finish_operation", "agent_search_memory", "agent_get_operation", "agent_get_approval",
        "terraform_validate", "terraform_plan", "ansible_validate", "kubernetes_inspect", "docker_validate",
        "security_scan", "request_approval", "kubernetes_reliability", "aws_identity", "aws_inspect",
        "prometheus_query", "prometheus_inspect", "error_budget", "splunk_search",
        "cost_estimate", "gcp_identity", "gcp_inspect", "gcp_logs", "azure_identity", "azure_inspect",
    }  # fmt: skip
    assert all(tool.description and tool.annotations for tool in tools.values())
    # Codex may only show the first 512 characters while it decides whether to use a server.
    opening = agent.client.instructions[:512]
    assert "agent_get_guidance" in opening
    assert "approval" in opening


async def test_guidance_reports_workspaces(agent, workspace: Path) -> None:
    guidance = await agent("agent_get_guidance")
    assert guidance["approved_workspaces"] == [str(workspace)]
    assert "Skills" in guidance["guidance"]
    assert Path(shlex.split(guidance["terminal_command"])[0]).is_absolute()


async def test_skill_then_runbook_can_be_loaded(agent) -> None:
    assert "terraform" in [skill["name"] for skill in (await agent("agent_list_skills"))["skills"]]
    assert "State" in (await agent("agent_get_skill", name="terraform"))["content"]
    found = await agent("agent_search_knowledge", query="pod CrashLoopBackOff")
    path = next(match["path"] for match in found["matches"] if match["kind"] == "runbook")
    assert "OOMKilled" in (await agent("agent_get_document", path=path))["content"]


async def test_client_is_told_about_custom_runbooks(config: Config, tmp_path: Path) -> None:
    folder = tmp_path / "knowledge/runbooks/custom"
    folder.mkdir(parents=True)
    (folder / "queue.md").write_text("---\nname: queue\ndescription: Checkout queue backlog\n---\n\nCall team Blue.\n")
    (folder / "broken.md").write_text("no frontmatter")
    async with Client(build_server(config, Knowledge(tmp_path / "knowledge"))) as client:
        call = await client.call_tool("agent_search_knowledge", {"query": "checkout queue backlog"})
    found = call.structured_content
    assert [(match["path"], match["custom"]) for match in found["matches"]] == [("runbooks/custom/queue.md", True)]
    assert "broken.md" in found["unusable"][0]
    assert "unusable" in found["next_step"]


async def test_no_knowledge_leads_to_asking_the_human(agent) -> None:
    result = await agent("agent_search_knowledge", query="zookeeper quorum split-brain mainframe")
    assert result["matches"] == []
    assert "ask the user" in result["next_step"].lower()


async def test_operation_is_remembered_end_to_end(agent, workspace: Path) -> None:
    (workspace / "main.tf").write_text("a")
    (workspace / "old.tf").write_text("b")
    started = await agent(
        "agent_start_operation",
        workspace=str(workspace),
        request="Build the network for the shop",
        domains=["terraform", "cloud"],
    )
    operation_id = started["operation_id"]
    await agent("agent_get_skill", name="terraform")
    await agent(
        "agent_record_decision",
        question="Which region?",
        decision="eu-central-1",
        rationale="Customers are in Romania",
        decided_by="human",
    )
    await agent(
        "agent_record_event",
        type="command",
        summary="Applied the network plan",
        status="ok",
        reported_by="human",
        command="terraform apply tfplan",
        exit_code=0,
        resources=["aws_vpc.main"],
    )
    (workspace / "main.tf").write_text("changed")
    (workspace / "vpc.tf").write_text("new")
    (workspace / "old.tf").unlink()
    finished = await agent("agent_finish_operation", status="completed", summary="Network is in place")
    expected = {"main.tf": "modified", "old.tf": "deleted", "vpc.tf": "created"}
    assert {change["path"]: change["change"] for change in finished["file_changes"]} == expected
    assert "the report itself" in finished["next_step"]

    found = await agent("agent_search_memory", query="network shop")
    assert [operation["operation_id"] for operation in found["operations"]] == [operation_id]

    record = await agent("agent_get_operation", operation_id=operation_id)
    assert record["status"] == "completed"
    assert record["client"] == "test-client 1.0"
    assert record["domains"] == ["terraform", "cloud"]
    assert record["decisions"][0]["decision"] == "eu-central-1"
    assert {change["path"] for change in record["file_changes"]} == set(expected)
    origins = {event["tool"] or event["type"]: event["origin"] for event in record["events"]}
    assert origins == {"agent_get_skill": "observed", "command": "reported by human"}


async def test_the_model_cannot_present_a_report_as_an_observation_or_approval(agent, workspace: Path) -> None:
    await agent("agent_start_operation", workspace=str(workspace), request="x", domains=["other"])
    await agent.error("agent_record_event", type="note", summary="x", status="ok", reported_by="observed")
    await agent.error("agent_record_event", type="approval", summary="x", status="ok", reported_by="human")


async def test_secrets_never_reach_disk(agent, config: Config, workspace: Path) -> None:
    await agent(
        "agent_start_operation",
        workspace=str(workspace),
        request=f"Connect with DB_PASSWORD={SECRET}",
        domains=["security"],
    )
    await agent(
        "agent_record_event",
        type="command",
        summary=f"password: {SECRET}",
        status="error",
        reported_by="agent",
        command=f"mysql --password {SECRET}",
        resources=[f"postgres://app:{SECRET}@db/shop"],
    )
    await agent("agent_record_decision", decision=f"token={SECRET}", rationale=f"secret={SECRET}", decided_by="agent")
    await agent("agent_finish_operation", status="failed", summary=f"PASSWORD={SECRET}", follow_up=f"API_KEY={SECRET}")
    assert SECRET not in await agent.error("agent_get_skill", name=f"password={SECRET}")
    for file in config.data_dir.rglob("*"):
        if file.is_file():
            assert SECRET.encode() not in file.read_bytes(), file


async def test_work_outside_approved_workspaces_is_refused(agent, tmp_path: Path) -> None:
    message = await agent.error("agent_start_operation", workspace=str(tmp_path), request="x", domains=["other"])
    assert " workspace add " in message


async def test_newly_approved_workspace_works_without_a_restart(agent, config: Config, tmp_path: Path) -> None:
    (tmp_path / "new").mkdir()
    arguments = {"workspace": str(tmp_path / "new"), "request": "x", "domains": ["other"]}
    await agent.error("agent_start_operation", **arguments)
    save_config(config.model_copy(update={"workspaces": [tmp_path / "new"]}))
    await agent("agent_start_operation", **arguments)


async def test_recording_needs_an_open_operation(agent, workspace: Path) -> None:
    event = {"type": "note", "summary": "x", "status": "ok", "reported_by": "agent"}
    assert "operation_id" in await agent.error("agent_record_event", **event)
    started = await agent("agent_start_operation", workspace=str(workspace), request="x", domains=["other"])
    await agent("agent_finish_operation", status="completed", summary="done")
    message = await agent.error("agent_record_event", operation_id=started["operation_id"], **event)
    assert "already finished" in message


async def test_interrupted_operation_can_be_closed_from_another_client(agent, config: Config, workspace: Path) -> None:
    """Memory is shared, so work started in one client continues in another."""
    first = await agent("agent_start_operation", workspace=str(workspace), request="first", domains=["docker"])
    (workspace / "Dockerfile").write_text("FROM scratch")
    async with Client(build_server(config)) as other:
        arguments = {"workspace": str(workspace), "request": "second", "domains": ["docker"]}
        started = (await other.call_tool("agent_start_operation", arguments)).structured_content
        assert [o["operation_id"] for o in started["unfinished_operations"]] == [first["operation_id"]]
        closed = await other.call_tool(
            "agent_finish_operation",
            {"operation_id": first["operation_id"], "status": "cancelled", "summary": "Interrupted"},
        )
        assert closed.structured_content["file_changes"][0]["path"] == "Dockerfile"


async def test_failed_tool_calls_are_part_of_the_history(agent, workspace: Path) -> None:
    started = await agent("agent_start_operation", workspace=str(workspace), request="x", domains=["other"])
    await agent.error("agent_get_skill", name="nope")
    record = await agent("agent_get_operation", operation_id=started["operation_id"])
    assert [(event["tool"], event["status"]) for event in record["events"]] == [("agent_get_skill", "error")]


async def test_memory_can_be_filtered_without_a_query(agent, workspace: Path) -> None:
    for domain in ("terraform", "docker"):
        await agent("agent_start_operation", workspace=str(workspace), request=f"{domain} job", domains=[domain])
        await agent("agent_finish_operation", status="completed", summary="done")
    found = await agent("agent_search_memory", domain="docker", workspace=str(workspace))
    assert [operation["request"] for operation in found["operations"]] == ["docker job"]
    latest_first = await agent("agent_search_memory")
    assert [operation["request"] for operation in latest_first["operations"]] == [
        "docker job",
        "terraform job",
    ]
    assert (await agent("agent_search_memory", query="kubernetes"))["operations"] == []


async def test_git_details_and_ignored_files(agent, workspace: Path, git: Callable[..., None]) -> None:
    git(workspace, "init", "-b", "main")
    (workspace / ".gitignore").write_text("*.log\n")
    git(workspace, "add", ".")
    git(workspace, "commit", "-m", "first")
    first = git_info(workspace).commit
    git(workspace, "remote", "add", "origin", f"https://user:{SECRET}@example.com/shop.git")
    started = await agent("agent_start_operation", workspace=str(workspace), request="x", domains=["other"])
    (workspace / "debug.log").write_text("noise")
    (workspace / "app.py").write_text("print()")
    git(workspace, "add", ".")
    git(workspace, "commit", "-m", "work committed during the operation is still detected")
    finished = await agent("agent_finish_operation", status="completed", summary="done")
    assert [change["path"] for change in finished["file_changes"]] == ["app.py"]
    record = await agent("agent_get_operation", operation_id=started["operation_id"])
    assert record["branch"] == "main"
    assert (record["start_commit"], record["end_commit"]) == (first, git_info(workspace).commit)
    assert first != record["end_commit"]
    assert record["repository"] == "https://user:[REDACTED]@example.com/shop.git"


async def test_a_file_that_becomes_ignored_is_not_reported_as_deleted(
    agent, workspace: Path, git: Callable[..., None]
) -> None:
    (workspace / "debug.log").write_text("noise")
    await agent("agent_start_operation", workspace=str(workspace), request="x", domains=["other"])
    git(workspace, "init")
    (workspace / ".gitignore").write_text("*.log\n")
    finished = await agent("agent_finish_operation", status="completed", summary="done")
    assert finished["file_changes"] == [{"path": ".gitignore", "change": "created"}]


async def test_repository_config_cannot_run_code(agent, workspace: Path, git: Callable[..., None]) -> None:
    git(workspace, "init")
    marker = workspace.parent / "executed"
    git(workspace, "config", "core.fsmonitor", f"touch {marker}; false")
    await agent("agent_start_operation", workspace=str(workspace), request="x", domains=["other"])
    assert not marker.exists()


async def test_events_are_append_only(agent, config: Config, workspace: Path) -> None:
    await agent("agent_start_operation", workspace=str(workspace), request="x", domains=["other"])
    await agent("agent_record_event", type="note", summary="fact", status="ok", reported_by="agent")
    db = sqlite3.connect(config.db_path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE events SET output = 'something else'")
    db.close()


async def test_log_has_metadata_but_not_arguments(agent, config: Config) -> None:
    await agent("agent_search_knowledge", query="terraform state locking")
    entry = json.loads(config.log_path.read_text().splitlines()[-1])
    assert entry["tool"] == "agent_search_knowledge"
    assert entry["status"] == "ok"
    assert entry["duration_ms"] >= 0
    assert "locking" not in config.log_path.read_text()


async def test_data_files_are_private(agent, config: Config, workspace: Path) -> None:
    await agent("agent_start_operation", workspace=str(workspace), request="x", domains=["other"])
    for file in config.data_dir.rglob("*"):
        assert file.stat().st_mode & 0o077 == 0, file
