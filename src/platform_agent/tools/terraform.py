"""Terraform and OpenTofu: validation and plans. There is deliberately no apply."""

import hashlib
import json
import os
import re
import shlex
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from platform_agent import COMMAND
from platform_agent.sandbox import Access, sign_in_caches
from platform_agent.security.workspace import resolve_inside
from platform_agent.tools.plan_code import PlanCode, inspect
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

_INIT_TIMEOUT = 300
_PLAN_TIMEOUT = 540
_MAX_CHANGES = 100
# These would silently change what runs, or write secrets to a log.
_NEUTRAL = {
    "TF_IN_AUTOMATION": "1", "TF_INPUT": "0", "CHECKPOINT_DISABLE": "1", "TF_LOG": "", "TF_LOG_PATH": "",
    "TF_CLI_ARGS": "", "TF_CLI_ARGS_init": "", "TF_CLI_ARGS_plan": "", "TF_CLI_ARGS_validate": "",
    "TF_CLI_ARGS_show": "", "TF_DATA_DIR": "",
}  # fmt: skip

# Code in the project can read whatever Terraform sees, so it gets what providers and Terraform itself use, and not
# the other secrets of this process. The user can add variables by name: see Config.terraform_env.
_PLAN_ENV = (
    "AWS_", "GOOGLE_", "CLOUDSDK_", "AZURE_", "ARM_", "TF_TOKEN_", "TF_VAR_",
    "TF_WORKSPACE", "TF_CLI_CONFIG_FILE", "TF_PLUGIN_CACHE_DIR", "TF_ENCRYPTION",
)  # fmt: skip

_ACCESS = re.compile(r"iam|policy|role|security_group|firewall|network_acl|nacl|permission|access|_acl\b|kms")
_STATEFUL = re.compile(
    r"_db_|rds|sql|database|bucket|dynamodb|volume|disk|_efs|filesystem|redis|elasticache|opensearch"
    r"|kms_key|secret|persistent|storage_account|spanner|cosmos|backup|snapshot"
)

_ENV_HINT = (
    "If a provider misses its credentials: Terraform sees the variables of AWS, GCP and Azure, and TF_VAR_*. "
    f"The user can allow another one in their own terminal: {COMMAND} terraform-env add NAME"
)

Action = Literal["create", "update", "replace", "delete", "import", "forget"]
_ACTION_ORDER: dict[str, int] = {
    "delete": 0,
    "replace": 1,
    "forget": 2,
    "update": 3,
    "import": 4,
    "create": 5,
}


class PlannedChange(BaseModel):
    address: str
    action: Action
    changed_attributes: list[str]
    """Names only. Plans contain secrets in plain text, so values are never returned."""
    forces_replacement: list[str]
    concerns: list[Literal["destroys data or service", "holds data", "changes access"]]


class PlanResult(BaseModel):
    plan_id: int | None = None
    """Pass this to request_approval. Missing when nothing would change."""
    directory: str
    environment: str
    tool: str
    terraform_workspace: str
    summary: str
    risk: Literal["none", "R2", "R3"]
    changes: list[PlannedChange]
    outputs_changed: list[str]
    drift: list[str]
    """Resources that were changed outside Terraform since the last apply."""
    notes: list[str]


def validate(runner: Runner, cache: Path, workspace: Path, directory: Path) -> Report:
    _require_configuration(directory)
    tool = _binary(runner, directory)
    checks: list[Check] = []
    findings: list[Finding] = []
    notes: list[str] = []

    # From here on, only init has the network, and it starts no code of the project or of a provider.
    static = Access(project=workspace)
    run = runner.run(tool, "fmt", "-check", "-recursive", "-no-color", cwd=directory, env=_NEUTRAL, access=static)
    if run.ok:
        checks.append(Check(name="fmt", status="passed", detail="Formatted"))
    elif files := run.stdout.split():
        checks.append(Check(name="fmt", status="failed", detail=f"Needs formatting: {', '.join(files[:20])}"))
    else:
        checks.append(failure("fmt", run))

    # A separate data directory keeps the project's own backend configuration untouched.
    data = cache / "terraform" / hashlib.sha256(str(directory).encode()).hexdigest()[:16]
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = {**_NEUTRAL, "TF_DATA_DIR": str(data)}
    lock = directory / ".terraform.lock.hcl"
    had_lock = lock.exists()
    init = runner.run(
        tool,
        "init",
        "-backend=false",
        "-input=false",
        "-no-color",
        *(["-lockfile=readonly"] if had_lock else []),
        cwd=directory,
        env=env,
        timeout=_INIT_TIMEOUT,
        pass_env=("TF_TOKEN_", "SSH_AUTH_SOCK"),
        access=Access(project=workspace, write=(directory, data, *_plugin_caches()), network=True, sources=True),
    )
    if init.ok:
        static = Access(project=workspace, write=(data,))
        notes.append(_providers(runner.run(tool, "version", "-json", cwd=directory, env=env, access=static)))
        run = runner.run(tool, "validate", "-json", cwd=directory, env=env, timeout=120, access=static)
        output = parse_json(run)
        if output is None:
            checks.append(failure("validate", run))
        else:
            findings += [_diagnostic(item) for item in output["diagnostics"]]
            status: Literal["passed", "failed"] = "passed" if output["valid"] else "failed"
            detail = f"{output['error_count']} errors, {output['warning_count']} warnings"
            checks.append(Check(name="validate", status=status, detail=detail))
    else:
        checks.append(failure("init", init))
        checks.append(Check(name="validate", status="skipped", detail="Needs a successful init."))
    if not had_lock and lock.exists():
        notes.append("Created .terraform.lock.hcl. Commit it, so everyone uses the same provider versions.")

    if runner.find("tflint") is None:
        checks.append(not_installed("tflint"))
    else:
        run = runner.run("tflint", "--format=json", cwd=directory, timeout=120, access=static)
        output = parse_json(run)
        if output is None or output["errors"]:
            checks.append(failure("tflint", run) if output is None else _tflint_error(output))
        else:
            issues = [
                Finding(
                    source="tflint",
                    severity=issue["rule"]["severity"],
                    rule=issue["rule"]["name"],
                    location=f"{issue['range']['filename']}:{issue['range']['start']['line']}",
                    message=issue["message"],
                )
                for issue in output["issues"]
            ]
            findings += issues
            checks.append(result_check("tflint", issues))
    return build_report(checks, findings, notes)


