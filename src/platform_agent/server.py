"""The MCP server: one set of tools for every AI client."""

from pathlib import Path
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from pydantic import BaseModel, Field

from platform_agent import COMMAND, __version__
from platform_agent.config import Config
from platform_agent.knowledge import Document, Knowledge, Match
from platform_agent.memory.ledger import FinalStatus, Operation, OperationSummary
from platform_agent.security.workspace import resolve_workspace
from platform_agent.session import Domain, OperationId, Session
from platform_agent.tools.mcp import register_tools

INSTRUCTIONS = """\
Forge, the platform engineering agent for Terraform, Ansible, Kubernetes, Docker, cloud, security, CI/CD, \
SRE and observability work, for incidents, and for writing runbooks. Call agent_get_guidance first and follow it. \
Resolve knowledge as Skills, then Runbooks, then References, then ask the user. Call agent_start_operation \
before changing anything and agent_finish_operation at the end. Never invent infrastructure values, and get \
explicit human approval before any action with external or destructive effects."""


ConsultedFor = Annotated[
    str | None, Field(description="The open operation, so that its history shows what was consulted")
]


class Guidance(BaseModel):
    version: str
    guidance: str
    approved_workspaces: list[str]
    terminal_command: str
    """How the user starts platform-agent in a terminal. It is not on their PATH."""


class SkillInfo(BaseModel):
    name: str
    description: str


class SkillList(BaseModel):
    skills: list[SkillInfo]


class KnowledgeResult(BaseModel):
    matches: list[Match]
    uncovered_terms: list[str]
    unusable: list[str]
    next_step: str


class FinishedOperation(Operation):
    next_step: str


class StartedOperation(BaseModel):
    operation_id: str
    file_tracking: bool
    unfinished_operations: list[OperationSummary]
    next_step: str


class Recorded(BaseModel):
    operation_id: str
    recorded: Literal[True] = True


class MemoryResult(BaseModel):
    operations: list[OperationSummary]


