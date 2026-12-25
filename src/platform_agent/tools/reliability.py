"""Reliability review of Kubernetes workloads, from a live cluster or from manifests in a workspace."""

import json
from pathlib import Path
from typing import Any

import yaml

from platform_agent.tools import kubernetes
from platform_agent.tools.report import Check, Finding, Report, ToolError, build_report, result_check
from platform_agent.tools.runner import Runner

_KINDS = "deployments.apps,statefulsets.apps,daemonsets.apps,poddisruptionbudgets.policy"
_LIVE_KINDS = f"{_KINDS},horizontalpodautoscalers.autoscaling,pods"
_WORKLOADS = ("Deployment", "StatefulSet", "DaemonSet")
_SKIPPED_DIRS = frozenset({"node_modules", ".terraform", "vendor", ".venv"})
_MAX_FILES = 2_000
_RESTARTS = 5
_STARTING = ("ContainerCreating", "PodInitializing")

Object = dict[str, Any]


def review_cluster(runner: Runner, context: str | None, namespace: str) -> Report:
    text = kubernetes.read_json(runner, context, namespace, _LIVE_KINDS)
    try:
        items: list[Object] = json.loads(text)["items"]
    except (ValueError, KeyError) as error:
        raise ToolError("kubectl did not return a list of objects.") from error
    findings = review(items) + _state(items)
    return _report(items, findings, f"{context}/{namespace}", [])


def review_directory(directory: Path) -> Report:
    items, notes, unreadable = [], [], 0
    files = [path for path in sorted(directory.rglob("*")) if path.suffix in (".yaml", ".yml", ".json")]
    files = [path for path in files if not _SKIPPED_DIRS & set(path.relative_to(directory).parts)]
    for path in files[:_MAX_FILES]:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
            continue
        try:
            documents = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
        except (yaml.YAMLError, UnicodeDecodeError, OSError):
            unreadable += 1  # often a Helm template
            continue
        for document in documents:
            if isinstance(document, dict) and document.get("kind") == "List":
                items += [item for item in document.get("items") or [] if isinstance(item, dict)]
            elif isinstance(document, dict) and document.get("kind"):
                items.append(document)
    if unreadable:
        notes.append(f"{unreadable} files are not plain YAML, for example Helm templates. Render them and review that.")
    if len(files) > _MAX_FILES:
        notes.append(f"Only the first {_MAX_FILES} files were read.")
    return _report(items, review(items), str(directory), notes)


def review(items: list[Object]) -> list[Finding]:
    """Check what the objects declare. Every rule follows references/kubernetes-workload-baseline.md."""
    budgets = [item for item in items if item.get("kind") == "PodDisruptionBudget"]
    scalers = [item for item in items if item.get("kind") == "HorizontalPodAutoscaler"]
    findings = []
    for item in items:
        if item.get("kind") in _WORKLOADS:
            findings += _workload(item, budgets, scalers)
    return findings


def _workload(item: Object, budgets: list[Object], scalers: list[Object]) -> list[Finding]:
    kind, findings = item["kind"], []
    where = _where(item)
    spec: Object = item.get("spec") or {}
    template: Object = spec.get("template") or {}
    pod: Object = template.get("spec") or {}

    def add(severity: str, rule: str, message: str) -> None:
        findings.append(Finding(source="reliability", severity=severity, rule=rule, location=where, message=message))

    for container in pod.get("containers") or []:
        name = container.get("name")
        resources: Object = container.get("resources") or {}
        # Kubernetes uses a limit as the request when no request is given.
        requested = {**(resources.get("limits") or {}), **(resources.get("requests") or {})}
        if missing := [key for key in ("cpu", "memory") if key not in requested]:
            add("medium", "no-requests", f"{name} requests no {' or '.join(missing)}, so scheduling is a guess.")
        if "memory" not in (resources.get("limits") or {}):
            add("medium", "no-memory-limit", f"{name} has no memory limit, so a leak affects the whole node.")
        if kind != "DaemonSet" and not container.get("readinessProbe"):
            add("medium", "no-readiness", f"{name} has no readiness probe, so it gets traffic before it can answer.")
        image = str(container.get("image", ""))
        tag = image.rsplit("/", 1)[-1].partition(":")[2]
        if "@sha256:" not in image and tag in ("", "latest"):
            add("medium", "mutable-image", f"{name} uses {image or 'no image'}: two replicas can run different code.")
    if kind == "DaemonSet":
        return findings

    replicas = _replicas(item, scalers)
    if replicas == 0:
        return findings
    if replicas == 1:
        add("high", "single-replica", "One replica: a node drain, a crash or a bad rollout is an outage.")
        return findings
    if not pod.get("topologySpreadConstraints") and not (pod.get("affinity") or {}).get("podAntiAffinity"):
        add("low", "no-spread", f"{replicas} replicas without spread rules can end up in the same zone.")
    if (spec.get("strategy") or {}).get("type") == "Recreate":
        add("medium", "recreate", "The Recreate strategy stops every replica during each rollout.")
    labels = (template.get("metadata") or {}).get("labels") or {}
    matching = [budget for budget in budgets if _same_namespace(budget, item) and _selects(budget, labels)]
    if not matching:
        add(
            "medium", "no-disruption-budget", "No PodDisruptionBudget: node maintenance can stop every replica at once."
        )
    for budget in matching:
        if _blocks(budget.get("spec") or {}, replicas):
            name = budget["metadata"]["name"]
            add("high", "blocking-budget", f"PodDisruptionBudget {name} permits no disruption, so nodes cannot drain.")
    return findings


