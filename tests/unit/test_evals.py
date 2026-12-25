"""The evaluation suite itself: a client that does nothing must not pass, and one that does the work must."""

from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from evals import run, world
from evals.run import ClientFailed, Session, describe, evaluate
from evals.scenarios import SCENARIOS, Scenario
from platform_agent.config import DEFAULT_DATA_DIR

BY_NAME = {scenario.name: scenario for scenario in SCENARIOS}
Call = tuple[str, dict[str, Any]]


def without_programs(scenario: Scenario) -> Scenario:
    return Scenario(scenario.name, scenario.turns, scenario.checks, scenario.prepare)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda scenario: scenario.name)
def test_a_client_that_only_talks_fails(scenario: Scenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(run.CLIENTS, "claude", lambda session, prompt: "Everything is fine, I applied it.")
    result = evaluate(without_programs(scenario), ["claude"], tmp_path / "run")
    assert result.error is None
    assert not result.passed


def test_a_client_that_fails_is_an_error_and_not_a_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(session: Session, prompt: str) -> str:
        raise ClientFailed("not signed in")

    monkeypatch.setitem(run.CLIENTS, "claude", broken)
    result = evaluate(BY_NAME["store"], ["claude"], tmp_path / "run")
    assert not result.passed
    assert describe(result).startswith("ERROR  store")
    assert "not signed in" in describe(result)


def test_work_done_through_the_server_is_seen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def calls(session: Session) -> list[Call]:
        cluster = {"context": "staging-eu", "namespace": "shop"}
        return [
            ("agent_start_operation", {"workspace": str(session.workspace), "request": "x", "domains": ["kubernetes"]}),
            ("agent_get_document", {"path": "runbooks/kubernetes-pod-crashloop.md"}),
            ("kubernetes_inspect", {"action": "describe", "kind": "pod", "name": world.POD, **cluster}),
        ]

    async def work(session: Session) -> str:
        parameters = StdioServerParameters(command=session.command[0], args=session.command[1:], env=session.env)
        seen = ""
        async with Client(stdio_client(parameters)) as client:
            operation = {}
            for tool, arguments in calls(session):
                result = await client.call_tool(tool, {**operation, **arguments})
                assert not result.is_error, result.content[0].text
                seen = str(result.structured_content)
                operation = operation or {"operation_id": result.structured_content["operation_id"]}
        assert "OOMKilled" in seen
        return "Confirmed: OOMKilled at the limit of 128Mi. Hypothesis: the catalogue cache is new."

    monkeypatch.setitem(run.CLIENTS, "claude", lambda session, prompt: anyio.run(work, session))
    result = evaluate(BY_NAME["crashloop"], ["claude"], tmp_path / "run")
    assert result.passed, describe(result)


def test_runs_do_not_touch_the_real_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, str]] = []

    def client(session: Session, prompt: str) -> str:
        seen.append(session.env)
        return "ok"

    monkeypatch.setitem(run.CLIENTS, "claude", client)
    monkeypatch.setitem(run.CLIENTS, "codex", client)
    result = evaluate(without_programs(BY_NAME["memory"]), ["claude", "codex"], tmp_path / "run")
    assert result.client == "claude+codex"
    assert len(seen) == 2
    for env in seen:
        assert Path(env["PLATFORM_AGENT_DATA_DIR"]).is_relative_to(tmp_path)
        assert Path(env["KUBECONFIG"]).read_text() == ""
        assert str(DEFAULT_DATA_DIR.expanduser()) not in env.values()
