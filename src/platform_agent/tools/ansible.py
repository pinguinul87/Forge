"""Ansible: syntax, lint, and check mode against an explicitly limited set of hosts."""

import re
from collections.abc import Callable
from pathlib import Path

from platform_agent.sandbox import Access
from platform_agent.security.workspace import resolve_inside
from platform_agent.snapshot import list_files
from platform_agent.tools.report import (
    Check,
    Finding,
    Report,
    ToolError,
    build_report,
    failure,
    not_installed,
    parse_json,
    result_check,
    tail,
)
from platform_agent.tools.runner import Run, Runner

_LIMIT = re.compile(r"[\w.*:&!,\[\]-]+")
_FORCED = re.compile(r"^\s*-?\s*check_mode:\s*[\"']?(false|no|off)\b", re.IGNORECASE | re.MULTILINE)
_SEVERITY = {"blocker": "critical", "critical": "critical", "major": "high", "minor": "low", "info": "info"}
_ENV = {
    "ANSIBLE_NOCOLOR": "1",
    "ANSIBLE_FORCE_COLOR": "0",
    "ANSIBLE_LOG_PATH": "",
    "PYTHONWARNINGS": "ignore",
}
# Inventory scripts and plugins call cloud providers, which checking the syntax does not need. Other code of the
# project still runs then: plugins, and lookups in the name of an imported file. So static checks are isolated.
_STATIC = {"ANSIBLE_INVENTORY_ENABLED": "ini,yaml,toml", "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False"}


def validate(
    runner: Runner,
    cache: Path,
    workspace: Path,
    directory: Path,
    playbook: str,
    inventory: str | None,
    check_limit: str | None,
    show_diff: bool,
    permit: Callable[[], str | None],
) -> Report:
    """Check a playbook. permit returns None when the user approved contacting the hosts, else what is missing."""
    book = resolve_inside(directory, playbook)
    hosts = resolve_inside(directory, inventory) if inventory else None
    if check_limit is not None:
        _check_is_safe(directory, hosts, check_limit)
    home = cache / "ansible"
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = {**_ENV, "ANSIBLE_HOME": str(home)}
    static = Access(project=workspace, write=(home,))

    def ansible(*args: str, timeout: float = 120, connect: bool = False) -> Run:
        source = ["-i", str(hosts)] if hosts else []
        return runner.run(
            "ansible-playbook",
            *source,
            *args,
            str(book),
            cwd=directory,
            env=env if connect else {**env, **_STATIC},
            timeout=timeout,
            pass_env=("ANSIBLE_", "SSH_AUTH_SOCK", "AWS_") if connect else ("ANSIBLE_",),
            access=None if connect else static,
        )

    checks: list[Check] = []
    findings: list[Finding] = []
    notes: list[str] = []
    syntax = ansible("--syntax-check")
    if syntax.ok:
        checks.append(Check(name="syntax", status="passed", detail="Valid"))
    else:
        checks.append(Check(name="syntax", status="failed", detail=tail(syntax)))

    if runner.find("ansible-lint") is None:
        checks.append(not_installed("ansible"))
    else:
        run = runner.run(
            "ansible-lint",
            "--offline",
            "--nocolor",
            "--format=json",
            f"--project-dir={directory}",
            str(book),
            cwd=directory,
            env=env,
            timeout=180,
            access=static,
        )
        output = parse_json(run)
        if output is None:
            checks.append(failure("ansible-lint", run))
        else:
            issues = [
                Finding(
                    source="ansible-lint",
                    severity=_SEVERITY.get(item["severity"], item["severity"]),
                    rule=item["check_name"],
                    location=f"{item['location']['path']}:{_line(item['location'])}",
                    message=item["description"],
                )
                for item in output
            ]
            findings += issues
            checks.append(result_check("ansible-lint", issues))

    if check_limit is not None and syntax.ok and (missing := permit()):
        checks.append(Check(name="check mode", status="skipped", detail=missing))
    elif check_limit is not None and syntax.ok:
        limit = f"--limit={check_limit}"
        listed = ansible("--list-hosts", limit, connect=True)
        names = [line.strip() for line in listed.stdout.splitlines() if re.fullmatch(r"\s{6}\S+", line)]
        notes.append(f"Check mode hosts: {', '.join(names) or 'none matched'}")
        run = ansible("--check", *(["--diff"] if show_diff else []), limit, timeout=540, connect=True)
        recap = run.stdout.partition("PLAY RECAP")[2]
        if run.ok and recap:
            changed = [
                line.strip() for line in run.stdout.splitlines() if line.startswith(("changed:", "--- ", "+++ "))
            ]
            detail = f"PLAY RECAP{recap.rstrip()}\nWould change: {len(changed)}"
            if show_diff:
                detail += f"\n{run.stdout[-6000:]}"
            checks.append(Check(name="check mode", status="passed", detail=detail))
        else:
            checks.append(failure("check mode", run))
        notes.append("Check mode skips command, shell and similar tasks, so tasks that depend on them were not tested.")
    elif check_limit is None:
        checks.append(
            Check(
                name="check mode",
                status="skipped",
                detail="Needs an inventory and check_limit to contact hosts.",
            )
        )
    return build_report(checks, findings, notes)


def _check_is_safe(directory: Path, inventory: Path | None, limit: str) -> None:
    if inventory is None:
        raise ToolError("Check mode needs an explicit inventory.")
    if not _LIMIT.fullmatch(limit) or limit.startswith("-"):
        raise ToolError("check_limit must be a host or group pattern, such as web01 or staging.")
    if limit in ("all", "*"):
        raise ToolError("Name specific hosts or a group in check_limit. Start with one host.")
    files = list_files(directory)
    if files is None:
        raise ToolError(f"{directory} has too many files to inspect for tasks that ignore check mode.")
    for name in files:
        if name.endswith((".yml", ".yaml")):
            path = directory / name
            if path.is_file() and _FORCED.search(path.read_text(encoding="utf-8", errors="replace")):
                raise ToolError(
                    f"{name} contains a task with check_mode: false, which would really run on the hosts. "
                    "Ask the user to review it and run the check themselves."
                )


def _line(location: dict[str, object]) -> object:
    position = location.get("lines") or location.get("positions") or {}
    begin = position.get("begin") if isinstance(position, dict) else None
    return begin.get("line") if isinstance(begin, dict) else begin or "?"