def build_server(config: Config, knowledge: Knowledge | None = None) -> MCPServer:
    server = MCPServer("platform-agent", instructions=INSTRUCTIONS, version=__version__, log_level="WARNING")
    session = Session(server, config)
    library = knowledge or Knowledge()
    ledger, tool = session.ledger, session.tool

    @tool(read_only=True)
    def agent_get_guidance() -> Guidance:
        """Get the workflow and rules to follow, and the approved workspaces. Call this first."""
        return Guidance(
            version=__version__,
            guidance=Path(__file__).with_name("guidance.md").read_text(encoding="utf-8"),
            approved_workspaces=[str(path) for path in session.approved_workspaces()],
            terminal_command=COMMAND,
        )

    @tool(read_only=True)
    def agent_list_skills() -> SkillList:
        """List the available platform engineering skills and what each one covers."""
        return SkillList(skills=[SkillInfo(name=s.name, description=s.description) for s in library.skills()])

    @tool(read_only=True, consulted=lambda document: document.path)
    def agent_get_skill(
        name: Annotated[str, Field(description="For example: terraform")], operation_id: ConsultedFor = None
    ) -> Document:
        """Load a skill: how to do one kind of work well. Also lists its supporting documents."""
        return library.skill(name)

    @tool(read_only=True, consulted=lambda document: document.path)
    def agent_get_document(
        path: Annotated[str, Field(description="A path returned by agent_search_knowledge or a skill")],
        operation_id: ConsultedFor = None,
    ) -> Document:
        """Read a runbook, reference, supporting document or template in full. A template includes its files."""
        return library.document(path)

    @tool(read_only=True, consulted=lambda r: "Found: " + (", ".join(m.path for m in r.matches) or "nothing"))
    def agent_search_knowledge(
        query: Annotated[str, Field(description="Specific English technical keywords, such as an error message")],
        operation_id: ConsultedFor = None,
    ) -> KnowledgeResult:
        """Search skills, runbooks, references and templates. Reports words that no document covers.

        A custom match was written by the user's team for their own systems. It comes before general ones.
        """
        result = library.search(query)
        if not result.matches:
            step = (
                "Nothing relevant was found, which does not mean the action is safe. Try other keywords "
                "once. If there is still no answer, ask the user and record it with agent_record_decision."
            )
        else:
            step = "Read the relevant documents in order with agent_get_document before acting."
            if result.uncovered_terms:
                step += (
                    " No document mentions the uncovered terms. If they matter here, verify them against "
                    "official documentation or ask the user."
                )
        if result.unusable:
            step += " Tell the user about the custom runbooks listed as unusable, because one may be meant for this."
        return KnowledgeResult(**result.model_dump(), next_step=step)

    @tool(read_only=False)
    def agent_start_operation(
        ctx: Context,
        workspace: Annotated[str, Field(description="Absolute path of the project directory being worked on")],
        request: Annotated[str, Field(description="What the user asked for, without any secrets")],
        domains: Annotated[list[Domain], Field(min_length=1)],
    ) -> StartedOperation:
        """Start a recorded operation for a task. Its ID links later calls to it. Files that change are detected."""
        path = resolve_workspace(workspace, session.approved_workspaces())
        unfinished = ledger.recent(workspace=str(path), status="in_progress", limit=5)
        operation = ledger.start(path, request, domains, _client_name(ctx))
        return StartedOperation(
            operation_id=operation.operation_id,
            file_tracking=ledger.is_tracking_files(operation.operation_id),
            unfinished_operations=unfinished,
            next_step=f"Pass operation_id {operation.operation_id} to every call for this task, including those that "
            "read skills, runbooks and other documents. Calls without it are missing from the history.",
        )

    @tool(read_only=False)
    def agent_record_event(
        operation_id: OperationId,
        type: Literal["plan", "question", "command", "validation", "change", "rollback", "note"],
        summary: Annotated[str, Field(description="What happened and the result, without any secrets")],
        status: Literal["ok", "error", "skipped"],
        reported_by: Annotated[
            Literal["agent", "human"], Field(description="human when the user ran it or told you about it")
        ],
        domain: Domain | None = None,
        command: str | None = None,
        exit_code: int | None = None,
        resources: Annotated[
            list[str] | None, Field(description="Affected resources, contexts, images or files")
        ] = None,
    ) -> Recorded:
        """Record something this server cannot see: a command run elsewhere, a check, a plan or its result."""
        ledger.record_event(
            operation_id,
            type=type,
            status=status,
            origin="reported by human" if reported_by == "human" else "reported by agent",
            domain=domain,
            input=command,
            output=summary,
            exit_code=exit_code,
            resources=resources or [],
        )
        return Recorded(operation_id=operation_id)

    @tool(read_only=False)
    def agent_record_decision(
        operation_id: OperationId,
        decision: str,
        rationale: Annotated[str, Field(description="Why, including alternatives that were rejected")],
        decided_by: Literal["human", "agent"],
        question: Annotated[str | None, Field(description="The question that was put to the user")] = None,
    ) -> Recorded:
        """Record a technical decision, or the user's answer to a question. This does not grant approval."""
        ledger.record_decision(operation_id, decision, rationale, decided_by, question)
        return Recorded(operation_id=operation_id)

    @tool(read_only=False)
    def agent_finish_operation(
        operation_id: OperationId,
        status: FinalStatus,
        summary: Annotated[str, Field(description="The result, stating what was and was not verified")],
        follow_up: str | None = None,
    ) -> FinishedOperation:
        """Finish an operation and detect which workspace files were created, modified or deleted.

        The user does not see this record. Write the full result in your answer after this call.
        """
        operation = ledger.finish(operation_id, status, summary, follow_up)
        step = (
            "Your next message is the report itself, and the last thing the user reads. They have not seen this "
            "record. Put in it every finding with its place and evidence, what was not verified, and what they should "
            "do, in order. An announcement that the report follows is not a report."
        )
        return FinishedOperation(**operation.model_dump(), next_step=step)

    @tool(read_only=True)
    def agent_search_memory(
        query: Annotated[
            str | None, Field(description="Short keywords. Leave out to list the latest operations.")
        ] = None,
        workspace: str | None = None,
        domain: Domain | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> MemoryResult:
        """Find earlier operations from any client on this machine. This is history, not current state."""
        if workspace:
            workspace = str(Path(workspace).resolve())
        if query:
            return MemoryResult(operations=ledger.search(query, workspace, domain, limit))
        return MemoryResult(operations=ledger.recent(workspace, domain, limit))

    @tool(read_only=True)
    def agent_get_operation(operation_id: str) -> Operation:
        """Get one operation in full: request, decisions, events, changed files and result."""
        return ledger.get(operation_id)

    register_tools(session)
    return server


def _client_name(ctx: Context) -> str | None:
    params = ctx.session.client_params
    return f"{params.client_info.name} {params.client_info.version}".strip() if params else None
