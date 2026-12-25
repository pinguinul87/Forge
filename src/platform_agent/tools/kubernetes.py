"""Kubernetes: read-only inspection of an explicitly named context."""

import json
import re
from typing import Any, Literal

import yaml
from pydantic import BaseModel

from platform_agent.security.redaction import redact_value
from platform_agent.tools.report import ToolError, tail
from platform_agent.tools.runner import Run, Runner

Action = Literal["contexts", "get", "describe", "logs", "events", "rollout_status"]

_NAME = re.compile(r"[a-z0-9]([a-z0-9.:-]*[a-z0-9])?")
_KIND = re.compile(r"[a-zA-Z]+(\.[a-z0-9.-]+)?")
_SELECTOR = re.compile(r"[\w./=!,() -]+")
_SINCE = re.compile(r"\d+[smh]")
_MAX_CHARS = 30_000
# kubectl prints this in place of the log, and still reports success.
_LOG_GONE = "unable to retrieve container logs"


class Inspection(BaseModel):
    context: str | None
    namespace: str | None
    command: str
    output: str
    truncated: bool
    note: str | None = None


def inspect(
    runner: Runner,
    action: Action,
    *,
    context: str | None = None,
    namespace: str | None = None,
    kind: str | None = None,
    name: str | None = None,
    selector: str | None = None,
    container: str | None = None,
    previous: bool = False,
    since: str | None = None,
    tail_lines: int = 200,
) -> Inspection:
    if action == "contexts":
        contexts = _contexts(runner)
        current = _kubectl(runner, "config", "current-context")
        listed = "\n".join(contexts) or "none"
        output = f"Current: {current.stdout.strip() or 'none'}\nAvailable:\n{listed}"
        return _result(None, None, "kubectl config get-contexts", output)
    _check_context(runner, context)
    _validate("kind", kind, _KIND)
    _validate("name", name, _NAME)
    _validate("namespace", namespace, _NAME)
    _validate("container", container, _NAME)
    _validate("selector", selector, _SELECTOR)
    _validate("since", since, _SINCE)
    if kind and kind.lower().split(".")[0] in ("secret", "secrets"):
        raise ToolError("Secrets are not read. Check which keys exist with: kubectl describe secret <name>")

    scope = [f"--namespace={namespace}"] if namespace else ["--all-namespaces"]
    args = [f"--context={context}", "--request-timeout=20s"]
    if action == "get":
        if name:
            args += ["get", _need("kind", kind), name, *_single(scope), "--output=json"]
        else:
            args += ["get", _need("kind", kind), *scope, *_selected(selector), "--output=wide"]
    elif action == "describe":
        if not name and not selector:
            raise ToolError("describe needs a name or a selector.")
        args += [
            "describe",
            _need("kind", kind),
            *([name] if name else []),
            *_single(scope),
            *_selected(selector),
        ]
    elif action == "logs":
        if not name and not selector:
            raise ToolError("logs needs a pod name or a selector.")
        target = [name] if name else _selected(selector)
        args += ["logs", *target, f"--namespace={_need('namespace', namespace)}", f"--tail={tail_lines}"]
        args += ["--timestamps", "--prefix"]
        args += [f"--container={container}"] if container else ["--all-containers"]
        args += ["--previous"] if previous else []
        args += [f"--since={since}"] if since else []
    elif action == "events":
        args += ["get", "events", *scope, "--sort-by=.lastTimestamp", "--output=wide"]
        args += [f"--field-selector=involvedObject.name={name}"] if name else []
    else:
        target_kind = _need("kind", kind).lower()
        args += ["rollout", "status", f"{target_kind}/{_need('name', name)}"]
        args += [f"--namespace={_need('namespace', namespace)}", "--watch=false"]

    run = _kubectl(runner, *args)
    if not run.ok:
        reason = "It took too long." if run.timed_out else tail(run)
        raise ToolError(f"kubectl {action} failed. {reason}")
    output = _readable(run.stdout) if action == "get" and name else run.stdout or run.stderr
    result = _result(context, namespace, "kubectl " + " ".join(args), output, from_end=action in ("logs", "events"))
    if action == "logs" and _LOG_GONE in output:
        result.note = (
            "The log of at least one container no longer exists on the node, so this output is incomplete. Try "
            f"again with previous={str(not previous).lower()}, or read the events and the exit code."
        )
    return result


def read_json(runner: Runner, context: str | None, namespace: str, kinds: str) -> str:
    """Get all objects of some kinds in one namespace, for another module to examine."""
    _check_context(runner, context)
    _validate("namespace", namespace, _NAME)
    scope = [f"--context={context}", f"--namespace={namespace}", "--request-timeout=20s"]
    run = _kubectl(runner, *scope, "get", kinds, "--output=json")
    if not run.ok:
        raise ToolError(f"kubectl get failed. {'It took too long.' if run.timed_out else tail(run)}")
    return run.stdout


def _check_context(runner: Runner, context: str | None) -> None:
    contexts = _contexts(runner)
    if context not in contexts:
        raise ToolError(
            f"Name one of the configured contexts: {', '.join(contexts) or 'none are configured'}. "
            "Confirm with the user which cluster is meant."
        )


def _kubectl(runner: Runner, *args: str) -> Run:
    # AWS_, GOOGLE_ and AZURE_ are for the sign-in plugins that kubeconfig files refer to.
    return runner.run("kubectl", *args, timeout=60, pass_env=("KUBECONFIG", "AWS_", "GOOGLE_", "CLOUDSDK_", "AZURE_"))


def _contexts(runner: Runner) -> list[str]:
    run = _kubectl(runner, "config", "get-contexts", "--output=name")
    if not run.ok:
        raise ToolError(f"kubectl could not read its configuration. {tail(run)}")
    return run.stdout.split()


def _readable(output: str) -> str:
    """Drop bookkeeping fields, and hide values whose name says they are secret."""
    try:
        data = json.loads(output)
    except ValueError:
        return output
    metadata: dict[str, Any] = data.get("metadata", {})
    metadata.pop("managedFields", None)
    # This annotation repeats the whole object as text, where names and values cannot be matched.
    metadata.get("annotations", {}).pop("kubectl.kubernetes.io/last-applied-configuration", None)
    return yaml.safe_dump(redact_value(data), sort_keys=False, allow_unicode=True)


def _result(
    context: str | None, namespace: str | None, command: str, output: str, from_end: bool = False
) -> Inspection:
    truncated = len(output) > _MAX_CHARS
    if truncated:
        output = output[-_MAX_CHARS:] if from_end else output[:_MAX_CHARS]
    return Inspection(context=context, namespace=namespace, command=command, output=output, truncated=truncated)


def _validate(field: str, value: str | None, pattern: re.Pattern[str]) -> None:
    # Also stops values that kubectl would read as options or as several resources.
    if value is not None and not pattern.fullmatch(value):
        raise ToolError(f"{value!r} is not a valid {field}.")


def _need(field: str, value: str | None) -> str:
    if value is None:
        raise ToolError(f"This action needs {field}.")
    return value


def _single(scope: list[str]) -> list[str]:
    # Without a namespace, a single object is looked up in the default one, or is cluster-wide.
    return [] if scope == ["--all-namespaces"] else scope


def _selected(selector: str | None) -> list[str]:
    return [f"--selector={selector}"] if selector else []
