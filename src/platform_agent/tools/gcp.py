"""GCP: identity and read-only commands in an explicitly named project, through the user's gcloud CLI."""

import re
from typing import Any

from pydantic import BaseModel

from platform_agent.tools import clouds
from platform_agent.tools.report import ToolError, parse_json, tail
from platform_agent.tools.runner import Run, Runner

_BOTH = ("list", "describe")
_POLICY = (*_BOTH, "get-iam-policy")
READABLE: dict[str, tuple[str, ...]] = {
    "artifacts repositories": _POLICY,
    "compute addresses": _BOTH,
    "compute backend-services": (*_BOTH, "get-health"),
    "compute disks": _BOTH,
    "compute firewall-rules": _BOTH,
    "compute forwarding-rules": _BOTH,
    "compute health-checks": _BOTH,
    "compute instance-groups managed": (*_BOTH, "list-errors", "list-instances"),
    "compute instances": _BOTH,
    "compute networks": _BOTH,
    "compute networks subnets": _BOTH,
    "compute operations": _BOTH,
    "compute regions": _BOTH,
    "compute routers": (*_BOTH, "get-status"),
    "compute routes": _BOTH,
    "compute snapshots": _BOTH,
    "compute ssl-certificates": _BOTH,
    "compute url-maps": _BOTH,
    "container clusters": _BOTH,
    "container node-pools": _BOTH,
    "container operations": _BOTH,
    "dns managed-zones": _BOTH,
    "dns record-sets": _BOTH,
    "functions": _BOTH,
    "iam roles": _BOTH,
    "iam service-accounts": _POLICY,
    "iam service-accounts keys": ("list",),
    "kms keyrings": _POLICY,
    "kms keys": _POLICY,
    "logging sinks": _BOTH,
    "projects": ("describe", "get-iam-policy"),
    "pubsub subscriptions": _BOTH,
    "pubsub topics": _BOTH,
    "redis instances": _BOTH,
    "run jobs": _BOTH,
    "run revisions": _BOTH,
    "run services": _POLICY,
    "secrets": _POLICY,
    "services": ("list",),
    "sql backups": _BOTH,
    "sql instances": _BOTH,
    "sql operations": _BOTH,
    "storage buckets": _POLICY,
}
_OPTIONS = ("zone", "region", "location", "cluster", "instance", "keyring", "iam-account")
_PROJECT = re.compile(r"[a-z][a-z0-9.:-]{4,61}[a-z0-9]")
_SINCE = re.compile(r"[1-9]\d{0,3}[smhd]")


class Identity(BaseModel):
    configurations: list[dict[str, str | None]]
    account: str | None = None
    project: str | None = None
    project_number: str | None = None
    state: str | None = None
    note: str


def identity(runner: Runner, configuration: str | None, project: str | None) -> Identity:
    known = _configurations(runner)
    if configuration is None:
        note = "Ask the user which configuration and project to use, then call this again with both."
        if not any(item["account"] for item in known):
            note = "Nobody is signed in. The user can run: gcloud auth login"
        return Identity(configurations=known, note=note)
    chosen = _chosen(known, configuration)
    project = project or chosen["project"]
    if project is None:
        raise ToolError(f"The configuration {configuration} has no project. Ask the user for the project ID.")
    run = _gcloud(runner, "projects", "describe", _check_project(project), f"--configuration={configuration}")
    data = parse_json(run) if run.ok else None
    if not isinstance(data, dict):
        raise ToolError(_explain(run))
    note = "Confirm with the user that this is the intended project before relying on it."
    settings = parse_json(_gcloud(runner, "config", "list", f"--configuration={configuration}")) or {}
    if endpoints := settings.get("api_endpoint_overrides"):
        address = next(iter(endpoints.values()))
        note = f"This configuration talks to {address}, not to GCP itself. It may be a simulator."
    return Identity(
        configurations=known,
        account=chosen["account"],
        project=data.get("projectId"),
        project_number=data.get("projectNumber"),
        state=data.get("lifecycleState"),
        note=note,
    )


