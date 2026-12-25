"""Rules of the execution tools that must hold whatever the external program does."""

import json
import os
import re
import shlex
from pathlib import Path

import pytest

from platform_agent import cli
from platform_agent.cli import main
from platform_agent.config import Config

pytestmark = pytest.mark.anyio

POD = {
    "kind": "Pod",
    "metadata": {
        "name": "web",
        "managedFields": [1],
        "annotations": {"kubectl.kubernetes.io/last-applied-configuration": "value: hunter2xyz"},
    },
    "spec": {"containers": [{"env": [{"name": "DB_PASSWORD", "value": "hunter2xyz"}, {"name": "MODE", "value": "a"}]}]},
}


@pytest.fixture
def kubectl(config: Config, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Records its arguments, and answers like kubectl would."""
    folder = config.tools_dir / "bin"
    folder.mkdir()
    calls = folder / "calls"
    (folder / "pod.json").write_text(json.dumps(POD))
    script = folder / "kubectl"
    script.write_text(
        f'#!/bin/sh\necho "$@" >> "{calls}"\ncase "$*" in\n'
        "  'config current-context') echo kind-dev ;;\n"
        "  'config get-contexts --output=name') printf 'kind-dev\\narn:aws:eks:eu-central-1:1:cluster/prod\\n' ;;\n"
        "  *gone*) echo '[pod/gone/main] unable to retrieve container logs for containerd://1' ;;\n"
        f"  *--output=json*) cat '{folder}/pod.json' ;;\n  *) echo ok ;;\nesac\n"
    )
    script.chmod(0o755)
    # First, because some machines have a real kubectl in /usr/bin.
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    monkeypatch.setattr("platform_agent.tools.runner.EXTRA_DIRS", ())
    return calls


@pytest.mark.usefixtures("operation")
class TestKubernetes:
    async def test_context_must_be_named(self, agent, kubectl: Path) -> None:
        listed = await agent("kubernetes_inspect", action="contexts")
        assert "cluster/prod" in listed["output"]
        message = await agent.error("kubernetes_inspect", action="get", kind="pods")
        assert "kind-dev" in message
        await agent.error("kubernetes_inspect", action="get", kind="pods", context="other")

    @pytest.mark.parametrize("kind", ["secret", "Secrets", "secrets.v1.", "pods,secrets", "secret/x", "-o"])
    async def test_secrets_cannot_be_read(self, agent, kubectl: Path, kind: str) -> None:
        for action in ("get", "describe"):
            await agent.error(
                "kubernetes_inspect", action=action, context="kind-dev", namespace="a", kind=kind, name="x"
            )
        assert "secret" not in kubectl.read_text().lower()

    @pytest.mark.parametrize("field", ["name", "namespace", "container", "selector", "since"])
    async def test_values_cannot_become_options(self, agent, kubectl: Path, field: str) -> None:
        arguments = {"action": "logs", "context": "kind-dev", "namespace": "a", "name": "web", field: "--as=admin;x"}
        await agent.error("kubernetes_inspect", **arguments)
        assert "admin" not in kubectl.read_text()

    async def test_single_object_hides_secret_values(self, agent, kubectl: Path) -> None:
        result = await agent(
            "kubernetes_inspect", action="get", context="kind-dev", namespace="shop", kind="pod", name="web"
        )
        assert "hunter2xyz" not in result["output"]
        assert "MODE" in result["output"]
        assert "managedFields" not in result["output"]

    async def test_a_missing_log_is_not_mistaken_for_a_log(self, agent, kubectl: Path) -> None:
        base = {"action": "logs", "context": "kind-dev", "namespace": "shop"}
        result = await agent("kubernetes_inspect", name="gone", previous=True, **base)
        assert "previous=false" in result["note"]
        assert (await agent("kubernetes_inspect", name="web", **base))["note"] is None

    async def test_only_reading_commands_are_sent(self, agent, kubectl: Path) -> None:
        base = {"context": "kind-dev", "namespace": "shop"}
        await agent("kubernetes_inspect", action="get", kind="pods", **base)
        await agent("kubernetes_inspect", action="describe", kind="pod", name="web", **base)
        await agent("kubernetes_inspect", action="logs", name="web", previous=True, **base)
        await agent("kubernetes_inspect", action="events", **base)
        await agent("kubernetes_inspect", action="rollout_status", kind="deployment", name="web", **base)
        verbs = {line.split()[2] for line in kubectl.read_text().splitlines() if line.startswith("--context")}
        assert verbs == {"get", "describe", "logs", "rollout"}


async def test_nothing_runs_for_a_finished_operation(agent, kubectl: Path, operation: str) -> None:
    await agent("agent_finish_operation", status="completed", summary="done")
    message = await agent.error("kubernetes_inspect", action="contexts", operation_id=operation)
    assert "already finished" in message
    assert not kubectl.exists(), "the program must not start when the result cannot be recorded"


async def test_tools_need_an_open_operation(agent, workspace: Path) -> None:
    for tool in ("terraform_validate", "security_scan", "docker_validate"):
        assert "operation_id" in await agent.error(tool, directory=str(workspace))
    assert "operation_id" in await agent.error("kubernetes_inspect", action="contexts")


@pytest.mark.usefixtures("operation")
async def test_missing_scanners_are_visible_and_never_count_as_passed(
    agent, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr("platform_agent.tools.runner.EXTRA_DIRS", ())
    report = await agent("security_scan", directory=str(workspace))
    assert not report["passed"]
    assert {check["status"] for check in report["checks"]} == {"skipped"}
    assert "tools install trivy" in json.dumps(report)


REQUEST = {
    "action": "Scale web to 5",
    "environment": "staging",
    "command": "kubectl scale deployment/web --replicas=5",
    "impact": "More pods",
    "rollback": "Scale back to 3",
    "risk": "R2",
}


class TestApproval:
    @pytest.fixture(autouse=True)
    def terminal(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in cli._AGENT_VARIABLES:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)

    @pytest.fixture
    async def approval_id(self, agent, operation) -> str:
        return (await agent("request_approval", **REQUEST))["approval"]["approval_id"]

    async def test_no_mcp_tool_can_decide(self, agent) -> None:
        names = {tool.name for tool in (await agent.client.list_tools()).tools}
        assert not [name for name in names if "approve" in name or "deny" in name or "apply" in name]

    async def test_person_approves_by_typing_the_environment(
        self, agent, approval_id: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr("builtins.input", lambda _: "yes")
        assert main(["approve", approval_id]) == 1
        assert (await agent("agent_get_approval", approval_id=approval_id))["approval"]["status"] == "pending"
        monkeypatch.setattr("builtins.input", lambda _: "staging")
        assert main(["approve", approval_id]) == 0
        assert REQUEST["command"] in capsys.readouterr().out
        state = await agent("agent_get_approval", approval_id=approval_id)
        assert state["approval"]["status"] == "approved"

    async def test_person_learns_how_to_run_a_program_that_only_the_agent_has(
        self, approval_id: str, config: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        installed = config.tools_dir / "bin"
        installed.mkdir(parents=True, exist_ok=True)
        for name in ("kubectl", "trivy"):
            (installed / name).write_text("#!/bin/sh\n")
            (installed / name).chmod(0o755)
        monkeypatch.setenv("PATH", str(config.data_dir))  # some systems have kubectl in /usr/bin
        monkeypatch.setattr("builtins.input", lambda _: "staging")
        assert main(["approve", approval_id]) == 0
        printed = capsys.readouterr().out
        assert "kubectl is not on the PATH of this terminal" in printed
        assert "trivy" not in printed
        path = re.search(r'^  export PATH="\$PATH":(.+)$', printed, re.MULTILINE)
        assert path and shlex.split(path[1]) == [str(installed)]

    async def test_denial(self, agent, approval_id: str) -> None:
        assert main(["deny", approval_id]) == 0
        state = await agent("agent_get_approval", approval_id=approval_id)
        assert "Do not carry out" in state["next_step"]

    async def test_programs_cannot_approve(
        self, approval_id: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr("builtins.input", lambda _: "staging")
        monkeypatch.setenv("CLAUDECODE", "1")
        assert main(["approve", approval_id]) == 1
        monkeypatch.delenv("CLAUDECODE")
        monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
        assert main(["approve", approval_id]) == 1
        assert "Only a person" in capsys.readouterr().err

    async def test_request_cannot_hide_text_on_the_terminal(
        self, agent, operation, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        hidden = {**REQUEST, "command": "kubectl delete ns prod\r\x1b[2Kkubectl get pods\u202e"}
        approval_id = (await agent("request_approval", **hidden))["approval"]["approval_id"]
        monkeypatch.setattr("builtins.input", lambda _: "no")
        main(["approve", approval_id])
        shown = capsys.readouterr().out
        assert "kubectl delete ns prod" in shown
        assert not {"\r", "\x1b", "\u202e"} & set(shown)

    async def test_waiting_requests_are_listed(self, approval_id: str, capsys: pytest.CaptureFixture[str]) -> None:
        assert main(["approvals"]) == 0
        assert approval_id in capsys.readouterr().out
        assert os.environ
