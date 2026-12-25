"""Azure: identity and read-only commands in an explicitly named subscription, through the user's az CLI."""

import re

from pydantic import BaseModel

from platform_agent.tools import clouds
from platform_agent.tools.report import ToolError, parse_json, tail
from platform_agent.tools.runner import Run, Runner

_BOTH = ("list", "show")
READABLE: dict[str, tuple[str, ...]] = {
    "acr": _BOTH,
    "aks": _BOTH,
    "aks nodepool": _BOTH,
    "appservice plan": _BOTH,
    "containerapp": _BOTH,
    "functionapp": _BOTH,
    "group": _BOTH,
    "identity": _BOTH,
    "keyvault": _BOTH,
    "lock": ("list",),
    "monitor activity-log": ("list",),
    "monitor diagnostic-settings": ("list",),
    "monitor log-analytics workspace": _BOTH,
    "monitor metrics": ("list", "list-definitions"),
    "monitor metrics alert": _BOTH,
    "mysql flexible-server": _BOTH,
    "network application-gateway": (*_BOTH, "show-backend-health"),
    "network dns zone": _BOTH,
    "network lb": _BOTH,
    "network nat gateway": _BOTH,
    "network nsg": _BOTH,
    "network nsg rule": _BOTH,
    "network private-dns zone": _BOTH,
    "network private-endpoint": _BOTH,
    "network public-ip": _BOTH,
    "network route-table": _BOTH,
    "network vnet": _BOTH,
    "network vnet subnet": _BOTH,
    "policy assignment": ("list",),
    "postgres flexible-server": _BOTH,
    "redis": _BOTH,
    "resource": ("list",),
    "role assignment": ("list",),
    "role definition": ("list",),
    "sql db": _BOTH,
    "sql server": _BOTH,
    "storage account": _BOTH,
    "vm": (*_BOTH, "get-instance-view", "list-usage"),
    "vmss": _BOTH,
    "webapp": _BOTH,
}
_OPTIONS = (
    "resource-group", "location", "server", "cluster-name", "vnet-name", "nsg-name", "resource", "scope", "assignee",
    "metrics", "aggregation", "interval", "offset", "start-time", "end-time", "status", "resource-id",
)  # fmt: skip


class Subscription(BaseModel):
    name: str
    id: str
    tenant: str | None
    user: str | None
    cloud: str = "AzureCloud"


class Identity(BaseModel):
    subscriptions: list[Subscription]
    subscription: Subscription | None = None
    resource_groups: int | None = None
    note: str


def identity(runner: Runner, subscription: str | None) -> Identity:
    known = _subscriptions(runner)
    if subscription is None:
        note = "Ask the user which subscription to use, then call this again with it."
        if not known:
            note = "Nobody is signed in. The user can run: az login"
        return Identity(subscriptions=known, note=note)
    chosen = _chosen(known, subscription)
    # The list comes from a local file. This shows that the sign-in still works.
    run = _az(runner, "group", "list", f"--subscription={chosen.id}")
    groups = parse_json(run) if run.ok else None
    if not isinstance(groups, list):
        raise ToolError(_explain(run))
    note = "Confirm with the user that this is the intended subscription before relying on it."
    if chosen.cloud != "AzureCloud":
        note = f"This subscription is in the cloud {chosen.cloud!r}, not in the public Azure cloud. " + note
    return Identity(
        subscriptions=known,
        subscription=chosen,
        resource_groups=len(groups),
        note=note,
    )


def inspect(
    runner: Runner,
    subscription: str,
    resource: str,
    action: str,
    name: str | None,
    options: dict[str, str],
    query: str | None,
) -> clouds.CloudResult:
    clouds.check_resource(READABLE, resource, action)
    arguments = clouds.check_options(_OPTIONS, options)
    expression = clouds.compile_query(query)
    if name is not None:
        arguments.insert(0, f"--name={clouds.check_value('name', name)}")
    elif action.startswith("show"):
        raise ToolError(f"{action} needs the name of the resource. Use list to find it.")
    if resource == "monitor activity-log":
        if not {"offset", "start-time"} & options.keys():
            raise ToolError("The activity log needs offset, such as 6h, or start-time, to bound the search.")
        arguments.append(f"--max-events={clouds.MAX_ITEMS}")
    chosen = _chosen(_subscriptions(runner), subscription)
    clouds.check_scope([name or "", *options.values()], "subscriptions", chosen.id)
    run = _az(runner, *resource.split(), action, *arguments, f"--subscription={chosen.id}")
    data = parse_json(run) if run.ok else None
    if data is None and (not run.ok or run.stdout.strip()):
        raise ToolError(_explain(run))
    command = f"az {resource} {action} {' '.join([*arguments, f'--subscription={chosen.id}'])}"
    return clouds.present(command, data, expression)


def _az(runner: Runner, *args: str) -> Run:
    return runner.run(
        "az",
        *args,
        "--output=json",
        timeout=90,
        pass_env=("AZURE_CONFIG_DIR",),
        env={
            "AZURE_CORE_ONLY_SHOW_ERRORS": "true",
            "AZURE_CORE_NO_COLOR": "true",
            # Otherwise az may install an extension from the internet to run a command.
            "AZURE_EXTENSION_USE_DYNAMIC_INSTALL": "no",
        },
    )


def _subscriptions(runner: Runner) -> list[Subscription]:
    run = _az(runner, "account", "list")
    data = parse_json(run) if run.ok else None
    if not isinstance(data, list):
        raise ToolError(f"The Azure CLI could not list its subscriptions. {tail(run)}")
    return [
        Subscription(
            name=item["name"],
            id=item["id"],
            tenant=item.get("tenantId"),
            user=item.get("user", {}).get("name"),
            cloud=item.get("cloudName", "AzureCloud"),
        )
        for item in data
    ]


def _chosen(known: list[Subscription], wanted: str) -> Subscription:
    found = [item for item in known if wanted in (item.id, item.name)]
    if len(found) == 1:
        return found[0]
    if found:
        raise ToolError(f"Several subscriptions are named {wanted!r}. Use the ID.")
    names = ", ".join(f"{item.name} ({item.id})" for item in known) or "none, because nobody is signed in"
    raise ToolError(f"Name one of the subscriptions: {names}. Confirm with the user which one is meant.")


def _explain(run: Run) -> str:
    if run.timed_out:
        return "Azure did not answer within 90 seconds."
    message = tail(run)
    if re.search(r"az login|AADSTS|expired", message):
        message += "\nThe user can sign in again with: az login"
    if "AuthorizationFailed" in message:
        message += "\nThe role Reader on the subscription is enough for these tools."
    return message
