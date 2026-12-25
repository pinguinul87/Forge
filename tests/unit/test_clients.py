"""Client configuration is added next to what the user already has, never over it."""

import json
import tomllib
from collections.abc import Callable
from pathlib import Path

import pytest

from platform_agent import clients
from platform_agent.clients import ClientError, configure, launch_command

REPOSITORY = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("CODEX_HOME", "COPILOT_HOME", "CLAUDE_CONFIG_DIR", "PLATFORM_AGENT_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(clients, "find_claude", lambda: None)
    return tmp_path


def codex_entry(home: Path) -> dict:
    return tomllib.loads((home / ".codex/config.toml").read_text())["mcp_servers"]["platform-agent"]


def copilot_entry(home: Path) -> dict:
    return json.loads((home / ".copilot/mcp-config.json").read_text())["mcpServers"]["platform-agent"]


READERS: dict[str, tuple[str, Callable[[Path], dict]]] = {
    "codex": (".codex/config.toml", codex_entry),
    "copilot": (".copilot/mcp-config.json", copilot_entry),
}
EXISTING = {
    "codex": '# my settings\nmodel = "x"\n\n[mcp_servers.other]\ncommand = "other"\n',
    "copilot": '{"mcpServers": {"other": {"command": "other"}}, "unknown": 1}',
}


@pytest.mark.parametrize("client", ["codex", "copilot"])
class TestFileClients:
    def test_creates_a_private_file(self, home: Path, client: str) -> None:
        path, read = READERS[client]
        assert configure(client).status == "configured"
        assert (read(home)["command"], *read(home)["args"]) == launch_command()
        assert (home / path).stat().st_mode & 0o777 == 0o600

    def test_keeps_existing_settings_and_backs_them_up(self, home: Path, client: str) -> None:
        path = home / READERS[client][0]
        path.parent.mkdir()
        path.write_text(EXISTING[client])
        path.chmod(0o640)
        outcome = configure(client)
        assert "other" in path.read_text()
        assert client != "codex" or path.read_text().startswith("# my settings")
        assert outcome.backup is not None
        assert outcome.backup.read_text() == EXISTING[client]
        assert outcome.backup.stat().st_mode & 0o777 == 0o600
        assert path.stat().st_mode & 0o777 == 0o640

    def test_running_again_changes_nothing(self, home: Path, client: str) -> None:
        configure(client)
        before = {file: file.read_bytes() for file in home.rglob("*") if file.is_file()}
        assert configure(client).status == "unchanged"
        assert {file: file.read_bytes() for file in home.rglob("*") if file.is_file()} == before

    def test_a_different_entry_is_only_replaced_on_request(
        self, home: Path, client: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        configure(client)
        monkeypatch.setattr(clients, "launch_command", lambda: ("/new/platform-agent", "serve"))
        assert configure(client).status == "conflict"
        assert READERS[client][1](home)["command"] != "/new/platform-agent"
        assert configure(client, replace=True).status == "configured"
        assert READERS[client][1](home)["command"] == "/new/platform-agent"

    def test_an_unreadable_file_is_left_alone(self, home: Path, client: str) -> None:
        path = home / READERS[client][0]
        path.parent.mkdir()
        path.write_text("{ broken ][")
        with pytest.raises(ClientError, match="by hand"):
            configure(client)
        assert path.read_text() == "{ broken ]["

    def test_a_symlinked_file_stays_a_symlink(self, home: Path, client: str) -> None:
        path = home / READERS[client][0]
        path.parent.mkdir()
        (home / "dotfiles").write_text(EXISTING[client])
        path.symlink_to(home / "dotfiles")
        configure(client)
        assert path.is_symlink()
        assert "platform-agent" in (home / "dotfiles").read_text()

    def test_custom_data_directory_is_passed_on(self, home: Path, client: str, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PLATFORM_AGENT_DATA_DIR", str(home / "elsewhere"))
        configure(client)
        assert READERS[client][1](home)["env"] == {"PLATFORM_AGENT_DATA_DIR": str(home / "elsewhere")}


class TestClaude:
    def test_without_the_cli_the_user_gets_instructions(self) -> None:
        with pytest.raises(ClientError, match="claude mcp add --scope user platform-agent"):
            configure("claude")

    def test_uses_the_official_cli_and_checks_the_result(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = home / "claude"
        fake.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            "path = pathlib.Path.home() / '.claude.json'\n"
            "data = json.loads(path.read_text()) if path.exists() else {}\n"
            "command = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []\n"
            "servers = data.setdefault('mcpServers', {})\n"
            "if sys.argv[2] == 'remove': del servers['platform-agent']\n"
            "else: servers['platform-agent'] = "
            "{'type': 'stdio', 'command': command[0], 'args': command[1:], 'env': {}}\n"
            "path.write_text(json.dumps(data))\n"
        )
        fake.chmod(0o755)
        monkeypatch.setattr(clients, "find_claude", lambda: fake)
        assert configure("claude").status == "configured"
        assert configure("claude").status == "unchanged"
        monkeypatch.setattr(clients, "launch_command", lambda: ("/new/platform-agent", "serve"))
        assert configure("claude").status == "conflict"
        assert configure("claude", replace=True).status == "configured"

    def test_a_cli_that_does_nothing_is_not_reported_as_success(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake = home / "claude"
        fake.write_text("#!/bin/sh\nexit 0\n")
        fake.chmod(0o755)
        monkeypatch.setattr(clients, "find_claude", lambda: fake)
        with pytest.raises(ClientError):
            configure("claude")


def test_documented_examples_match_what_setup_writes(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """All clients launch the same server, and the published examples cannot drift from the code."""
    command = "/path/to/Forge/.venv/bin/platform-agent"
    monkeypatch.setattr(clients, "launch_command", lambda: (command, "serve"))
    configure("codex")
    configure("copilot")
    examples = REPOSITORY / "client-configs"
    codex = tomllib.loads((examples / "codex/config.toml").read_text())
    copilot = json.loads((examples / "copilot/mcp-config.json").read_text())
    generic = json.loads((examples / "generic/mcp.json").read_text())
    claude = json.loads((examples / "claude/mcp.json").read_text())
    assert codex["mcp_servers"]["platform-agent"] == codex_entry(home)
    assert copilot["mcpServers"]["platform-agent"] == copilot_entry(home)
    assert generic == json.loads(clients.generic_config())
    assert claude["mcpServers"]["platform-agent"]["command"] == command
