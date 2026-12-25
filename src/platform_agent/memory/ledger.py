"""The operations ledger: what was done, why, and with what result.

This is history, not the current state of any infrastructure. Every string is redacted here, at the
only point where data enters the database.
"""

import json
import secrets
import shutil
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from platform_agent.knowledge import search_terms
from platform_agent.memory.db import SchemaError, connect
from platform_agent.security.approvals import Approval, approval_from_row, file_checksum
from platform_agent.security.redaction import clean, redact_value
from platform_agent.snapshot import FileChange, compare, git_info, take_snapshot

Origin = Literal["observed", "reported by agent", "reported by human"]
FinalStatus = Literal["completed", "failed", "cancelled"]


class LedgerError(Exception):
    """The ledger cannot do what was asked. Safe to show to the model."""


class OperationSummary(BaseModel):
    operation_id: str
    started_at: str
    ended_at: str | None
    status: str
    workspace: str
    domains: list[str]
    request: str
    summary: str | None


class Event(BaseModel):
    event_id: int
    at: str
    type: str
    origin: str
    status: str
    domain: str | None
    tool: str | None
    input: str | None
    output: str | None
    exit_code: int | None
    resources: list[str]
    duration_ms: int | None


class Decision(BaseModel):
    at: str
    question: str | None
    decision: str
    rationale: str
    decided_by: str


class Artifact(BaseModel):
    artifact_id: int
    kind: str
    path: str
    checksum: str | None
    detail: dict[str, Any] | None


class Operation(OperationSummary):
    repository: str | None
    branch: str | None
    start_commit: str | None
    end_commit: str | None
    """The commit checked out when the operation finished. Different from the start when work was committed."""
    client: str | None
    follow_up: str | None
    file_changes: list[FileChange] | None
    """None means that changes could not be tracked, or that the operation is still in progress."""
    events: list[Event]
    decisions: list[Decision]
    artifacts: list[Artifact]
    approvals: list[Approval]


