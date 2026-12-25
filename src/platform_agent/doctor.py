"""Diagnose the installation without revealing sensitive values."""

import sqlite3
import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from typing import Literal

import anyio
from mcp import Client, StdioServerParameters
from pydantic import BaseModel

from platform_agent import COMMAND, clients, sandbox
from platform_agent.config import Config, ConfigError, data_dir, load_config
from platform_agent.knowledge import Knowledge, KnowledgeError
from platform_agent.security.redaction import redact
from platform_agent.tools import prometheus, splunk
from platform_agent.tools.report import ToolError
from platform_agent.tools.runner import Runner, ToolMissing
from platform_agent.tools.telemetry import Endpoint, read_credential

Status = Literal["ok", "warning", "error"]

_TOOLS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("terraform", ("version",), "Terraform validation and plans"),
    ("tofu", ("version",), "OpenTofu, as an alternative to Terraform"),
    ("ansible", ("--version",), "Ansible syntax and check mode"),
    ("kubectl", ("version", "--client"), "Kubernetes inspection"),
    ("docker", ("--version",), "Image builds and inspection"),
    ("aws", ("--version",), "AWS identity and read-only queries"),
    ("gcloud", ("--version",), "GCP identity and read-only queries"),
    ("az", ("version",), "Azure identity and read-only queries"),
    ("trivy", ("--version",), "Image, filesystem and configuration scanning"),
    ("gitleaks", ("version",), "Secret detection"),
    ("tflint", ("--version",), "Terraform linting"),
    ("ansible-lint", ("--version",), "Ansible linting"),
    ("shellcheck", ("--version",), "Shell script linting"),
    ("hadolint", ("--version",), "Dockerfile linting"),
)


class Check(BaseModel):
    name: str
    status: Status
    detail: str


class Tool(BaseModel):
    name: str
    purpose: str
    version: str | None


class Report(BaseModel):
    checks: list[Check]
    tools: list[Tool]

    @property
    def healthy(self) -> bool:
        return all(check.status != "error" for check in self.checks)


def diagnose() -> Report:
    checks = [
        Check(name="Python", status="ok", detail=f"{sys.version.split()[0]} at {sys.executable}"),
        _knowledge(),
    ]
    try:
        config = load_config()
    except ConfigError as error:
        checks.append(Check(name="Configuration", status="error", detail=str(error)))
    else:
        checks += [_configuration(config), _permissions(config), _sandbox(config), _memory(config), _server()]
    checks += [_client(client) for client in clients.CLIENTS]
    checks += _sources()
    runner = Runner(data_dir() / "tools" / "bin")
    with ThreadPoolExecutor() as pool:
        tools = list(pool.map(lambda tool: _tool(runner, *tool), _TOOLS))
    return Report(checks=checks, tools=tools)


def _knowledge() -> Check:
    try:
        documents, unusable = Knowledge().documents(), Knowledge().unusable()
    except KnowledgeError as error:
        return Check(name="Knowledge base", status="error", detail=str(error))
    if not documents:
        return Check(name="Knowledge base", status="error", detail="No skills or runbooks were found.")
    custom = sum(document.custom for document in documents)
    detail = f"{len(documents)} documents, {custom} of them custom runbooks"
    if unusable:
        return Check(name="Knowledge base", status="warning", detail=f"{detail}. Not used: {'; '.join(unusable)}")
    return Check(name="Knowledge base", status="ok", detail=detail)


def _configuration(config: Config) -> Check:
    name = "Configuration"
    if not config.path.exists():
        return Check(name=name, status="warning", detail=f"{config.path} does not exist. Run setup.")
    if not config.workspaces:
        detail = f"No approved workspace. Run: {COMMAND} workspace add <path>"
        return Check(name=name, status="warning", detail=detail)
    if missing := [str(path) for path in config.workspaces if not path.is_dir()]:
        return Check(name=name, status="warning", detail=f"Missing workspaces: {', '.join(missing)}")
    return Check(name=name, status="ok", detail=f"{len(config.workspaces)} approved workspaces")


def _permissions(config: Config) -> Check:
    paths = [config.data_dir, config.path, config.db_path, config.log_path]
    paths += [config.credential_path(name) for name in config.sources]
    exposed = [path for path in paths if path.exists() and stat.S_IMODE(path.stat().st_mode) & 0o077]
    if exposed:
        fix = "; ".join(f'chmod go-rwx "{path}"' for path in exposed)
        return Check(name="Permissions", status="error", detail=f"Other users can read agent data. Run: {fix}")
    return Check(name="Permissions", status="ok", detail=f"{config.data_dir} is private")


