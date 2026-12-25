import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from platform_agent.memory.ledger import Ledger, LedgerError


@pytest.fixture
def ledger(tmp_path: Path) -> Ledger:
    return Ledger(tmp_path / "operations.db")


def test_two_server_instances_can_write_at_once(tmp_path: Path, workspace: Path) -> None:
    """Claude and Codex may be open at the same time, each with its own server process."""
    ledgers = [Ledger(tmp_path / "operations.db") for _ in range(4)]
    operation = ledgers[0].start(workspace, "x", ["other"], client=None)

    def write(index: int) -> None:
        ledgers[index % 4].record_event(operation.operation_id, type="note", status="ok", output=f"n{index}")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(write, range(80)))
    assert len(ledgers[1].get(operation.operation_id).events) == 80


def test_deleted_operation_leaves_no_trace_on_disk(ledger: Ledger, workspace: Path, tmp_path: Path) -> None:
    operation = ledger.start(workspace, "zebrafish migration", ["other"], client=None)
    ledger.record_event(operation.operation_id, type="note", status="ok", output="zebrafish detail")
    ledger.delete(operation.operation_id)
    with pytest.raises(LedgerError, match="No operation"):
        ledger.get(operation.operation_id)
    assert ledger.search("zebrafish") == []
    for file in tmp_path.glob("operations.db*"):
        assert b"zebrafish" not in file.read_bytes()


def test_long_text_is_shortened_visibly(ledger: Ledger, workspace: Path) -> None:
    operation = ledger.start(workspace, "x" * 50_000, ["other"], client=None)
    stored = ledger.get(operation.operation_id).request
    assert len(stored) < 5_000
    assert stored.endswith("[truncated]")


def test_workspace_too_large_to_track_is_reported(
    ledger: Ledger, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("platform_agent.snapshot.MAX_FILES", 2)
    for index in range(3):
        (workspace / f"{index}.txt").write_text("x")
    operation = ledger.start(workspace, "x", ["other"], client=None)
    assert ledger.finish(operation.operation_id, "completed", "done", None).file_changes is None


def test_database_from_a_newer_version_is_refused(tmp_path: Path, ledger: Ledger, workspace: Path) -> None:
    ledger.start(workspace, "x", ["other"], client=None)
    db = sqlite3.connect(tmp_path / "operations.db")
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(LedgerError, match="newer version"):
        Ledger(tmp_path / "operations.db").recent()


def test_new_database_can_be_opened_while_another_process_creates_it(tmp_path: Path, workspace: Path) -> None:
    """SQLite does not apply its busy timeout when switching to WAL, which happens on first use."""
    path = tmp_path / "operations.db"
    blocker = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    blocker.execute("BEGIN IMMEDIATE")
    timer = threading.Timer(0.3, blocker.rollback)
    timer.start()
    try:
        Ledger(path).start(workspace, "x", ["other"], client=None)
    finally:
        timer.join()
        blocker.close()
    assert len(Ledger(path).recent()) == 1