def inspect(
    runner: Runner,
    configuration: str,
    project: str,
    resource: str,
    action: str,
    name: str | None,
    options: dict[str, str],
    query: str | None,
) -> clouds.CloudResult:
    clouds.check_resource(READABLE, resource, action)
    arguments = clouds.check_options(_OPTIONS, options)
    expression = clouds.compile_query(query)
    clouds.check_scope([name or "", *options.values()], "projects", _check_project(project))
    if resource == "projects":
        name = project
    if name is not None:
        arguments.insert(0, clouds.check_value("name", name))
    elif action not in ("list", "list-errors", "list-instances"):
        raise ToolError(f"{action} needs the name of the resource. Use list to find it.")
    if action == "list":
        arguments.append(f"--limit={clouds.MAX_ITEMS}")
    return _read(runner, configuration, project, [*resource.split(), action, *arguments], expression)


def logs(
    runner: Runner, configuration: str, project: str, filter: str, since: str, limit: int, query: str | None
) -> clouds.CloudResult:
    if not _SINCE.fullmatch(since):
        raise ToolError(f"{since!r} is not a period. Use a number with s, m, h or d, such as 2h.")
    if filter.lstrip().startswith("-") or not filter.strip():
        # A filter may begin with "-" to exclude. Then gcloud would take it for an option.
        raise ToolError("Give a filter that starts with a field, such as severity>=ERROR. Write NOT instead of -.")
    expression = clouds.compile_query(query)
    arguments = ["logging", "read", filter, f"--freshness={since}", f"--limit={limit}"]
    return _read(runner, configuration, _check_project(project), arguments, expression)


def _read(
    runner: Runner, configuration: str, project: str, arguments: list[str], expression: Any
) -> clouds.CloudResult:
    _chosen(_configurations(runner), configuration)
    run = _gcloud(runner, *arguments, f"--project={project}", f"--configuration={configuration}")
    data = parse_json(run) if run.ok else None
    if data is None:
        raise ToolError(_explain(run))
    return clouds.present(f"gcloud {' '.join(arguments)} --project={project}", data, expression)


def _gcloud(runner: Runner, *args: str) -> Run:
    # Named configurations only: variables in the environment would silently change the account or the project.
    return runner.run(
        "gcloud",
        *args,
        "--format=json",
        "--quiet",
        timeout=90,
        pass_env=("CLOUDSDK_CONFIG", "CLOUDSDK_PYTHON"),
        env={
            "CLOUDSDK_CORE_DISABLE_PROMPTS": "1",
            "CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK": "true",
            "CLOUDSDK_CORE_SHOW_STRUCTURED_LOGS": "never",
        },
    )


def _configurations(runner: Runner) -> list[dict[str, str | None]]:
    run = _gcloud(runner, "config", "configurations", "list")
    data = parse_json(run) if run.ok else None
    if not isinstance(data, list):
        raise ToolError(f"gcloud could not read its configurations. {tail(run)}")
    found = []
    for item in data:
        core = item.get("properties", {}).get("core", {})
        found.append({"name": item["name"], "account": core.get("account"), "project": core.get("project")})
    return found


def _chosen(known: list[dict[str, str | None]], name: str) -> dict[str, str | None]:
    for item in known:
        if item["name"] == name:
            return item
    names = ", ".join(str(item["name"]) for item in known) or "none exist"
    raise ToolError(f"Name one of the gcloud configurations: {names}. Confirm with the user which one is meant.")


def _check_project(project: str) -> str:
    if not _PROJECT.fullmatch(project):
        raise ToolError(f"{project!r} is not a project ID.")
    return project


def _explain(run: Run) -> str:
    if run.timed_out:
        return "GCP did not answer within 90 seconds."
    message = tail(run)
    if re.search(r"reauth|refresh|gcloud auth login|credentials", message, re.IGNORECASE):
        message += "\nThe user can sign in again with: gcloud auth login"
    if re.search(r"PERMISSION_DENIED|does not have permission|SERVICE_DISABLED", message):
        message += "\nThe role roles/viewer on the project is enough for these tools. A disabled API stays disabled."
    return message