def _sandbox(config: Config) -> Check:
    name = "Sandbox"
    if not config.sandbox:
        detail = f"Off, so code of your projects can do what you can do. To turn it on: {COMMAND} sandbox on"
        return Check(name=name, status="warning", detail=detail)
    if reason := sandbox.problem():
        detail = f"Terraform and Ansible checks will not run, because {reason}."
        return Check(name=name, status="warning", detail=detail)
    return Check(name=name, status="ok", detail="Isolates code of your projects during checks")


def _memory(config: Config) -> Check:
    if not config.db_path.exists():
        return Check(name="Memory", status="ok", detail="Empty. Created with the first operation.")
    try:
        with closing(sqlite3.connect(f"{config.db_path.as_uri()}?mode=ro", uri=True, timeout=10)) as db:
            result = db.execute("PRAGMA quick_check").fetchone()[0]
            count = db.execute("SELECT count(*) FROM operations").fetchone()[0]
    except sqlite3.Error as error:
        return Check(name="Memory", status="error", detail=f"{config.db_path}: {error}")
    if result != "ok":
        return Check(name="Memory", status="error", detail=f"{config.db_path} is damaged: {result}")
    return Check(name="Memory", status="ok", detail=f"{count} operations")


def _server() -> Check:
    """Start the server exactly as a client would, and list its tools."""

    async def count_tools() -> int:
        command, *args = clients.launch_command()
        env = {"PLATFORM_AGENT_DATA_DIR": str(data_dir())}
        with anyio.fail_after(30):
            async with Client(StdioServerParameters(command=command, args=args, env=env)) as client:
                return len((await client.list_tools()).tools)

    try:
        return Check(name="MCP server", status="ok", detail=f"Starts, with {anyio.run(count_tools)} tools")
    except Exception as error:  # any failure here is the finding
        detail = f"Does not start: {error!r}. Try: {' '.join(clients.launch_command())}"
        return Check(name="MCP server", status="error", detail=detail)


def _client(client: str) -> Check:
    name = clients.LABELS[client]
    try:
        entry = clients.current_entry(client)
    except (clients.ClientError, OSError) as error:
        return Check(name=name, status="warning", detail=str(error))
    if entry is None:
        return Check(name=name, status="ok", detail=f"Not configured. To add: {COMMAND} client add {client}")
    if not clients.is_current(entry):
        detail = f"Points to a different installation. To fix: {COMMAND} client add {client} --replace"
        return Check(name=name, status="warning", detail=detail)
    if clients.lacks_timeout(client, entry):
        detail = f"Long-running tools will be cut off. To fix: {COMMAND} client add {client}"
        return Check(name=name, status="warning", detail=detail)
    return Check(name=name, status="ok", detail="Configured")


def _sources() -> list[Check]:
    try:
        config = load_config()
    except ConfigError:
        return []  # already reported
    if not config.sources:
        detail = f"None, so metrics and logs cannot be read. To add one: {COMMAND} source add --help"
        return [Check(name="Telemetry sources", status="ok", detail=detail)]

    def check(name: str) -> Check:
        source = config.sources[name]
        module = prometheus if source.type == "prometheus" else splunk
        try:
            answer = module.check(Endpoint(name, source, read_credential(config, name)))
        except ToolError as error:
            return Check(name=f"Source {name}", status="warning", detail=redact(str(error)))
        return Check(name=f"Source {name}", status="ok", detail=answer)

    with ThreadPoolExecutor() as pool:
        return list(pool.map(check, config.sources))


def _tool(runner: Runner, name: str, args: tuple[str, ...], purpose: str) -> Tool:
    try:
        result = runner.run(name, *args, timeout=15)
        lines = [line.strip() for line in (result.stdout or result.stderr).splitlines() if line.strip()]
        version = next((line for line in lines if any(char.isdigit() for char in line)), "installed")
    except ToolMissing:
        return Tool(name=name, purpose=purpose, version=None)
    return Tool(name=name, purpose=purpose, version=version[:80])


def render(report: Report) -> str:
    marks = {"ok": "ok     ", "warning": "warning", "error": "ERROR  "}
    lines = ["Checks"]
    lines += [f"  {marks[check.status]}  {check.name}: {check.detail}" for check in report.checks]
    lines += ["", "Tools found"]
    lines += [f"  {tool.name}: {tool.version}" for tool in report.tools if tool.version] or ["  none"]
    lines += ["", f"Not installed. Their checks are inactive. To install most of them: {COMMAND} tools install"]
    lines += [f"  {tool.name}: {tool.purpose}" for tool in report.tools if not tool.version] or ["  none"]
    return "\n".join(lines)
