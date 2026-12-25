"""Register this MCP server with AI clients.

Every client launches the same command. Existing files are backed up, other settings are kept, and an
entry that differs from ours is replaced only on request.
"""

import json
import os
import shutil
import stat
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import tomlkit
from tomlkit.exceptions import TOMLKitError

from platform_agent import EXECUTABLE
from platform_agent.config import DEFAULT_DATA_DIR, data_dir, write_private

NAME = "platform-agent"
CODEX_TOOL_TIMEOUT = 900
CLIENTS = ("claude", "codex", "copilot")
LABELS = {"claude": "Claude Code", "codex": "OpenAI Codex", "copilot": "GitHub Copilot (CLI and VS Code)"}

Entry = dict[str, Any]


class ClientError(Exception):
    """The client could not be configured. The message tells the user what to do."""


@dataclass
class Outcome:
    status: Literal["configured", "unchanged", "conflict"]
    path: Path
    backup: Path | None = None


def launch_command() -> tuple[str, str]:
    """The absolute command every client runs. Clients do not share the user's shell PATH."""
    return EXECUTABLE, "serve"


def server_entry() -> Entry:
    command, *args = launch_command()
    entry: Entry = {"command": command, "args": args}
    if data_dir() != DEFAULT_DATA_DIR.expanduser():
        entry["env"] = {"PLATFORM_AGENT_DATA_DIR": str(data_dir())}
    return entry


def generic_config() -> str:
    """The mcpServers format that most other MCP clients accept."""
    return json.dumps({"mcpServers": {NAME: server_entry()}}, indent=2)


def config_path(client: str) -> Path:
    home = Path.home()
    if client == "claude":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or home) / ".claude.json"
    if client == "codex":
        return Path(os.environ.get("CODEX_HOME") or home / ".codex") / "config.toml"
    return Path(os.environ.get("COPILOT_HOME") or home / ".copilot") / "mcp-config.json"


def current_entry(client: str) -> Entry | None:
    """Return the entry the client has for this server, if any."""
    path = config_path(client)
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        return None
    try:
        text = path.read_text(encoding="utf-8")
        data = tomllib.loads(text) if client == "codex" else json.loads(text)
        entry = data.get("mcp_servers" if client == "codex" else "mcpServers", {}).get(NAME)
    except (ValueError, AttributeError) as error:
        raise ClientError(f"{path} could not be read ({error}). {_manual(client)}") from error
    return dict(entry) if entry is not None else None


def lacks_timeout(client: str, entry: Entry) -> bool:
    """Codex stops a tool after 60 seconds by default, which is too short for a plan or an image build."""
    return client == "codex" and "tool_timeout_sec" not in entry


def is_current(entry: Entry) -> bool:
    wanted = server_entry()
    return bool(
        entry.get("command") == wanted["command"]
        and list(entry.get("args") or []) == wanted["args"]
        and dict(entry.get("env") or {}) == wanted.get("env", {})
    )


def configure(client: str, replace: bool = False) -> Outcome:
    path = config_path(client)
    existing = current_entry(client)
    if existing is not None:
        if is_current(existing):
            if not lacks_timeout(client, existing):
                return Outcome("unchanged", path)
        elif not replace:
            return Outcome("conflict", path)
    if client == "claude":
        return _configure_claude(path, existing is not None)
    return _edit_file(path, _codex_edit if client == "codex" else _copilot_edit)


def find_claude() -> Path | None:
    """Find the Claude Code CLI, including the copy bundled with the VS Code extension."""
    home = Path.home()
    if found := shutil.which("claude"):
        return Path(found)
    candidates = [home / ".local/bin/claude", home / ".claude/local/claude"]
    extensions = home.glob(".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude")
    candidates += sorted(extensions, key=lambda path: path.stat().st_mtime, reverse=True)
    return next((path for path in candidates if os.access(path, os.X_OK)), None)


def _configure_claude(path: Path, exists: bool) -> Outcome:
    # Claude Code rewrites this file while it runs, so changes go through its own CLI.
    cli = find_claude()
    if cli is None:
        raise ClientError(f"The Claude Code CLI was not found. {_manual('claude')}")
    backup = _back_up(path)
    if exists:
        _run_claude(cli, "mcp", "remove", "--scope", "user", NAME)
    entry = server_entry()
    env = [part for key, value in entry.get("env", {}).items() for part in ("--env", f"{key}={value}")]
    _run_claude(cli, "mcp", "add", "--scope", "user", NAME, *env, "--", entry["command"], *entry["args"])
    written = current_entry("claude")
    if written is None or not is_current(written):
        raise ClientError(f"Claude Code did not save the server. {_manual('claude')}")
    return Outcome("configured", path, backup)


def _run_claude(cli: Path, *args: str) -> None:
    try:
        subprocess.run(
            [str(cli), *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError as error:
        raise ClientError(f"Claude Code refused: {error.stderr.strip()} {_manual('claude')}") from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ClientError(f"Claude Code could not be run ({error}). {_manual('claude')}") from error


def _codex_edit(text: str) -> str:
    document = tomlkit.parse(text)
    servers = document.setdefault("mcp_servers", tomlkit.table(is_super_table=True))
    entry = servers.setdefault(NAME, tomlkit.table())
    entry.pop("env", None)
    entry.update(server_entry())
    entry.setdefault("tool_timeout_sec", CODEX_TOOL_TIMEOUT)
    return tomlkit.dumps(document)


def _copilot_edit(text: str) -> str:
    data = json.loads(text) if text.strip() else {}
    entry = data.setdefault("mcpServers", {}).setdefault(NAME, {"type": "local", "tools": ["*"]})
    entry.pop("env", None)
    entry.update(server_entry())
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _edit_file(path: Path, edit: Callable[[str], str]) -> Outcome:
    path = path.resolve()  # keep a symlink into a dotfiles repository intact
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    client = "codex" if edit is _codex_edit else "copilot"
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    try:
        content = edit(path.read_text(encoding="utf-8") if path.exists() else "")
    except (ValueError, AttributeError, TypeError, TOMLKitError) as error:
        raise ClientError(f"{path} could not be edited ({error}). {_manual(client)}") from error
    backup = _back_up(path)
    write_private(path, content)
    path.chmod(mode)
    return Outcome("configured", path, backup)


def _back_up(path: Path) -> Path | None:
    if not path.exists():
        return None
    # These files can hold tokens for other servers, so the copy is private from the start.
    backup = path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S-%f}")
    write_private(backup, path.read_text(encoding="utf-8"))
    return backup


def _manual(client: str) -> str:
    command = " ".join(f'"{part}"' if " " in part else part for part in launch_command())
    if client == "claude":
        return f"Add it by hand with: claude mcp add --scope user {NAME} -- {command}"
    return f"Add the server by hand. It is started with: {command}. See client-configs/{client}/."
