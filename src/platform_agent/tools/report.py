"""The result shape shared by validation and scanning tools."""

import json
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel

from platform_agent import COMMAND
from platform_agent.tools.runner import Run

MAX_FINDINGS = 60
# How a program words it when the sandbox, or anything else, refuses something.
_REFUSED = re.compile(r"operation not permitted|permission denied|read-only file system|network is unreachable", re.I)
_ISOLATED = (
    "This ran in a sandbox, which may be the cause: it cannot write outside the project, read private files, or use "
    "Docker and other local services. If the project needs that, the user can run the command in their own terminal."
)
_ORDER = {"critical": 0, "high": 1, "error": 1, "medium": 2, "warning": 2, "low": 3, "info": 4}


class ToolError(Exception):
    """The request cannot be carried out. Safe to show to the model."""


class Check(BaseModel):
    name: str
    status: Literal["passed", "failed", "skipped", "error"]
    """failed: the tool found problems. error: the tool itself did not work. skipped: it did not run."""
    detail: str


class Finding(BaseModel):
    source: str
    severity: str
    rule: str
    location: str
    message: str


class Report(BaseModel):
    passed: bool
    """True only if at least one check ran and none failed. Skipped checks are listed in checks."""
    checks: list[Check]
    findings: list[Finding]
    findings_by_severity: dict[str, int]
    notes: list[str]


def build_report(checks: list[Check], findings: Sequence[Finding], notes: Sequence[str] = ()) -> Report:
    ordered = sorted(findings, key=lambda finding: _ORDER.get(finding.severity, 5))
    notes = list(notes)
    if len(ordered) > MAX_FINDINGS:
        notes.append(f"Showing the {MAX_FINDINGS} most severe of {len(ordered)} findings.")
    statuses = {check.status for check in checks}
    return Report(
        passed="passed" in statuses and not statuses & {"failed", "error"},
        checks=checks,
        findings=ordered[:MAX_FINDINGS],
        findings_by_severity=dict(Counter(finding.severity for finding in ordered)),
        notes=notes,
    )


def summarize(report: Report) -> str:
    checks = "; ".join(f"{check.name}: {check.status}" for check in report.checks)
    counts = ", ".join(f"{count} {severity}" for severity, count in report.findings_by_severity.items())
    return f"{checks}. Findings: {counts or 'none'}"


def not_installed(name: str) -> Check:
    detail = f"Not installed, so this check did not run. Install with: {COMMAND} tools install {name}"
    return Check(name=name, status="skipped", detail=detail)


def failure(name: str, run: Run) -> Check:
    if run.timed_out:
        return Check(name=name, status="error", detail="Stopped because it took too long.")
    return Check(name=name, status="error", detail=f"Exit code {run.exit_code}. {tail(run)}")


def tail(run: Run, lines: int = 25) -> str:
    """The end of the output, where tools put their error message."""
    text = run.stderr.strip() or run.stdout.strip()
    end = "\n".join(text.splitlines()[-lines:])[-3000:]
    return f"{end}\n{_ISOLATED}" if run.isolated and _REFUSED.search(text) else end


def parse_json(run: Run) -> Any:
    """Parse output as JSON, or return None if the tool failed before printing any."""
    try:
        return json.loads(run.stdout)
    except ValueError:
        return None


def result_check(name: str, findings: Sequence[Finding]) -> Check:
    if findings:
        return Check(name=name, status="failed", detail=f"{len(findings)} findings")
    return Check(name=name, status="passed", detail="No findings")