def plan(
    runner: Runner,
    workspace: Path,
    directory: Path,
    environment: str,
    var_files: list[str],
    target: Path,
    extra_env: Sequence[str],
    permit: Callable[[PlanCode], None],
) -> tuple[PlanResult, dict[str, Any]]:
    """Create a plan file at target. Also return what is needed to describe and apply it later.

    extra_env names the variables that the user allowed in addition to the usual credentials. permit raises an error
    unless the user approved what the plan would run.
    """
    _require_configuration(directory)
    tool = _binary(runner, directory)
    files = [resolve_inside(directory, name) for name in var_files]
    # Exact names, unlike pass_env. Our own settings win, so none of these can change what runs.
    env = {**{name: os.environ[name] for name in extra_env if name in os.environ}, **_NEUTRAL}
    if (code := inspect(directory)).during_init:
        permit(code)
    caches = sign_in_caches()
    init = runner.run(
        tool,
        "init",
        "-input=false",
        "-no-color",
        cwd=directory,
        env=env,
        timeout=_INIT_TIMEOUT,
        pass_env=(*_PLAN_ENV, "SSH_AUTH_SOCK"),
        access=Access(
            project=workspace,
            write=(workspace, *caches, *_plugin_caches()),
            network=True,
            credentials=True,
            sources=True,
        ),
    )
    if not init.ok:
        raise ToolError(f"{tool} init failed. {failure('init', init).detail}")
    if code := inspect(directory):
        permit(code)
    access = Access(project=workspace, write=(workspace, target.parent, *caches), network=True, credentials=True)
    selected = runner.run(tool, "workspace", "show", cwd=directory, env=env, pass_env=_PLAN_ENV, access=access)
    run = runner.run(
        tool,
        "plan",
        "-input=false",
        "-no-color",
        "-lock-timeout=60s",
        "-detailed-exitcode",
        f"-out={target}",
        *(f"-var-file={file}" for file in files),
        cwd=directory,
        env=env,
        timeout=_PLAN_TIMEOUT,
        pass_env=_PLAN_ENV,
        access=access,
    )
    if run.exit_code not in (0, 2):
        target.unlink(missing_ok=True)
        raise ToolError(f"{tool} plan failed. {failure('plan', run).detail}\n{_ENV_HINT}")
    target.chmod(0o600)
    try:
        data = _read(runner, tool, directory, target, access)
    except ToolError:
        target.unlink(missing_ok=True)
        raise
    result = _describe(data, directory, environment, tool, selected.stdout.strip() or "unknown")
    if run.exit_code == 0:
        target.unlink(missing_ok=True)
    command = f"cd {shlex.quote(str(directory))} && {tool} apply {shlex.quote(str(target))}"
    return result, {
        **result.model_dump(include={"directory", "environment", "tool", "summary", "risk"}),
        "command": command,
        "destructive": [c.address for c in result.changes if "destroys data or service" in c.concerns],
        "access": [c.address for c in result.changes if "changes access" in c.concerns],
    }


def _providers(version: Run) -> str:
    """Which systems a plan will sign in to."""
    selected = (parse_json(version) or {}).get("provider_selections", {})
    names = [f"{name.removeprefix('registry.terraform.io/')} {number}" for name, number in sorted(selected.items())]
    return f"Providers: {', '.join(names)}." if names else "Uses no provider, so a plan needs no account."


def read_plan(runner: Runner, tool: str, workspace: Path, directory: Path, file: Path) -> dict[str, Any]:
    """The whole plan, with values that may be secret. It must not leave this process."""
    return _read(runner, tool, directory, file, Access(project=workspace, write=(file.parent,)))


