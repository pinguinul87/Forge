"""Human approval for actions with external or destructive effects.

The agent can only ask. The decision is made with a command in the user's own terminal, and covers one
action in one environment. For Terraform it also covers one exact plan file.

Most approved actions are run by the user. A few checks that execute the project's code are run by the server,
which refuses them until the user has approved exactly that check, with the files as they were when it asked.
"""

import hashlib
import json
import os
import secrets
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from platform_agent.memory.db import connect
from platform_agent.security.redaction import clean, redact

REQUEST_LIFETIME = timedelta(hours=4)
APPROVAL_LIFETIME = timedelta(hours=1)
_MAX_FILES = 100_000

Status = Literal["pending", "approved", "denied", "expired"]


class ApprovalError(Exception):
    """The approval cannot be requested or decided. Safe to show to the model."""


class Approval(BaseModel):
    approval_id: str
    operation_id: str
    status: Status
    action: str
    environment: str
    command: str
    impact: str
    rollback: str
    risk: str
    plan_id: int | None
    run_by: Literal["human", "server"]
    requested_at: str
    expires_at: str
    decided_at: str | None
    decided_by: str | None
    valid_until: str | None


class Approvals:
    def __init__(self, path: Path) -> None:
        self._path = path

    def request(
        self,
        operation_id: str,
        *,
        action: str,
        environment: str,
        command: str,
        impact: str,
        rollback: str,
        risk: Literal["R2", "R3"],
        plan_id: int | None = None,
    ) -> Approval:
        with connect(self._path) as db:
            return self._request(
                db,
                operation_id=operation_id,
                action=action,
                environment=environment,
                command=command,
                impact=impact,
                rollback=rollback,
                risk=risk,
                plan_id=plan_id,
            )

    def permission(
        self, operation_id: str, *, scope: str, action: str, environment: str, command: str, impact: str, rollback: str
    ) -> Approval:
        """The decision about something the server itself would run. Asks for one when there is none yet.

        scope identifies the exact call and the content of its files. A decision for another scope or operation
        never counts. The caller must check that the status is approved.
        """
        with connect(self._path) as db:
            rows = db.execute(
                "SELECT * FROM approvals WHERE operation_id = ? AND scope = ? ORDER BY requested_at DESC",
                (operation_id, scope),
            ).fetchall()
            for row in rows:
                if (approval := approval_from_row(row)).status != "expired":
                    return approval
            return self._request(
                db,
                operation_id=operation_id,
                action=action,
                environment=environment,
                command=command,
                impact=impact,
                rollback=rollback,
                risk="R2",
                scope=scope,
            )

    def _request(
        self, db: sqlite3.Connection, *, operation_id: str, command: str, plan_id: int | None = None, **values: Any
    ) -> Approval:
        if redact(command) != command:
            raise ApprovalError("The command contains a secret. Read it from a file or a secret store instead.")
        operation = db.execute("SELECT status FROM operations WHERE operation_id = ?", (operation_id,)).fetchone()
        if operation is None or operation["status"] != "in_progress":
            raise ApprovalError("Approval can only be requested for an operation that is in progress.")
        if plan_id is not None:
            _check_plan(db, plan_id, operation_id)
        now = datetime.now(UTC)
        row = {
            **values,
            **{name: clean(values[name]) for name in ("action", "environment", "impact", "rollback")},
            "approval_id": f"ap-{secrets.token_hex(4)}",
            "operation_id": operation_id,
            "requested_at": _text(now),
            "expires_at": _text(now + REQUEST_LIFETIME),
            "command": command,
            "plan_id": plan_id,
        }
        marks = ", ".join(f":{name}" for name in row)
        db.execute(f"INSERT INTO approvals ({', '.join(row)}) VALUES ({marks})", row)  # noqa: S608
        return self._get(db, str(row["approval_id"]))

    def get(self, approval_id: str) -> Approval:
        with connect(self._path) as db:
            return self._get(db, approval_id)

    def pending(self) -> list[Approval]:
        with connect(self._path) as db:
            rows = db.execute("SELECT * FROM approvals WHERE decision IS NULL ORDER BY requested_at").fetchall()
        return [approval for row in rows if (approval := approval_from_row(row)).status == "pending"]

    def plan_detail(self, plan_id: int, operation_id: str) -> dict[str, Any]:
        """Return the summary of a plan, after checking that its file is unchanged."""
        with connect(self._path) as db:
            return _check_plan(db, plan_id, operation_id)

    def decide(self, approval_id: str, decision: Literal["approved", "denied"], decided_by: str) -> Approval:
        """Record the human's decision. Only the command line calls this. It is not an MCP tool."""
        now = datetime.now(UTC)
        with connect(self._path) as db:
            approval = self._get(db, approval_id)
            if approval.status != "pending":
                raise ApprovalError(f"{approval_id} is already {approval.status}.")
            if decision == "approved" and approval.plan_id is not None:
                _check_plan(db, approval.plan_id, approval.operation_id)
            db.execute(
                "UPDATE approvals SET decision = ?, decided_at = ?, decided_by = ?, valid_until = ? "
                "WHERE approval_id = ?",
                (
                    decision,
                    _text(now),
                    decided_by,
                    _text(now + APPROVAL_LIFETIME) if decision == "approved" else None,
                    approval_id,
                ),
            )
            return self._get(db, approval_id)

    @staticmethod
    def _get(db: sqlite3.Connection, approval_id: str) -> Approval:
        row = db.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
        if row is None:
            raise ApprovalError(f"No approval request with ID {approval_id!r}.")
        return approval_from_row(row)


