"""Approval is explicit, specific, short-lived and final."""

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from platform_agent.memory.ledger import Ledger
from platform_agent.security import approvals as module
from platform_agent.security.approvals import Approval, ApprovalError, Approvals

pytestmark = pytest.mark.security

REQUEST = {
    "action": "Restart the web deployment",
    "environment": "staging",
    "command": "kubectl rollout restart deployment/web",
    "impact": "Pods are replaced one at a time",
    "rollback": "kubectl rollout undo deployment/web",
    "risk": "R2",
}


class Fixture:
    def __init__(self, path: Path, workspace: Path) -> None:
        self.path = path
        self.ledger = Ledger(path)
        self.approvals = Approvals(path)
        self.operation = self.ledger.start(workspace, "x", ["terraform"], None).operation_id

    def request(self, **changes) -> Approval:
        return self.approvals.request(self.operation, **{**REQUEST, **changes})

    def plan(self) -> tuple[Path, int]:
        file = self.ledger.artifact_folder(self.operation) / "tfplan"
        file.write_bytes(b"plan")
        artifact = self.ledger.add_artifact(self.operation, "terraform_plan", file, {"summary": "1 to add"})
        return file, artifact.artifact_id


@pytest.fixture
def fixture(tmp_path: Path, workspace: Path) -> Fixture:
    return Fixture(tmp_path / "operations.db", workspace)


def test_request_starts_pending_and_a_human_decides_once(fixture: Fixture) -> None:
    approval = fixture.request()
    assert approval.status == "pending"
    decided = fixture.approvals.decide(approval.approval_id, "approved", "alex")
    assert (decided.status, decided.decided_by) == ("approved", "alex")
    with pytest.raises(ApprovalError, match="already approved"):
        fixture.approvals.decide(approval.approval_id, "denied", "alex")


def test_request_and_approval_both_expire(fixture: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    approval = fixture.request()
    monkeypatch.setattr(module, "APPROVAL_LIFETIME", timedelta(0))
    assert fixture.approvals.decide(approval.approval_id, "approved", "x").status == "expired"
    monkeypatch.setattr(module, "REQUEST_LIFETIME", timedelta(0))
    late = fixture.request()
    with pytest.raises(ApprovalError, match="expired"):
        fixture.approvals.decide(late.approval_id, "approved", "x")


def test_changed_or_missing_plan_cannot_be_approved(fixture: Fixture) -> None:
    file, plan_id = fixture.plan()
    approval = fixture.request(plan_id=plan_id)
    file.write_bytes(b"another plan")
    with pytest.raises(ApprovalError, match="changed"):
        fixture.approvals.decide(approval.approval_id, "approved", "x")
    file.unlink()
    with pytest.raises(ApprovalError, match="no longer exists"):
        fixture.approvals.plan_detail(plan_id, fixture.operation)
    assert fixture.approvals.get(approval.approval_id).status == "pending"


def test_plan_of_another_operation_is_refused(fixture: Fixture, workspace: Path) -> None:
    _, plan_id = fixture.plan()
    other = fixture.ledger.start(workspace, "y", ["terraform"], None).operation_id
    with pytest.raises(ApprovalError, match="no Terraform plan"):
        fixture.approvals.request(other, **REQUEST, plan_id=plan_id)


def test_command_with_a_secret_is_refused(fixture: Fixture) -> None:
    with pytest.raises(ApprovalError, match="secret"):
        fixture.request(command="mysql --password hunter2xyz")


def test_neither_request_nor_decision_can_be_rewritten(fixture: Fixture) -> None:
    approval = fixture.request()
    db = sqlite3.connect(fixture.path)
    with pytest.raises(sqlite3.IntegrityError, match="cannot be changed"):
        db.execute("UPDATE approvals SET command = 'terraform destroy'")
    db.rollback()
    fixture.approvals.decide(approval.approval_id, "denied", "x")
    with pytest.raises(sqlite3.IntegrityError, match="final"):
        db.execute("UPDATE approvals SET decision = 'approved'")
    db.close()


def test_history_contains_approvals_and_deletion_removes_plan_files(fixture: Fixture) -> None:
    file, plan_id = fixture.plan()
    fixture.request(plan_id=plan_id)
    record = fixture.ledger.get(fixture.operation)
    assert record.approvals[0].plan_id == plan_id
    assert record.artifacts[0].detail == {"summary": "1 to add"}
    fixture.ledger.delete(fixture.operation)
    assert not file.exists()


def test_memory_from_phase_one_is_kept(tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from platform_agent.memory import db

    path = tmp_path / "old.db"
    with monkeypatch.context() as patch:
        patch.setattr(db, "_MIGRATIONS", db._MIGRATIONS[:1])
        patch.setattr(db, "SCHEMA_VERSION", 1)
        with db.connect(path) as connection:
            connection.execute(
                "INSERT INTO operations (operation_id, started_at, status, workspace, domains, request, "
                "files_tracked) VALUES ('op-old', '2026-12-25', 'in_progress', '/x', '[\"docker\"]', 'old', 0)"
            )
    assert Ledger(path).get("op-old").request == "old"
    assert Approvals(path).request("op-old", **REQUEST).status == "pending"