def _read(runner: Runner, tool: str, directory: Path, file: Path, access: Access) -> dict[str, Any]:
    pass_env = _PLAN_ENV if access.credentials else ("TF_ENCRYPTION",)
    show = runner.run(tool, "show", "-json", str(file), cwd=directory, env=_NEUTRAL, pass_env=pass_env, access=access)
    data = parse_json(show)
    if not isinstance(data, dict):
        raise ToolError(f"The plan could not be read. {tail(show)}")
    return data


def _plugin_caches() -> list[Path]:
    """Where init may store providers for all projects, if the user configured that."""
    settings = os.environ.get("TF_CLI_CONFIG_FILE")
    files = [Path(settings)] if settings else [Path.home() / ".terraformrc", Path.home() / ".tofurc"]
    folders = [os.environ.get("TF_PLUGIN_CACHE_DIR", "")]
    for file in files:
        if file.is_file():
            text = file.read_text(encoding="utf-8", errors="replace")
            folders += re.findall(r'(?m)^\s*plugin_cache_dir\s*=\s*"([^"]+)"', text)
    return [Path(os.path.expandvars(folder)).expanduser() for folder in folders if folder]


def _describe(data: dict[str, Any], directory: Path, environment: str, tool: str, workspace: str) -> PlanResult:
    changes = [change for item in data.get("resource_changes", []) if (change := _change(item))]
    changes.sort(key=lambda change: (_ACTION_ORDER[change.action], change.address))
    counts = {action: sum(change.action == action for change in changes) for action in _ACTION_ORDER}
    outputs = [name for name, change in data.get("output_changes", {}).items() if change["actions"] != ["no-op"]]
    summary = ", ".join(f"{count} to {action}" for action, count in reversed(counts.items()) if count)
    if not summary:
        summary = "Only outputs change" if outputs else "No changes"
    notes = []
    if len(changes) > _MAX_CHANGES:
        notes.append(f"Showing {_MAX_CHANGES} of {len(changes)} changes, destructive ones first.")
    if data.get("complete") is False:
        notes.append("The plan is incomplete: some changes were deferred, so a second plan will be needed.")
    sensitive = any(
        concern in ("destroys data or service", "changes access") for c in changes for concern in c.concerns
    )
    production = re.search(r"prod|prd|live", environment, re.IGNORECASE)
    risk: Literal["none", "R2", "R3"] = "none"
    if changes or outputs:
        risk = "R3" if sensitive or production else "R2"
    return PlanResult(
        directory=str(directory),
        environment=environment,
        tool=tool,
        terraform_workspace=workspace,
        summary=summary,
        risk=risk,
        changes=changes[:_MAX_CHANGES],
        outputs_changed=outputs,
        drift=[item["address"] for item in data.get("resource_drift", [])],
        notes=notes,
    )


def _change(item: dict[str, Any]) -> PlannedChange | None:
    change = item["change"]
    actions = change["actions"]
    if item.get("mode") == "data" or actions == ["read"]:
        return None
    action: Action
    if "delete" in actions and "create" in actions:
        action = "replace"
    elif actions == ["no-op"]:
        if "importing" not in change:
            return None
        action = "import"
    else:
        action = actions[0]
    before, after = change.get("before") or {}, change.get("after") or {}
    unknown = change.get("after_unknown") or {}
    changed = []
    if action in ("update", "replace"):
        changed = sorted(
            key for key in before.keys() | after.keys() | unknown.keys()
            if unknown.get(key) or before.get(key) != after.get(key)
        )  # fmt: skip
    concerns: list[Any] = []
    if action in ("delete", "replace"):
        concerns.append("destroys data or service")
    if _STATEFUL.search(item["type"]):
        concerns.append("holds data")
    if _ACCESS.search(item["type"]):
        concerns.append("changes access")
    return PlannedChange(
        address=item["address"],
        action=action,
        changed_attributes=changed,
        forces_replacement=[".".join(map(str, path)) for path in change.get("replace_paths", [])],
        concerns=concerns,
    )


def _require_configuration(directory: Path) -> None:
    if not any(file.name.endswith((".tf", ".tofu", ".tf.json")) for file in directory.iterdir()):
        raise ToolError(f"{directory} has no Terraform files. Pass the root module directory.")


def _binary(runner: Runner, directory: Path) -> str:
    lock = directory / ".terraform.lock.hcl"
    uses_tofu = lock.exists() and "registry.opentofu.org" in lock.read_text(encoding="utf-8", errors="replace")
    if runner.find("tofu") and (uses_tofu or not runner.find("terraform")):
        return "tofu"
    if uses_tofu:
        raise ToolError("This project uses OpenTofu, which is not installed. Ask the user to install tofu.")
    return "terraform"


def _diagnostic(item: dict[str, Any]) -> Finding:
    location = item.get("range")
    return Finding(
        source="validate",
        severity=item["severity"],
        rule=item["summary"],
        location=f"{location['filename']}:{location['start']['line']}" if location else "",
        message=item.get("detail", ""),
    )


def _tflint_error(output: dict[str, Any]) -> Check:
    return Check(name="tflint", status="error", detail=json.dumps(output["errors"])[:1000])