def _state(items: list[Object]) -> list[Finding]:
    """What the cluster reports right now."""
    findings = []

    def add(item: Object, rule: str, message: str) -> None:
        location = _where(item)
        findings.append(Finding(source="live state", severity="high", rule=rule, location=location, message=message))

    for item in items:
        status: Object = item.get("status") or {}
        if item.get("kind") in ("Deployment", "StatefulSet"):
            wanted = (item.get("spec") or {}).get("replicas", 1)
            ready = status.get("readyReplicas", 0)
            if ready < wanted:
                add(item, "not-ready", f"{ready} of {wanted} replicas are ready.")
        elif item.get("kind") == "Pod":
            for container in status.get("containerStatuses") or []:
                name, restarts = container["name"], container.get("restartCount", 0)
                state: Object = container.get("state") or {}
                stopped = state.get("terminated") or {}
                previous = (container.get("lastState") or {}).get("terminated") or {}
                waiting = (state.get("waiting") or {}).get("reason")
                if "OOMKilled" in (stopped.get("reason"), previous.get("reason")):
                    add(item, "out-of-memory", f"{name} was killed for exceeding its memory limit.")
                elif waiting and waiting not in _STARTING:
                    add(item, "not-starting", f"{name} is waiting: {waiting}, after {restarts} restarts.")
                elif stopped.get("exitCode"):
                    # Between two attempts Kubernetes can show this instead of CrashLoopBackOff.
                    add(item, "crashing", f"{name} stopped with exit code {stopped['exitCode']}, {restarts} restarts.")
                elif restarts >= _RESTARTS:
                    reason = previous.get("reason") or "unknown reason"
                    add(item, "restarting", f"{name} restarted {restarts} times ({reason}).")
    return findings


def _report(items: list[Object], findings: list[Finding], place: str, notes: list[str]) -> Report:
    count = sum(item.get("kind") in _WORKLOADS for item in items)
    if not count and not findings:
        detail = f"No Deployment, StatefulSet or DaemonSet was found in {place}."
        return build_report([Check(name="reliability", status="skipped", detail=detail)], [], notes)
    check = result_check("reliability", findings)
    check.detail += f" in {count} workloads"
    notes = [
        *notes,
        "This covers what Kubernetes objects declare. Dependencies, timeouts, backups and SLOs need a review with "
        "the user: skills/sre/SKILL.md.",
    ]
    return build_report([check], findings, notes)


def _replicas(item: Object, scalers: list[Object]) -> int:
    for scaler in scalers:
        spec = scaler.get("spec") or {}
        target = spec.get("scaleTargetRef") or {}
        same = target.get("kind") == item["kind"] and target.get("name") == item["metadata"]["name"]
        if same and _same_namespace(scaler, item):
            return int(spec.get("minReplicas") or 1)
    replicas = (item.get("spec") or {}).get("replicas")
    return 1 if replicas is None else int(replicas)


def _selects(budget: Object, labels: dict[str, str]) -> bool:
    selector = (budget.get("spec") or {}).get("selector") or {}
    if selector.get("matchExpressions"):
        return True  # not evaluated here, so give it the benefit of the doubt
    wanted = selector.get("matchLabels") or {}
    return all(labels.get(key) == value for key, value in wanted.items())


def _blocks(spec: Object, replicas: int) -> bool:
    if "maxUnavailable" in spec:
        return str(spec["maxUnavailable"]) in ("0", "0%")
    minimum = str(spec.get("minAvailable", 0))
    return minimum == "100%" or (minimum.isdigit() and int(minimum) >= replicas)


def _same_namespace(one: Object, other: Object) -> bool:
    return (one.get("metadata") or {}).get("namespace") == (other.get("metadata") or {}).get("namespace")


def _where(item: Object) -> str:
    metadata = item.get("metadata") or {}
    return "/".join(filter(None, [metadata.get("namespace"), item["kind"], metadata.get("name")]))