class Ledger:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._artifacts = path.parent / "artifacts"

    def start(self, workspace: Path, request: str, domains: Sequence[str], client: str | None) -> OperationSummary:
        now = datetime.now(UTC)
        operation_id = f"op-{now:%Y%m%d}-{secrets.token_hex(4)}"
        git = git_info(workspace)
        snapshot = take_snapshot(workspace)
        request = clean(request) or ""
        with self._connect() as db:
            _insert(
                db,
                "operations",
                operation_id=operation_id,
                started_at=now.isoformat(timespec="milliseconds"),
                status="in_progress",
                workspace=str(workspace),
                repository=clean(git.repository),
                branch=clean(git.branch),
                start_commit=git.commit,
                client=clean(client),
                domains=json.dumps(list(domains)),
                request=request,
                files_tracked=snapshot is not None,
                snapshot=json.dumps(snapshot) if snapshot is not None else None,
            )
            _index(db, operation_id, workspace.name, git.repository, request, *domains)
            return _summary(self._row(db, operation_id))

    def finish(self, operation_id: str, status: FinalStatus, summary: str, follow_up: str | None) -> Operation:
        with self._connect() as db:
            row = self._open_row(db, operation_id)
        workspace = Path(row["workspace"])
        after = take_snapshot(workspace) if row["snapshot"] and workspace.is_dir() else None
        changes = compare(workspace, json.loads(row["snapshot"]), after) if after is not None else None
        commit = git_info(workspace).commit if workspace.is_dir() else None
        with self._connect() as db:
            self._open_row(db, operation_id)
            now = _now()
            for change in changes or []:
                _insert(
                    db,
                    "artifacts",
                    operation_id=operation_id,
                    at=now,
                    kind=f"file_{change.change}",
                    path=clean(change.path),
                    checksum=(after or {}).get(change.path),
                )
            summary, follow_up = clean(summary) or "", clean(follow_up)
            db.execute(
                "UPDATE operations SET status = ?, ended_at = ?, summary = ?, follow_up = ?, "
                "files_tracked = ?, end_commit = ?, snapshot = NULL WHERE operation_id = ?",
                (status, now, summary, follow_up, changes is not None, commit, operation_id),
            )
            _index(db, operation_id, summary, follow_up, *(change.path for change in changes or []))
        return self.get(operation_id)

    def record_event(
        self,
        operation_id: str,
        *,
        type: str,
        status: str,
        origin: Origin = "observed",
        domain: str | None = None,
        tool: str | None = None,
        input: str | None = None,
        output: str | None = None,
        exit_code: int | None = None,
        resources: Sequence[str] = (),
        duration_ms: int | None = None,
    ) -> int:
        resources = [clean(item) or "" for item in redact_value(list(resources))]
        input, output = clean(input), clean(output)
        with self._connect() as db:
            self._open_row(db, operation_id)
            event_id = _insert(
                db,
                "events",
                operation_id=operation_id,
                at=_now(),
                type=type,
                origin=origin,
                status=status,
                domain=domain,
                tool=tool,
                input=input,
                output=output,
                exit_code=exit_code,
                resources=json.dumps(resources),
                duration_ms=duration_ms,
            )
            if origin != "observed":  # which documents were read is not useful for finding past work
                _index(db, operation_id, input, output, domain, *resources)
        return event_id

    def add_artifact(self, operation_id: str, kind: str, path: Path, detail: dict[str, Any]) -> Artifact:
        """Register a file the agent produced. Its checksum shows later whether it was changed."""
        detail = redact_value(detail)
        checksum = file_checksum(path)
        with self._connect() as db:
            self._open_row(db, operation_id)
            artifact_id = _insert(
                db,
                "artifacts",
                operation_id=operation_id,
                at=_now(),
                kind=kind,
                path=str(path),
                checksum=checksum,
                detail=json.dumps(detail),
            )
        return Artifact(artifact_id=artifact_id, kind=kind, path=str(path), checksum=checksum, detail=detail)

    def artifact_folder(self, operation_id: str) -> Path:
        """A private folder for files that belong to an open operation."""
        with self._connect() as db:
            self._open_row(db, operation_id)
        folder = self._artifacts / operation_id
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        return folder

    def record_decision(
        self, operation_id: str, decision: str, rationale: str, decided_by: str, question: str | None
    ) -> None:
        decision, rationale = clean(decision) or "", clean(rationale) or ""
        question = clean(question)
        with self._connect() as db:
            self._open_row(db, operation_id)
            _insert(
                db,
                "decisions",
                operation_id=operation_id,
                at=_now(),
                question=question,
                decision=decision,
                rationale=rationale,
                decided_by=decided_by,
            )
            _index(db, operation_id, question, decision, rationale)

    def get(self, operation_id: str) -> Operation:
        with self._connect() as db:
            row = self._row(db, operation_id)

            def related(table: str, key: str) -> list[dict[str, Any]]:
                query = f"SELECT * FROM {table} WHERE operation_id = ? ORDER BY {key}"  # noqa: S608
                return [dict(item) for item in db.execute(query, (operation_id,))]

            events = related("events", "event_id")
            decisions = related("decisions", "decision_id")
            artifacts = related("artifacts", "artifact_id")
            approvals = [approval_from_row(row) for row in related("approvals", "requested_at")]
        files = [item for item in artifacts if item["kind"].startswith("file_")]
        others = [item for item in artifacts if not item["kind"].startswith("file_")]
        tracked = row["files_tracked"] and row["status"] != "in_progress"
        return Operation(
            **_summary(row).model_dump(),
            **{key: row[key] for key in ("repository", "branch", "start_commit", "end_commit", "client", "follow_up")},
            file_changes=[FileChange(path=file["path"], change=file["kind"].removeprefix("file_")) for file in files]
            if tracked
            else None,
            events=[Event(**{**event, "resources": json.loads(event["resources"])}) for event in events],
            decisions=[Decision(**decision) for decision in decisions],
            artifacts=[
                Artifact(**{**item, "detail": json.loads(item["detail"]) if item["detail"] else None})
                for item in others
            ],
            approvals=approvals,
        )

    def search(
        self, query: str, workspace: str | None = None, domain: str | None = None, limit: int = 10
    ) -> list[OperationSummary]:
        """Find operations by text, best match first."""
        terms = search_terms(query)
        if not terms:
            return []
        with self._connect() as db:
            hits = db.execute(
                "SELECT operation_id FROM search WHERE search MATCH ? ORDER BY rank",
                (" OR ".join(f'"{term}"*' for term in terms),),
            )
            ids = list(dict.fromkeys(hit["operation_id"] for hit in hits))
            found = [_summary(self._row(db, operation_id)) for operation_id in ids]
        return [operation for operation in found if _matches(operation, workspace, domain)][:limit]

    def recent(
        self,
        workspace: str | None = None,
        domain: str | None = None,
        limit: int = 10,
        status: str | None = None,
    ) -> list[OperationSummary]:
        """List operations, newest first."""
        with self._connect() as db:
            rows = db.execute("SELECT * FROM operations ORDER BY started_at DESC, rowid DESC").fetchall()
        found = [_summary(row) for row in rows if status in (None, row["status"])]
        return [operation for operation in found if _matches(operation, workspace, domain)][:limit]

    def require_open(self, operation_id: str) -> None:
        with self._connect() as db:
            self._open_row(db, operation_id)

    def open_workspace(self, operation_id: str) -> Path:
        with self._connect() as db:
            return Path(self._open_row(db, operation_id)["workspace"])

    def is_tracking_files(self, operation_id: str) -> bool:
        with self._connect() as db:
            return bool(self._row(db, operation_id)["files_tracked"])

    def delete(self, operation_id: str) -> None:
        """Remove an operation completely, so that its text cannot be read from the file either."""
        with self._connect() as db:
            self._row(db, operation_id)
        self._erase([operation_id])

    def unused_for(self, days: int) -> list[str]:
        """Operations in which nothing happened for this many days. Unfinished ones count as well."""
        limit = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="milliseconds")
        with self._connect() as db:
            rows = db.execute(
                "SELECT operation_id FROM operations AS o WHERE max(started_at, coalesce(ended_at, ''), "
                "coalesce((SELECT max(at) FROM events WHERE operation_id = o.operation_id), '')) < ?",
                (limit,),
            ).fetchall()
        return [row["operation_id"] for row in rows]

    def forget_unused(self, days: int) -> int:
        """Apply the retention period that the user configured. Returns how many operations were removed."""
        if old := self.unused_for(days):
            self._erase(old)
        return len(old)

    def _erase(self, operation_ids: Sequence[str]) -> None:
        with self._connect() as db:
            for operation_id in operation_ids:
                db.execute("DELETE FROM search WHERE operation_id = ?", (operation_id,))
                db.execute("DELETE FROM operations WHERE operation_id = ?", (operation_id,))
            db.execute("INSERT INTO search(search) VALUES ('optimize')")
        with closing(sqlite3.connect(self._path, timeout=10, isolation_level=None)) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for operation_id in operation_ids:
            shutil.rmtree(self._artifacts / operation_id, ignore_errors=True)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        try:
            with connect(self._path) as db:
                yield db
        except SchemaError as error:
            raise LedgerError(str(error)) from error

    @staticmethod
    def _row(db: sqlite3.Connection, operation_id: str) -> sqlite3.Row:
        row: sqlite3.Row | None = db.execute(
            "SELECT * FROM operations WHERE operation_id = ?", (operation_id,)
        ).fetchone()
        if row is None:
            raise LedgerError(f"No operation with ID {operation_id!r}. agent_start_operation returns the ID to use.")
        return row

    def _open_row(self, db: sqlite3.Connection, operation_id: str) -> sqlite3.Row:
        row = self._row(db, operation_id)
        if row["status"] != "in_progress":
            raise LedgerError(f"Operation {operation_id} is already finished. Start a new one.")
        return row


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _insert(db: sqlite3.Connection, table: str, **values: Any) -> int:
    marks = ", ".join("?" * len(values))
    statement = f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})"  # noqa: S608
    return db.execute(statement, tuple(values.values())).lastrowid or 0


def _index(db: sqlite3.Connection, operation_id: str, *texts: str | None) -> None:
    text = "\n".join(clean(item) or "" for item in texts if item)
    if text:
        _insert(db, "search", text=text, operation_id=operation_id)


def _summary(row: sqlite3.Row) -> OperationSummary:
    values = {key: row[key] for key in OperationSummary.model_fields}
    return OperationSummary(**{**values, "domains": json.loads(row["domains"])})


def _matches(operation: OperationSummary, workspace: str | None, domain: str | None) -> bool:
    return workspace in (None, operation.workspace) and (domain is None or domain in operation.domains)
