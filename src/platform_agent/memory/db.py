"""SQLite connection and schema for the operations ledger."""

import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_VERSION_1 = """
CREATE TABLE operations (
    operation_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('in_progress', 'completed', 'failed', 'cancelled')),
    workspace TEXT NOT NULL,
    repository TEXT,
    branch TEXT,
    start_commit TEXT,
    client TEXT,
    domains TEXT NOT NULL,          -- JSON list
    request TEXT NOT NULL,
    summary TEXT,
    follow_up TEXT,
    files_tracked INTEGER NOT NULL,
    snapshot TEXT                   -- JSON fingerprints, kept only while in progress
);
CREATE INDEX operations_by_workspace ON operations (workspace, started_at);

CREATE TABLE events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL REFERENCES operations ON DELETE CASCADE,
    at TEXT NOT NULL,
    type TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('observed', 'reported by agent', 'reported by human')),
    status TEXT NOT NULL,
    domain TEXT,
    tool TEXT,
    input TEXT,
    output TEXT,
    exit_code INTEGER,
    resources TEXT NOT NULL,        -- JSON list
    duration_ms INTEGER,
    artifact_id INTEGER REFERENCES artifacts
);
CREATE INDEX events_by_operation ON events (operation_id);
CREATE TRIGGER events_are_append_only BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;

CREATE TABLE decisions (
    decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL REFERENCES operations ON DELETE CASCADE,
    at TEXT NOT NULL,
    question TEXT,
    decision TEXT NOT NULL,
    rationale TEXT NOT NULL,
    decided_by TEXT NOT NULL CHECK (decided_by IN ('human', 'agent'))
);
CREATE INDEX decisions_by_operation ON decisions (operation_id);

CREATE TABLE artifacts (
    artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL REFERENCES operations ON DELETE CASCADE,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,             -- file_created, file_modified, file_deleted
    path TEXT NOT NULL,
    checksum TEXT
);
CREATE INDEX artifacts_by_operation ON artifacts (operation_id);

CREATE VIRTUAL TABLE search USING fts5(
    text, operation_id UNINDEXED, tokenize = 'unicode61 remove_diacritics 2'
);
"""


_VERSION_2 = """
ALTER TABLE artifacts ADD COLUMN detail TEXT;   -- JSON, depends on kind

CREATE TABLE approvals (
    approval_id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL REFERENCES operations ON DELETE CASCADE,
    requested_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    action TEXT NOT NULL,
    environment TEXT NOT NULL,
    command TEXT NOT NULL,
    impact TEXT NOT NULL,
    rollback TEXT NOT NULL,
    risk TEXT NOT NULL CHECK (risk IN ('R2', 'R3')),
    plan_id INTEGER REFERENCES artifacts,
    decision TEXT CHECK (decision IN ('approved', 'denied')),
    decided_at TEXT,
    decided_by TEXT,
    valid_until TEXT
);
CREATE INDEX approvals_by_operation ON approvals (operation_id);
CREATE TRIGGER approval_requests_are_fixed BEFORE UPDATE OF
    approval_id, operation_id, requested_at, expires_at, action, environment, command, impact, rollback, risk,
    plan_id ON approvals
BEGIN SELECT RAISE(ABORT, 'an approval request cannot be changed'); END;
CREATE TRIGGER approval_decisions_are_final BEFORE UPDATE ON approvals WHEN OLD.decision IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'an approval decision is final'); END;
"""

_VERSION_3 = """
ALTER TABLE operations ADD COLUMN end_commit TEXT;
"""

_VERSION_4 = """
ALTER TABLE approvals ADD COLUMN scope TEXT;    -- fingerprint of what the server itself may run
DROP TRIGGER approval_requests_are_fixed;
CREATE TRIGGER approval_requests_are_fixed BEFORE UPDATE OF
    approval_id, operation_id, requested_at, expires_at, action, environment, command, impact, rollback, risk,
    plan_id, scope ON approvals
BEGIN SELECT RAISE(ABORT, 'an approval request cannot be changed'); END;
"""

_MIGRATIONS = (_VERSION_1, _VERSION_2, _VERSION_3, _VERSION_4)
SCHEMA_VERSION = len(_MIGRATIONS)


class SchemaError(Exception):
    """The database cannot be used by this version of the agent."""


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    """Open a connection, commit on success and always close it.

    Tools run in worker threads and several server processes may share the file, so each unit of
    work uses its own short-lived connection.
    """
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        _use_wal(db)
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA secure_delete = ON")
        _migrate(db)
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
    finally:
        db.close()


def _use_wal(db: sqlite3.Connection) -> None:
    """Switch to WAL once. SQLite ignores the busy timeout for this change, so wait here instead."""
    deadline = time.monotonic() + 10
    while True:
        try:
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                db.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as error:
            if "locked" not in str(error) or time.monotonic() > deadline:
                raise
            time.sleep(0.02)


def _migrate(db: sqlite3.Connection) -> None:
    if _version(db) == SCHEMA_VERSION:
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        version = _version(db)  # another process may have migrated while this one waited
        if version > SCHEMA_VERSION:
            raise SchemaError("The memory database was created by a newer version of the agent. Update the agent.")
        for script in _MIGRATIONS[version:]:
            for statement in _statements(script):
                db.execute(statement)
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def _version(db: sqlite3.Connection) -> int:
    return int(db.execute("PRAGMA user_version").fetchone()[0])


def _statements(script: str) -> Iterator[str]:
    """Split a script so it runs inside our transaction. executescript() would commit it first."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""
