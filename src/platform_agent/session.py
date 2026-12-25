"""What the MCP tools share: open operation, history, call log and safe errors."""

import functools
import json
import logging
import os
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, ParamSpec, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver import exceptions
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from platform_agent.config import Config, ConfigError, ensure_data_dir, load_config
from platform_agent.knowledge import KnowledgeError
from platform_agent.memory.ledger import Ledger, LedgerError
from platform_agent.sandbox import SandboxError
from platform_agent.security.approvals import ApprovalError, Approvals
from platform_agent.security.redaction import redact, redact_value
from platform_agent.security.workspace import WorkspaceError
from platform_agent.tools.report import ToolError
from platform_agent.tools.runner import Runner, ToolMissing
from platform_agent.tools.telemetry import Endpoint, find_source

Domain = Literal[
    "terraform", "ansible", "kubernetes", "docker", "cloud", "security",
    "cicd-gitops", "sre", "observability", "automation", "other",
]  # fmt: skip
# Always explicit. One client can work on several operations at once, so "the current one" would mix them up.
OperationId = Annotated[str, Field(description="From agent_start_operation, for the task that this call belongs to")]

P = ParamSpec("P")
R = TypeVar("R", bound=BaseModel)

# These have messages written for the model. Anything else is a defect and is not shown.
_EXPECTED = (
    ApprovalError, ConfigError, KnowledgeError, LedgerError, SandboxError, ToolError, ToolMissing, WorkspaceError,
)  # fmt: skip


class Session:
    def __init__(self, server: MCPServer, config: Config) -> None:
        ensure_data_dir(config)
        self.config = config
        self.ledger = Ledger(config.db_path)
        if config.memory_retention_days is not None:
            with suppress(LedgerError):  # an unusable database is reported by the first tool that needs it
                self.ledger.forget_unused(config.memory_retention_days)
        self.approvals = Approvals(config.db_path)
        self.runner = Runner(config.tools_dir / "bin", lambda: self.settings().sandbox)
        self._server = server
        self._log = _open_log(config)

    def approved_workspaces(self) -> list[Path]:
        # Read each time, so a workspace the user approves works without restarting the client.
        return self.settings().workspaces

    def settings(self) -> Config:
        return load_config(self.config.data_dir)

    def source(self, name: str, type: str) -> Endpoint:
        """A configured telemetry source, also read each time."""
        return find_source(self.settings(), name, type)

    def require_inside(self, operation_id: str, path: Path) -> None:
        """Work on a project belongs in an operation of that project."""
        workspace = self.ledger.open_workspace(operation_id)
        if not path.is_relative_to(workspace):
            raise WorkspaceError(
                f"Operation {operation_id} belongs to {workspace}, which does not contain {path}. "
                "Use the operation of that project, or start one."
            )

    def tool(
        self,
        *,
        read_only: bool,
        open_world: bool = False,
        domain: Domain | None = None,
        consulted: Callable[[Any], str] | None = None,
    ) -> Callable[[Callable[P, R]], Callable[P, R]]:
        """Register a tool with logging, safe errors and automatic history.

        consulted describes the result of a tool whose use should appear in the operation's events.
        Failures always appear there. Without an operation_id a call is only in the log.
        """

        def decorate(function: Callable[P, R]) -> Callable[P, R]:
            name = function.__name__

            @functools.wraps(function)
            def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
                started = time.monotonic()
                operation_id = str(kwargs.get("operation_id") or "")
                status, output = "error", "Unexpected error"
                try:
                    result = function(*args, **kwargs)
                    status, output = "ok", consulted(result) if consulted else ""
                    return result
                except _EXPECTED as error:
                    output = redact(str(error))
                    raise exceptions.ToolError(output) from error
                finally:
                    duration = round((time.monotonic() - started) * 1000)
                    entry = {"tool": name, "status": status, "duration_ms": duration}
                    entry["operation_id"] = operation_id or None
                    self._log.info("", extra={"entry": entry})
                    if operation_id and (consulted or status == "error"):
                        self._observe(operation_id, name, domain, status, output, duration)

            annotations = ToolAnnotations(read_only_hint=read_only, destructive_hint=False, open_world_hint=open_world)
            self._server.tool(annotations=annotations)(wrapper)
            return wrapper

        return decorate

    def perform(
        self,
        operation_id: str,
        *,
        tool: str,
        domain: Domain,
        input: str,
        work: Callable[[], R],
        describe: Callable[[R], tuple[str, Sequence[str]]],
    ) -> R:
        """Run a command for an open operation. Redact its result, then record what was observed."""
        started = time.monotonic()
        self.ledger.require_open(operation_id)
        result = work()
        result = type(result).model_validate(redact_value(result.model_dump()))
        output, resources = describe(result)
        self.ledger.record_event(
            operation_id,
            type="tool_call",
            status="ok",
            domain=domain,
            tool=tool,
            input=input,
            output=output,
            resources=resources,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        return result

    def _observe(
        self, operation_id: str, tool: str, domain: str | None, status: str, output: str, duration: int
    ) -> None:
        try:
            self.ledger.record_event(
                operation_id,
                type="tool_call",
                status=status,
                domain=domain,
                tool=tool,
                output=output,
                duration_ms=duration,
            )
        except LedgerError:
            # The operation does not exist, or was finished meanwhile, for example by another client.
            logging.getLogger(__name__).debug("Could not attach %s to %s", tool, operation_id)


class _JsonLine(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps({"at": datetime.now(UTC).isoformat(timespec="milliseconds"), **record.__dict__["entry"]})


def _open_log(config: Config) -> logging.Logger:
    """A log of tool calls. It holds metadata only, never arguments or results."""
    os.close(os.open(config.log_path, os.O_CREAT | os.O_APPEND, 0o600))
    log = logging.Logger("platform_agent.calls", level=config.log_level)
    handler = logging.FileHandler(config.log_path, encoding="utf-8")
    handler.setFormatter(_JsonLine())
    log.addHandler(handler)
    return log
