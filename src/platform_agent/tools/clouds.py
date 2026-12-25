"""What reading GCP and Azure has in common: named resources, checked values, and answers without secrets.

Both CLIs have thousands of commands, and among those that only read, many return keys. So the readable resources
are listed one by one, and everything else is refused.
"""

import re
from collections.abc import Iterable, Mapping
from typing import Any

import jmespath
import yaml
from jmespath.exceptions import JMESPathError
from pydantic import BaseModel

from platform_agent.security.redaction import MASK, redact_value
from platform_agent.tools.report import ToolError

_MAX_CHARS = 30_000
MAX_ITEMS = 200
# No value starts with "-", which would make it an option, or with "@", with which az reads a local file.
_VALUE = re.compile(r"[A-Za-z0-9/*][\w ./:@+,=()*-]{0,511}")

# Fields that hold a secret, a script or the content of a request, under names that do not say so.
_HIDDEN = frozenset(
    {
        "clientKey", "sharedSecretHash", "sharedKey", "customData", "userData", "requestbody", "responseBody",
        "startupScript", "protectedSettings", "protectedParameters", "environmentVariables",
        "buildEnvironmentVariables", "administratorLoginPassword", "connectionString", "serializedRequest",
    }
)  # fmt: skip


class CloudResult(BaseModel):
    command: str
    output: str
    truncated: bool
    note: str | None = None


def check_resource(readable: Mapping[str, tuple[str, ...]], resource: str, action: str) -> None:
    if resource not in readable:
        raise ToolError(f"Refused: {resource!r} is not on the list of readable resources: {', '.join(readable)}.")
    if action not in readable[resource]:
        raise ToolError(f"Refused: {resource} {action}. Allowed for this resource: {', '.join(readable[resource])}.")


def check_scope(values: Iterable[str], kind: str, wanted: str) -> None:
    """Full resource names carry their own project or subscription. It must be the one the user confirmed."""
    for value in values:
        if "://" in value and not value.startswith("gs://"):
            raise ToolError(f"{value!r} is an address. Use the name of the resource.")
        for other in re.findall(rf"(?:^|/){kind}/([^/]+)", value):
            if other != wanted:
                raise ToolError(f"{value!r} is in another one of the {kind}. Confirm {other} with the user first.")


def check_options(allowed: tuple[str, ...], options: Mapping[str, str]) -> list[str]:
    """Turn options into arguments, each in one piece."""
    if unknown := sorted(set(options) - set(allowed)):
        raise ToolError(f"Refused option: {', '.join(unknown)}. Allowed: {', '.join(allowed)}.")
    return [f"--{name}={check_value(name, value)}" for name, value in options.items()]


def check_value(name: str, value: str) -> str:
    if not _VALUE.fullmatch(value):
        raise ToolError(f"{value!r} is not a valid {name}.")
    return value


def compile_query(query: str | None) -> Any:
    try:
        return jmespath.compile(query) if query else None
    except JMESPathError as error:
        raise ToolError(f"The query is not valid JMESPath: {error}") from error


def present(command: str, data: Any, expression: Any) -> CloudResult:
    notes = []
    if isinstance(data, list) and len(data) >= MAX_ITEMS:
        notes.append(f"Only the first {MAX_ITEMS} results were read. Narrow the request.")
    # Redact before the query, which could otherwise rename a field and so hide that it is a secret.
    data = redact_value(hide(data))
    if expression:
        try:
            data = expression.search(data)
        except JMESPathError as error:
            raise ToolError(f"The query failed: {error}") from error
    output = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=1000) if data else ""
    if not data:
        notes.append("The answer is empty. Check the project or subscription, the location, and the query.")
    return CloudResult(
        command=command, output=output[:_MAX_CHARS], truncated=len(output) > _MAX_CHARS, note=" ".join(notes) or None
    )


def hide(value: Any) -> Any:
    if isinstance(value, list):
        return [hide(item) for item in value]
    if not isinstance(value, dict):
        return value
    hidden: dict[str, Any] = {}
    for key, item in value.items():
        if key in _HIDDEN and item:
            hidden[key] = MASK
        elif key == "env" and isinstance(item, list):  # of containers
            hidden[key] = [{**entry, "value": MASK} if "value" in entry else entry for entry in item]
        elif key == "metadata" and isinstance(item, dict) and isinstance(item.get("items"), list):
            # Of virtual machines: start scripts, keys, and certificates of cluster nodes.
            hidden[key] = {**item, "items": [{**entry, "value": MASK} for entry in item["items"]]}
        else:
            hidden[key] = hide(item)
    return hidden
