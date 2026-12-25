"""Several tasks at the same time, in one client or several, never mix their history."""

from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client

from platform_agent.config import Config, save_config
from platform_agent.memory.ledger import Ledger
from platform_agent.server import build_server

pytestmark = [pytest.mark.anyio, pytest.mark.security]
TASKS = 6
ROUNDS = 8


async def call(client: Client, tool: str, **arguments: Any) -> Any:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content[0].text
    return result.structured_content


@pytest.fixture
def projects(config: Config, tmp_path: Path) -> list[Path]:
    folders = [tmp_path / f"project-{number}" for number in range(TASKS)]
    for folder in folders:
        folder.mkdir()
    save_config(config.model_copy(update={"workspaces": folders}))
    return folders


@pytest.mark.parametrize("shared_client", [True, False])
async def test_parallel_operations_keep_their_own_history(
    config: Config, projects: list[Path], shared_client: bool
) -> None:
    operations: dict[int, str] = {}
    started = anyio.Event()

    async def work(client: Client, number: int) -> None:
        start = await call(
            client, "agent_start_operation", workspace=str(projects[number]), request=f"{number}", domains=["other"]
        )
        mine = operations[number] = start["operation_id"]
        if len(operations) == TASKS:
            started.set()
        await started.wait()  # every operation is open before the first one records something
        for step in range(ROUNDS):
            text = f"task {number} step {step}"
            event = {"type": "note", "summary": text, "status": "ok", "reported_by": "agent"}
            await call(client, "agent_record_event", operation_id=mine, **event)
            await call(client, "agent_get_skill", operation_id=mine, name="docker")
            decision = {"decision": text, "rationale": "x", "decided_by": "agent"}
            await call(client, "agent_record_decision", operation_id=mine, **decision)
        (projects[number] / f"made-by-{number}").write_text("x")
        await call(client, "agent_finish_operation", operation_id=mine, status="completed", summary=f"done {number}")

    async with anyio.create_task_group() as group:
        if shared_client:
            async with Client(build_server(config)) as client, anyio.create_task_group() as inner:
                for number in range(TASKS):
                    inner.start_soon(work, client, number)
        else:

            async def alone(number: int) -> None:
                async with Client(build_server(config)) as client:
                    await work(client, number)

            for number in range(TASKS):
                group.start_soon(alone, number)

    ledger = Ledger(config.db_path)
    assert len(set(operations.values())) == TASKS
    for number, operation_id in operations.items():
        record = ledger.get(operation_id)
        expected = [f"task {number} step {step}" for step in range(ROUNDS)]
        assert [event.output for event in record.events if event.type == "note"] == expected
        assert sum(event.tool == "agent_get_skill" for event in record.events) == ROUNDS
        assert [decision.decision for decision in record.decisions] == expected
        assert record.summary == f"done {number}"
        assert [change.path for change in record.file_changes or []] == [f"made-by-{number}"]


async def test_every_recording_tool_needs_an_operation(config: Config) -> None:
    async with Client(build_server(config)) as client:
        tools = {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}
    without = {name for name, schema in tools.items() if "operation_id" not in schema.get("required", [])}
    assert without == {
        "agent_get_guidance", "agent_list_skills", "agent_get_skill", "agent_get_document", "agent_search_knowledge",
        "agent_start_operation", "agent_search_memory", "agent_get_approval",
    }  # fmt: skip


async def test_reading_without_an_operation_is_attached_to_none(agent, operation: str, config: Config) -> None:
    result = await agent.client.call_tool("agent_get_skill", {"name": "docker"})
    assert not result.is_error
    assert Ledger(config.db_path).get(operation).events == []


async def test_tool_cannot_work_on_the_project_of_another_operation(config: Config, projects: list[Path]) -> None:
    async with Client(build_server(config)) as client:
        first, _second = [
            (await call(client, "agent_start_operation", workspace=str(p), request="x", domains=["other"]))[
                "operation_id"
            ]
            for p in projects[:2]
        ]
        calls = {
            "terraform_validate": {},
            "terraform_plan": {"environment": "dev"},
            "ansible_validate": {"playbook": "x.yml"},
            "docker_validate": {},
            "security_scan": {},
            "kubernetes_reliability": {},
        }
        for tool, arguments in calls.items():
            here = {"directory": str(projects[1]), "operation_id": first, **arguments}
            result = await client.call_tool(tool, here)
            assert result.is_error, tool
            assert "belongs to" in result.content[0].text, tool


async def test_unknown_operation_is_refused(agent, operation: str) -> None:
    event = {"type": "note", "summary": "x", "status": "ok", "reported_by": "agent"}
    assert "No operation" in await agent.error("agent_record_event", operation_id="op-20260101-00000000", **event)
