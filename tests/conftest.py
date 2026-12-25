import os
import subprocess
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from mcp import Client
from mcp.types import Implementation

from platform_agent.config import Config, save_config
from platform_agent.security.approvals import Approvals
from platform_agent.server import build_server


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def private_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Many programs write logs and caches to the home directory, even when asked for their version."""
    # Docker keeps the address of its server there.
    monkeypatch.setenv("DOCKER_CONFIG", os.environ.get("DOCKER_CONFIG", str(Path.home() / ".docker")))
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """For tests of the sandbox."""
    # Like a real one, not below /tmp, which is replaced as a whole on Linux.
    with TemporaryDirectory(dir="/var/tmp") as folder:
        monkeypatch.setenv("HOME", folder)
        yield Path(folder)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "shop"
    path.mkdir()
    return path


@pytest.fixture
def config(tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    config = Config(data_dir=tmp_path / "data", workspaces=[workspace])
    monkeypatch.setenv("PLATFORM_AGENT_DATA_DIR", str(config.data_dir))
    save_config(config)
    return config


@pytest.fixture
def git() -> Callable[..., None]:
    def run(cwd: Path, *args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, *args], cwd=cwd, check=True, capture_output=True)

    return run


class Agent:
    """Calls tools the way an AI client does, and unwraps the structured result.

    Like a client, it remembers the operation it started, and passes its ID to the tools that need one.
    """

    def __init__(self, client: Client) -> None:
        self.client = client
        self.operation: str | None = None
        self._takes_operation: set[str] = set()

    async def _call(self, tool: str, arguments: dict[str, Any]) -> Any:
        if not self._takes_operation:
            tools = (await self.client.list_tools()).tools
            self._takes_operation = {t.name for t in tools if "operation_id" in t.input_schema["properties"]}
        if tool in self._takes_operation and self.operation:
            arguments = {"operation_id": self.operation, **arguments}
        result = await self.client.call_tool(tool, arguments)
        if tool == "agent_start_operation" and not result.is_error:
            self.operation = result.structured_content["operation_id"]
        return result

    async def __call__(self, tool: str, **arguments: Any) -> Any:
        result = await self._call(tool, arguments)
        assert not result.is_error, result.content[0].text
        return result.structured_content

    async def error(self, tool: str, **arguments: Any) -> str:
        result = await self._call(tool, arguments)
        assert result.is_error, f"{tool} was expected to fail"
        return str(result.content[0].text)


@pytest.fixture
async def agent(config: Config) -> AsyncIterator[Agent]:
    client_info = Implementation(name="test-client", version="1.0")
    async with Client(build_server(config), client_info=client_info) as client:
        yield Agent(client)


TOOLS = Path(os.environ.get("PLATFORM_AGENT_TEST_TOOLS", "~/.platform-engineering-agent/tools/bin")).expanduser()


@pytest.fixture(scope="session")
def scanner_database(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Shared, so that Trivy downloads its database once per test run."""
    return tmp_path_factory.mktemp("trivy")


@pytest.fixture
def real_tools(config: Config, scanner_database: Path) -> Path:
    """Use the programs installed by `platform-agent tools install`, not imitations of them."""
    if not (TOOLS / "terraform").exists():
        pytest.skip("run `platform-agent tools install` first")
    (config.tools_dir / "bin").symlink_to(TOOLS)
    (config.cache_dir / "trivy").symlink_to(scanner_database)
    return TOOLS


@pytest.fixture
def approve(config: Config) -> Callable[[], None]:
    """Decide like a user in a terminal: approve the only request that waits."""

    def decide() -> None:
        approvals = Approvals(config.db_path)
        (request,) = approvals.pending()
        approvals.decide(request.approval_id, "approved", "alex")

    return decide


@pytest.fixture
async def operation(agent: Agent, workspace: Path) -> str:
    started = await agent("agent_start_operation", workspace=str(workspace), request="test", domains=["other"])
    return str(started["operation_id"])
