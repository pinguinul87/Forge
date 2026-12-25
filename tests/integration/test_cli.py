"""The commands a person runs in a terminal."""

import json
import re
import shutil
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from platform_agent import cli, clients
from platform_agent.cli import main
from platform_agent.config import Config, load_config
from platform_agent.knowledge import KNOWLEDGE_ROOT, Knowledge
from platform_agent.memory.db import connect
from platform_agent.memory.ledger import Ledger
from platform_agent.security.approvals import Approvals
from platform_agent.tools.runner import Runner


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("PLATFORM_AGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(clients, "find_claude", lambda: None)


@pytest.mark.anyio
async def test_the_launch_command_given_to_clients_starts_a_working_server(config: Config) -> None:
    command, *args = clients.launch_command()
    env = {"PLATFORM_AGENT_DATA_DIR": str(config.data_dir)}
    async with Client(StdioServerParameters(command=command, args=args, env=env)) as client:
        result = await client.call_tool("agent_list_skills", {})
        assert len(result.structured_content["skills"]) == 10


def test_workspace_commands(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["workspace", "add", str(workspace)]) == 0
    assert main(["workspace", "add", str(workspace)]) == 0
    assert load_config().workspaces == [workspace.resolve()]
    assert main(["workspace", "list"]) == 0
    assert str(workspace.resolve()) in capsys.readouterr().out
    assert main(["workspace", "remove", str(workspace)]) == 0
    assert load_config().workspaces == []


def test_removing_a_deleted_workspace_works(workspace: Path) -> None:
    main(["workspace", "add", str(workspace)])
    workspace.rmdir()
    assert main(["workspace", "remove", str(workspace)]) == 0
    assert load_config().workspaces == []


def test_errors_are_short_and_have_an_exit_code(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["workspace", "add", "/"]) == 1
    captured = capsys.readouterr()
    assert "too broad" in captured.err
    assert "Traceback" not in captured.err


def test_setup_is_unattended_with_flags_and_repeatable(workspace: Path, tmp_path: Path) -> None:
    arguments = ["setup", "--yes", "--workspace", str(workspace), "--client", "codex", "--client", "copilot"]
    assert main(arguments) == 0
    config = tmp_path / "home/.codex/config.toml"
    first = config.read_bytes()
    assert main(arguments) == 0
    assert config.read_bytes() == first
    assert load_config().workspaces == [workspace.resolve()]


def test_setup_without_a_terminal_does_not_touch_clients(tmp_path: Path) -> None:
    assert main(["setup", "--yes"]) == 0
    # Asking gcloud and az for their version creates folders of their own.
    created = {path.name for path in (tmp_path / "home").iterdir()}
    assert created.isdisjoint({".claude.json", ".claude", ".codex", ".copilot"})


@pytest.mark.parametrize("rules", ["", "y"])
def test_setup_asks_and_accepts_defaults(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rules: str
) -> None:
    answers = iter([str(workspace), "", "y", "", rules, ""])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert main(["setup"]) == 0
    assert (tmp_path / "home/.codex/config.toml").exists()
    assert (tmp_path / "home/.codex/rules/forge.rules").exists() == bool(rules)
    assert not (tmp_path / "home/.copilot").exists()


def test_doctor_reports_checks_and_inactive_tools(
    config: Config, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Runner, "find", lambda self, name: None)
    assert main(["doctor", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    checks = {check["name"]: check["status"] for check in report["checks"]}
    assert checks["MCP server"] == "ok"
    assert checks["Knowledge base"] == "ok"
    trivy = next(tool for tool in report["tools"] if tool["name"] == "trivy")
    assert trivy["version"] is None
    assert trivy["purpose"]


def test_doctor_fails_on_a_broken_config(config: Config, capsys: pytest.CaptureFixture[str]) -> None:
    config.path.write_text("workspaces = 3")
    assert main(["doctor"]) == 1
    assert "config.toml" in capsys.readouterr().out


def test_doctor_detects_open_permissions(config: Config, capsys: pytest.CaptureFixture[str]) -> None:
    config.data_dir.chmod(0o755)
    assert main(["doctor"]) == 1
    assert "chmod" in capsys.readouterr().out


def test_memory_commands(config: Config, workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    operation = Ledger(config.db_path).start(workspace, "Build the shop", ["terraform"], client=None)
    assert main(["memory", "list"]) == 0
    assert operation.operation_id in capsys.readouterr().out
    assert main(["memory", "show", operation.operation_id]) == 0
    assert json.loads(capsys.readouterr().out)["request"] == "Build the shop"
    assert main(["memory", "delete", operation.operation_id, "--yes"]) == 0
    assert main(["memory", "show", operation.operation_id]) == 1


def test_memory_stats_and_retention(
    config: Config, workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = Ledger(config.db_path)
    operation = ledger.start(workspace, "x", ["terraform"], "codex 1").operation_id
    ledger.record_event(operation, type="tool_call", status="error", tool="terraform_plan", duration_ms=1500)
    assert main(["memory", "stats"]) == 0
    printed = capsys.readouterr().out
    assert "codex 1 1" in printed
    assert re.search(r"terraform_plan +1 +1 +0 +1\.5s +1\.5s", printed)

    assert main(["memory", "retention"]) == 0
    assert "kept" in capsys.readouterr().out
    assert main(["memory", "retention", "0"]) == 1
    with connect(config.db_path) as db:
        db.execute("UPDATE operations SET started_at = '2020-01-01'")
        db.execute("DELETE FROM events")
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    assert main(["memory", "retention", "30"]) == 1
    assert (load_config().memory_retention_days, len(ledger.recent())) == (None, 1)
    monkeypatch.setattr("builtins.input", lambda _prompt: "y")
    assert main(["memory", "retention", "30"]) == 0
    assert (load_config().memory_retention_days, len(ledger.recent())) == (30, 0)
    assert main(["memory", "retention", "forever"]) == 0
    assert load_config().memory_retention_days is None


@pytest.fixture
def custom(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the knowledge base, so that tests do not write to the real one."""
    root = tmp_path / "knowledge"
    folder = root / "runbooks/custom"
    folder.mkdir(parents=True)
    shutil.copytree(KNOWLEDGE_ROOT / "templates/custom-runbook", root / "templates/custom-runbook")
    monkeypatch.setattr("platform_agent.cli.KNOWLEDGE_ROOT", root)
    for name in cli._AGENT_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    return folder


def test_runbook_from_new_to_used(custom: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["runbook", "list"]) == 0
    assert "No custom runbooks" in capsys.readouterr().out
    assert main(["runbook", "new", "queue-backlog"]) == 0
    assert main(["runbook", "new", "queue-backlog"]) == 1, "never overwrites"
    assert main(["runbook", "new", "../escape"]) == 1
    file = custom / "queue-backlog.md"
    knowledge = Knowledge(tmp_path / "knowledge")
    assert len(knowledge.unusable()) == 1
    capsys.readouterr()
    main(["runbook", "list"])
    assert "unfinished" in capsys.readouterr().out

    file.write_text(re.sub(r"<TODO [^>]*>", "a value that someone wrote", file.read_text()))
    main(["runbook", "list"])
    assert capsys.readouterr().out == "queue-backlog.md: ok\n"
    assert [d.name for d in knowledge.documents() if d.custom] == ["queue-backlog"]


def test_draft_is_added_only_by_a_person_who_saw_it(
    custom: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = tmp_path / "queue-backlog.md"
    main(["runbook", "new", "queue-backlog"])
    text = re.sub(r"<TODO [^>]*>", "a value that someone wrote", (custom / "queue-backlog.md").read_text())
    (custom / "queue-backlog.md").unlink()
    add, target = ["runbook", "add", str(draft)], custom / "queue-backlog.md"

    draft.write_text(text.replace("## Rollback", "## Undo"))
    assert main(add) == 1
    assert "missing sections: Rollback" in capsys.readouterr().err
    draft.write_text(text + "\x1b[2Jhidden\n")
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    assert main(add) == 1
    assert "\\x1b[2Jhidden" in capsys.readouterr().out
    assert not target.exists()

    draft.write_text(text + "Use password=hunter2hunter2\n")
    capsys.readouterr()
    assert main(add) == 1
    assert "may contain a secret" in capsys.readouterr().out
    draft.write_text(text)
    monkeypatch.setattr("builtins.input", lambda _prompt: "y")
    monkeypatch.setenv("CLAUDECODE", "1")
    assert main(add) == 1
    assert "Only a person" in capsys.readouterr().err
    monkeypatch.delenv("CLAUDECODE")
    assert main(add) == 0
    assert target.read_text() == text
    assert main(add) == 1
    assert main([*add, "--replace"]) == 0


def test_doctor_names_a_custom_runbook_that_is_not_used(
    config: Config, custom: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    main(["runbook", "new", "queue-backlog"])
    monkeypatch.setattr("platform_agent.doctor.Knowledge", lambda: Knowledge(tmp_path / "knowledge"))
    monkeypatch.setattr(Runner, "find", lambda self, name: None)
    assert main(["doctor"]) == 0
    assert re.search(r"warning +Knowledge base: .*queue-backlog\.md: unfinished", capsys.readouterr().out)


def test_terraform_variables_are_allowed_only_by_a_person(
    config: Config, custom: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add = ["terraform-env", "add", "CLOUDFLARE_API_TOKEN"]
    monkeypatch.setenv("CODEX_CI", "1")
    assert main(add) == 1
    monkeypatch.delenv("CODEX_CI")
    assert main(["terraform-env", "add", "CLOUDFLARE_*"]) == 1
    assert load_config().terraform_env == []
    assert main(add) == 0
    assert main(add) == 0, "adding it twice is harmless"
    assert load_config().terraform_env == ["CLOUDFLARE_API_TOKEN"]
    capsys.readouterr()
    main(["terraform-env", "list"])
    assert capsys.readouterr().out == "CLOUDFLARE_API_TOKEN\n"
    assert main(["terraform-env", "remove", "CLOUDFLARE_API_TOKEN"]) == 0
    assert main(["terraform-env", "remove", "CLOUDFLARE_API_TOKEN"]) == 1


def test_approval_screen_says_who_runs_it(
    config: Config, custom: Path, workspace: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    operation = Ledger(config.db_path).start(workspace, "x", ["docker"], None).operation_id
    texts = {"action": "Build", "environment": "desktop", "command": "docker build .", "impact": "i", "rollback": "r"}
    request = Approvals(config.db_path).permission(operation, scope="s", **texts)
    monkeypatch.setattr("builtins.input", lambda _prompt: "desktop")
    assert main(["approve", request.approval_id]) == 0
    printed = capsys.readouterr().out
    assert "its server runs this" in printed
    assert "according to the agent" not in printed
    assert "run this yourself" not in printed
