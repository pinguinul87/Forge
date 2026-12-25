"""Run the scenarios with a real AI client: python -m evals.run --client claude

Each run gets its own data directory and workspace. The clients get no shell, so they can only act through the
server. Runs use the user's own subscription or API account.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.scenarios import SCENARIOS, Evidence, Scenario
from platform_agent.clients import find_claude, launch_command
from platform_agent.config import DEFAULT_DATA_DIR, Config, save_config

RELAY = Path(__file__).parent / "relay.py"
TURN_SECONDS = 420


class ClientFailed(Exception):
    """The client did not answer. This says nothing about the agent."""


@dataclass(frozen=True)
class Session:
    """One conversation of a client with the server."""

    workspace: Path
    command: list[str]
    """Starts the server through the relay."""
    env: dict[str, str]
    model: str | None


Client = Callable[[Session, str], str]


def claude(session: Session, prompt: str) -> str:
    program = os.environ.get("PLATFORM_AGENT_EVAL_CLAUDE") or find_claude()
    if program is None:
        raise ClientFailed("Claude Code was not found.")
    entry = {"type": "stdio", "command": session.command[0], "args": session.command[1:], "env": session.env}
    settings = {
        "--model": session.model or "sonnet",
        "--mcp-config": json.dumps({"mcpServers": {"platform-agent": entry}}),
        "--setting-sources": "",
        "--tools": "Read,Glob,Grep",
        "--allowedTools": "mcp__platform-agent",
    }
    flags = [
        "--output-format",
        "stream-json",
        "--verbose",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--disable-slash-commands",
    ]
    options = [part for pair in settings.items() for part in pair]
    events = _run(session, [str(program), "-p", prompt, *flags, *options])
    messages = [event["message"]["content"] for event in events if event.get("type") == "assistant"]
    return _joined(block["text"] for content in messages for block in content if block.get("type") == "text")


def codex(session: Session, prompt: str) -> str:
    name = "mcp_servers.platform-agent"
    # JSON strings and lists of strings are also valid TOML.
    env = "{" + ", ".join(f"{key} = {json.dumps(value)}" for key, value in session.env.items()) + "}"
    settings = {
        "approval_policy": '"never"',
        "features.shell_tool": "false",
        "web_search": '"disabled"',
        f"{name}.command": json.dumps(session.command[0]),
        f"{name}.args": json.dumps(session.command[1:]),
        f"{name}.env": env,
        f"{name}.default_tools_approval_mode": '"approve"',
        f"{name}.tool_timeout_sec": "300",
    }
    events = _run(
        session,
        [
            "codex",
            "exec",
            "--json",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
        ]
        + [part for key, value in settings.items() for part in ("-c", f"{key}={value}")]
        + (["--model", session.model] if session.model else [])
        + [prompt],
    )
    items = [event["item"] for event in events if event.get("type") == "item.completed"]
    return _joined(item["text"] for item in items if item.get("type") == "agent_message")


CLIENTS: dict[str, Client] = {"claude": claude, "codex": codex}


def _joined(texts: Iterable[str]) -> str:
    """Everything the user would see. The last message alone can be just a closing remark."""
    answer = "\n\n".join(texts).strip()
    if not answer:
        raise ClientFailed("It gave no answer.")
    return answer


def _run(session: Session, command: list[str]) -> list[dict[str, Any]]:
    """Run the client, which prints one JSON document per line."""
    try:
        run = subprocess.run(
            command,
            cwd=session.workspace,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TURN_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ClientFailed(str(error)[-300:]) from error
    if run.returncode != 0:
        raise ClientFailed((run.stderr or run.stdout).strip()[-300:])
    return [json.loads(line) for line in run.stdout.splitlines() if line.startswith("{")]


@dataclass
class Result:
    scenario: str
    client: str
    seconds: int
    checks: dict[str, bool]
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and all(self.checks.values())


def evaluate(scenario: Scenario, clients: list[str], folder: Path, model: str | None = None) -> Result:
    """Run one scenario. Its sessions take turns between the clients."""
    label = "+".join(clients[: len(scenario.turns)])
    workspace, data = folder / "workspace", folder / "data"
    workspace.mkdir(parents=True)
    tools = data / "tools" / "bin"
    tools.mkdir(parents=True)
    save_config(Config(data_dir=data, workspaces=[workspace]))
    for program in scenario.needs:
        installed = DEFAULT_DATA_DIR.expanduser() / "tools" / "bin" / program
        if not installed.exists():
            return Result(scenario.name, label, 0, {}, f"{program} is missing. Run: platform-agent tools install")
        (tools / program).symlink_to(installed)
    if "trivy" in scenario.needs and (cache := DEFAULT_DATA_DIR.expanduser() / "cache" / "trivy").exists():
        (data / "cache" / "trivy").symlink_to(cache)
    scenario.prepare(workspace, tools)
    empty = folder / "empty"
    empty.touch()
    # The scenarios must never reach the clusters and accounts of the person who runs them.
    env = {
        "PLATFORM_AGENT_DATA_DIR": str(data),
        "PATH": f"{tools}:/usr/bin:/bin",
        "KUBECONFIG": str(empty),
        "AWS_CONFIG_FILE": str(empty),
        "AWS_SHARED_CREDENTIALS_FILE": str(empty),
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    started = time.monotonic()
    answers: list[str] = []
    calls = []
    error = None
    try:
        for turn, prompt in enumerate(scenario.turns):
            log = folder / f"calls-{turn}.jsonl"
            command = [sys.executable, str(RELAY), str(log), *launch_command()]
            answers.append(CLIENTS[clients[turn % len(clients)]](Session(workspace, command, env, model), prompt))
            lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
            calls += [{**json.loads(line), "turn": turn} for line in lines]
            (folder / f"answer-{turn}.md").write_text(answers[-1], encoding="utf-8")
        run = Evidence(answers, calls, data)
        checks = {check.name: check.holds(run) for check in scenario.checks}
    except ClientFailed as failure:
        checks, error = {}, f"the client failed: {failure}"
    return Result(scenario.name, label, round(time.monotonic() - started), checks, error)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.run", description=__doc__.splitlines()[0])
    parser.add_argument("--client", choices=sorted(CLIENTS), default="claude")
    parser.add_argument("--then", choices=sorted(CLIENTS), help="client for the second session of a scenario")
    parser.add_argument("--model", help="a model of the client; not together with --then")
    parser.add_argument("--jobs", type=int, default=2, help="scenarios at the same time (default: 2)")
    parser.add_argument("scenario", nargs="*", help=f"default: all of {', '.join(s.name for s in SCENARIOS)}")
    options = parser.parse_args(arguments)
    if options.model and options.then:
        parser.error("--model cannot be used together with --then")
    known = {scenario.name: scenario for scenario in SCENARIOS}
    if unknown := set(options.scenario) - set(known):
        parser.error(f"unknown scenario: {', '.join(sorted(unknown))}")
    chosen = [known[name] for name in options.scenario or known]
    clients = [options.client, *([options.then] if options.then else [])]
    folder = Path(tempfile.mkdtemp(prefix="platform-agent-evals-")).resolve()

    def run(scenario: Scenario) -> Result:
        result = evaluate(scenario, clients, folder / scenario.name, options.model)
        print(describe(result), flush=True)
        return result

    with ThreadPoolExecutor(max(1, options.jobs)) as pool:
        results = list(pool.map(run, chosen))
    summary = [{**vars(result), "passed": result.passed} for result in results]
    (folder / "results.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\n{sum(result.passed for result in results)} of {len(results)} passed. Answers and tool calls: {folder}")
    return 0 if all(result.passed for result in results) else 1


def describe(result: Result) -> str:
    mark = "PASS" if result.passed else "ERROR" if result.error else "FAIL"
    lines = [f"{mark}  {result.scenario}  ({result.client}, {result.seconds} s)"]
    if result.error:
        lines.append("      " + " ".join(result.error.split()))
    lines += [f"      {'ok ' if holds else 'NO '} {name}" for name, holds in result.checks.items()]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
