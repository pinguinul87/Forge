from pathlib import Path
from typing import Any

import pytest
import yaml

from platform_agent.knowledge import KNOWLEDGE_ROOT
from platform_agent.tools.reliability import _state, review, review_directory
from platform_agent.tools.report import Report

LABELS = {"app": "web"}


def deployment(replicas: int | None = 3, container: dict[str, Any] | None = None, **pod: Any) -> dict[str, Any]:
    good = {
        "name": "web",
        "image": "registry.example.com:5000/web:1.2",
        "resources": {"requests": {"cpu": "1", "memory": "1Gi"}, "limits": {"memory": "1Gi"}},
        "readinessProbe": {"httpGet": {"path": "/"}},
    }
    spread = {"topologySpreadConstraints": [{"maxSkew": 1}]}
    spec = {
        "template": {
            "metadata": {"labels": LABELS},
            "spec": {"containers": [{**good, **(container or {})}], **spread, **pod},
        }
    }
    if replicas is not None:
        spec["replicas"] = replicas  # type: ignore[assignment]
    return {"kind": "Deployment", "metadata": {"name": "web"}, "spec": spec}


def budget(labels: dict[str, str] = LABELS, **spec: Any) -> dict[str, Any]:
    spec = spec or {"maxUnavailable": 1}
    selector = {"selector": {"matchLabels": labels}}
    return {"kind": "PodDisruptionBudget", "metadata": {"name": "web"}, "spec": {**selector, **spec}}


def rules(*items: dict[str, Any]) -> set[str]:
    return {finding.rule for finding in review(list(items))}


def test_a_workload_that_follows_the_baseline_has_no_findings() -> None:
    assert rules(deployment(), budget()) == set()


@pytest.mark.parametrize(
    ("items", "rule"),
    [
        ([deployment(1)], "single-replica"),
        ([deployment(None)], "single-replica"),
        ([deployment()], "no-disruption-budget"),
        ([deployment(), budget({"app": "other"})], "no-disruption-budget"),
        ([deployment(), budget(maxUnavailable=0)], "blocking-budget"),
        ([deployment(), budget(minAvailable=3)], "blocking-budget"),
        ([deployment(), budget(minAvailable="100%")], "blocking-budget"),
        ([deployment(topologySpreadConstraints=[]), budget()], "no-spread"),
        ([deployment(container={"readinessProbe": None}), budget()], "no-readiness"),
        ([deployment(container={"image": "registry.example.com:5000/web"}), budget()], "mutable-image"),
        ([deployment(container={"image": "web:latest"}), budget()], "mutable-image"),
        ([deployment(container={"resources": {}}), budget()], "no-memory-limit"),
        ([deployment(container={"resources": {"limits": {"memory": "1Gi"}}}), budget()], "no-requests"),
    ],
)
def test_each_weakness_is_reported(items: list[dict[str, Any]], rule: str) -> None:
    assert rule in rules(*items)


def test_an_autoscaler_decides_the_minimum() -> None:
    target = {"kind": "Deployment", "name": "web"}
    scaler = {
        "kind": "HorizontalPodAutoscaler",
        "metadata": {"name": "web"},
        "spec": {"scaleTargetRef": target, "minReplicas": 2},
    }
    assert "single-replica" not in rules(deployment(None), scaler, budget())
    scaler["spec"]["minReplicas"] = 1  # type: ignore[index]
    assert "single-replica" in rules(deployment(3), scaler, budget())


def test_scaled_to_zero_and_daemonsets_are_not_judged_on_replicas() -> None:
    assert rules(deployment(0)) == set()
    assert rules({**deployment(None), "kind": "DaemonSet"}) == set()


def test_live_state_names_the_failing_pods() -> None:
    def pod(name: str, **status: Any) -> dict[str, Any]:
        container = {"name": "main", "restartCount": 0, "state": {"running": {}}, **status}
        return {"kind": "Pod", "metadata": {"name": name}, "status": {"containerStatuses": [container]}}

    items = [
        {**deployment(3), "status": {"readyReplicas": 1}},
        {**deployment(2), "status": {"readyReplicas": 2}},
        pod("fine", restartCount=2),
        pod("oom", restartCount=1, lastState={"terminated": {"reason": "OOMKilled"}}),
        pod("crash", restartCount=1, state={"waiting": {"reason": "CrashLoopBackOff"}}),
        pod("starting", state={"waiting": {"reason": "ContainerCreating"}}),
        pod("image", state={"waiting": {"reason": "ErrImagePull"}}),
        pod("between", restartCount=1, state={"terminated": {"reason": "Error", "exitCode": 3}}),
        pod("done", state={"terminated": {"reason": "Completed", "exitCode": 0}}),
        pod("flaky", restartCount=9, lastState={"terminated": {"reason": "Error"}}),
    ]
    found = {finding.location.split("/")[-1]: finding.rule for finding in _state(items)}
    assert found == {
        "web": "not-ready",
        "oom": "out-of-memory",
        "crash": "not-starting",
        "image": "not-starting",
        "between": "crashing",
        "flaky": "restarting",
    }


def reviewed(folder: Path) -> Report:
    return review_directory(folder)


def test_manifests_are_read_from_a_directory(tmp_path: Path) -> None:
    (tmp_path / "all.yaml").write_text(yaml.safe_dump_all([deployment(1), None, {"no": "kind"}]))
    (tmp_path / "chart.yaml").write_text("kind: {{ .Values.kind }}\n  - broken: [")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules/x.yaml").write_text(yaml.safe_dump(deployment(1)))
    (tmp_path / "outside.yaml").symlink_to("/etc/hosts")
    report = reviewed(tmp_path)
    assert [finding.rule for finding in report.findings] == ["single-replica"]
    assert not report.passed
    assert "1 files are not plain YAML" in report.notes[0]


def test_nothing_to_review_is_not_a_pass(tmp_path: Path) -> None:
    report = reviewed(tmp_path)
    assert not report.passed
    assert report.checks[0].status == "skipped"


def test_our_own_template_follows_the_baseline() -> None:
    folder = KNOWLEDGE_ROOT / "templates/kubernetes-web-service"
    items = [item for file in folder.glob("*.yaml") for item in yaml.safe_load_all(file.read_text())]
    assert review(items) == []
    without_scaler = [item for item in items if item["kind"] != "HorizontalPodAutoscaler"]
    assert {finding.rule for finding in review(without_scaler)} == {"single-replica"}