def approval_from_row(row: Mapping[str, Any] | sqlite3.Row) -> Approval:
    values = dict(row)
    now = _text(datetime.now(UTC))
    decision = values.pop("decision")
    status: Status
    if decision == "denied":
        status = "denied"
    elif decision == "approved":
        status = "approved" if now < values["valid_until"] else "expired"
    else:
        status = "pending" if now < values["expires_at"] else "expired"
    return Approval(status=status, run_by="server" if values.pop("scope") else "human", **values)


def fingerprint(directory: Path, **call: object) -> str:
    """Identify a call together with the files it can use, so that approval ends when either changes.

    Covers what Git ignores too, because a build can copy and run it. The change time of a file cannot be set back,
    unlike its modification time, and reading it stays fast in a directory with many files.
    """
    marks = []
    for folder, directories, files in os.walk(directory):
        directories[:] = sorted(name for name in directories if name != ".git")
        for name in sorted([*directories, *files]):
            path = Path(folder) / name
            state = path.lstat()
            if path.is_symlink():
                marks.append((str(path), str(path.readlink())))
            elif not path.is_dir():
                marks.append((str(path), f"{state.st_size} {state.st_mtime_ns} {state.st_ctime_ns}"))
        if len(marks) > _MAX_FILES:
            raise ApprovalError(
                f"{directory} has more than {_MAX_FILES} files, too many to approve their exact content. Use a "
                "smaller directory, or ask the user to run this themselves."
            )
    return fingerprint_call(**call, directory=str(directory), content=marks)


def fingerprint_call(**call: object) -> str:
    """Identify a call by its arguments alone, when these already identify what runs."""
    return hashlib.sha256(json.dumps(call, sort_keys=True).encode()).hexdigest()


def file_checksum(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _check_plan(db: sqlite3.Connection, plan_id: int, operation_id: str) -> dict[str, Any]:
    row = db.execute(
        "SELECT * FROM artifacts WHERE artifact_id = ? AND operation_id = ? AND kind = 'terraform_plan'",
        (plan_id, operation_id),
    ).fetchone()
    if row is None:
        raise ApprovalError(f"This operation has no Terraform plan with ID {plan_id}.")
    path = Path(row["path"])
    if not path.is_file():
        raise ApprovalError("The plan file no longer exists. Create a new plan.")
    if file_checksum(path) != row["checksum"]:
        raise ApprovalError("The plan file was changed after it was created. Create a new plan.")
    detail: dict[str, Any] = json.loads(row["detail"])
    return detail


def _text(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds")
