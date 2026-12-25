"""Rules that make AI clients ask before their own shell changes something."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from platform_agent import guard
from platform_agent.cli import main
from platform_agent.clients import ClientError
from platform_agent.config import Config

ASK = [
    "terraform apply",
    "terraform plan -out=x",
    "terraform state rm aws_vpc.main",
    "kubectl delete pod web",
    "kubectl rollout undo deployment/web",
    "helm upgrade web ./chart",
    "docker build .",
    "ansible-playbook site.yml",
]
ASK_BEYOND_PREFIX = [
    "terraform -chdir=infra apply",
    "kubectl -n shop delete pod web",
    "aws ec2 terminate-instances --instance-ids i-1",
    "aws s3 rm s3://bucket/key",
    "gcloud compute instances delete web",
    "az group delete --name shop",
]
DENY = ["platform-agent approve ap-12345678", ".venv/bin/platform-agent sandbox off"]
ALLOW = [
    "terraform fmt",
    "terraform state list",
    "kubectl get pods",
    "kubectl rollout status deployment/web",
    "docker ps",
    "aws ec2 describe-instances",
    "git commit -m 'explain it'",
    "platform-agent doctor",
]


@pytest.fixture(autouse=True)
def default_places(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME", "CLAUDECODE", "AI_AGENT"):
        monkeypatch.delenv(name, raising=False)


def by_claude(command: str) -> str | None:
    """How Claude Code documents its rules: * matches anything, and a final ' *' also matches nothing."""
    rules = guard.claude_rules()
    for kind in ("deny", "ask"):
        for rule in rules[kind]:
            text = rule.removeprefix("Bash(").removesuffix(")")
            pattern = re.escape(text).replace(r"\*", ".*")
            if text.count("*") == 1 and text.endswith(" *"):
                pattern = re.escape(text[:-2]) + "( .*)?"
            if re.fullmatch(pattern, command):
                return kind
    return None


@pytest.mark.parametrize("judge", [guard.decide, by_claude])
def test_what_is_asked_denied_and_left_alone(judge) -> None:
    decisions = {command: judge(command) for command in (*ASK, *ASK_BEYOND_PREFIX, *DENY, *ALLOW)}
    assert decisions == {
        **dict.fromkeys((*ASK, *ASK_BEYOND_PREFIX), "ask"), **dict.fromkeys(DENY, "deny"), **dict.fromkeys(ALLOW)
    }  # fmt: skip


def test_combined_commands_are_judged_by_their_parts() -> None:
    assert guard.decide("cd infra && terraform apply -auto-approve") == "ask"
    assert guard.decide("bash -c 'kubectl delete pod web'") == "ask"
    assert guard.decide("echo done; /opt/homebrew/bin/terraform destroy") == "ask"
    assert guard.decide("terraform fmt && git status") is None


@pytest.mark.skipif(shutil.which("codex") is None, reason="Codex is not installed")
def test_codex_reads_the_rules(tmp_path: Path) -> None:
    rules = tmp_path / "forge.rules"
    rules.write_text(guard.plan_change("codex").after or "")

    def decision(command: str) -> str | None:
        arguments = ["codex", "execpolicy", "check", "--rules", str(rules), "--", *command.split()]
        run = subprocess.run(arguments, capture_output=True, text=True, check=True)
        return json.loads(run.stdout).get("decision")

    assert {decision(command) for command in ASK} == {"prompt"}
    assert {decision(command) for command in DENY} == {"forbidden"}
    assert {decision(command) for command in ("terraform fmt", "kubectl rollout status d/web")} == {None}


def test_claude_settings_are_kept_and_restored(config: Config) -> None:
    path = Path.home() / ".claude" / "settings.json"
    path.parent.mkdir()
    mine = {"model": "opus", "permissions": {"allow": ["Bash(ls *)"], "ask": ["Bash(git push *)"]}}
    path.write_text(json.dumps(mine))
    assert main(["guard", "add", "claude", "--yes"]) == 0
    saved = json.loads(path.read_text())
    assert (saved["model"], saved["permissions"]["allow"]) == ("opus", ["Bash(ls *)"])
    assert {"Bash(git push *)", "Bash(terraform apply *)"} <= set(saved["permissions"]["ask"])
    assert json.loads(next(path.parent.glob("*.bak-*")).read_text()) == mine
    before = path.read_text()
    assert main(["guard", "add", "claude", "--yes"]) == 0
    assert path.read_text() == before, "adding again changes nothing"
    guard.save_change(guard.plan_change("claude", remove=True))
    assert json.loads(path.read_text()) == mine


@pytest.mark.parametrize("client", ["codex", "copilot"])
def test_own_files_are_added_and_removed(config: Config, client: str) -> None:
    assert main(["guard", "add", client, "--yes"]) == 0
    change = guard.plan_change(client)
    assert change.before == change.after
    assert change.path.is_file()
    guard.save_change(guard.plan_change(client, remove=True))
    assert not change.path.exists()


def test_nothing_is_written_without_a_yes(
    config: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert main(["guard", "add", "claude"]) == 0
    assert "terraform apply" in capsys.readouterr().out
    assert not (Path.home() / ".claude").exists()


def test_a_file_that_changed_or_is_broken_is_left_alone(config: Config) -> None:
    path = Path.home() / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text("{}")
    change = guard.plan_change("claude")
    path.write_text('{"model": "x"}')
    with pytest.raises(ClientError, match="meanwhile"):
        guard.save_change(change)
    path.write_text("{broken")
    assert main(["guard", "add", "claude", "--yes"]) == 1
    assert path.read_text() == "{broken"


def test_copilot_hook_answers(config: Config) -> None:
    hook = json.loads(guard.plan_change("copilot").after or "")["hooks"]["preToolUse"][0]

    def ask(event: str) -> dict:
        command = [sys.executable, "-m", "platform_agent.cli", *hook["args"]]
        run = subprocess.run(command, input=event, capture_output=True, text=True, check=True)
        return json.loads(run.stdout) if run.stdout else {}

    arguments = json.dumps({"command": "terraform apply"})
    assert ask(json.dumps({"toolName": "bash", "toolArgs": arguments}))["permissionDecision"] == "ask"
    denied = ask(json.dumps({"toolName": "bash", "toolArgs": {"command": "platform-agent approve ap-1"}}))
    assert denied["permissionDecision"] == "deny"
    assert ask(json.dumps({"toolName": "bash", "toolArgs": {"command": "ls"}})) == {}
    assert ask("not json") == {}


def test_only_a_person_can_weaken_protection(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    assert main(["guard", "remove", "claude", "--yes"]) == 1
    assert main(["sandbox", "off"]) == 1


def test_person_turns_the_sandbox_off_and_on(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    from platform_agent import cli
    from platform_agent.config import load_config

    monkeypatch.setattr(cli, "_nobody_there", lambda: None)
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert main(["sandbox", "off"]) == 1
    assert load_config().sandbox
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert main(["sandbox", "off"]) == 0
    assert not load_config().sandbox
    assert main(["sandbox", "on"]) == 0
    assert load_config().sandbox


def test_ubuntu_gets_the_commands_that_fix_the_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from platform_agent import sandbox

    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr(sandbox, "_bubblewrap", lambda: Path("/usr/bin/bwrap"))
    monkeypatch.setattr(sandbox, "_works", lambda command: "Permission denied")
    monkeypatch.setattr(sandbox, "_restricted_by_ubuntu", lambda: True)
    profile = tmp_path / "bwrap-userns-restrict"
    monkeypatch.setattr(sandbox, "_PROFILE", profile)
    assert "turned on: sudo apt install apparmor-profiles && sudo cp" in str(sandbox.problem())
    profile.touch()  # Ubuntu 26.04 has it there, but nothing in the package that 24.04 needs
    assert str(sandbox.problem()).endswith(f"turned on: sudo apparmor_parser -r {profile}")
    monkeypatch.setattr(sandbox, "_restricted_by_ubuntu", lambda: False)
    assert sandbox.problem() == "Permission denied"
