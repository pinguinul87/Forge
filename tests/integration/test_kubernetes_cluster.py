"""Inspection of a real cluster.

Set PLATFORM_AGENT_TEST_KUBECONFIG to the kubeconfig of a disposable cluster, for example one from
`kind create cluster --kubeconfig <file>`. The test creates and deletes its own namespace there.
"""

import os
import secrets
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

KUBECONFIG = os.environ.get("PLATFORM_AGENT_TEST_KUBECONFIG", "")
NAMESPACE = f"platform-agent-test-{secrets.token_hex(3)}"
MANIFEST = """
apiVersion: v1
kind: Pod
metadata: {name: crasher, labels: {app: crasher}}
spec:
  containers:
    - name: main
      image: registry.k8s.io/e2e-test-images/busybox:1.29-4
      command: [sh, -c, "echo database refused; exit 3"]
      env: [{name: DB_PASSWORD, value: hunter2xyz}]
"""

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.usefixtures("operation"),
    pytest.mark.skipif(not KUBECONFIG, reason="PLATFORM_AGENT_TEST_KUBECONFIG is not set"),
]


@pytest.fixture
def context(real_tools: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("KUBECONFIG", KUBECONFIG)

    def kubectl(*args: str, text: str | None = None) -> str:
        command = [str(real_tools / "kubectl"), *args]
        return subprocess.run(command, input=text, check=True, capture_output=True, text=True).stdout

    kubectl("create", "namespace", NAMESPACE)
    for _ in range(30):  # the default service account appears a moment after the namespace
        if kubectl("get", "serviceaccounts", "-n", NAMESPACE, "-o", "name"):
            break
        time.sleep(1)
    kubectl("apply", "-n", NAMESPACE, "-f", "-", text=MANIFEST)
    restarts = "jsonpath={.items[*].status.containerStatuses[*].restartCount}"
    for _ in range(60):
        if int(kubectl("get", "pods", "-n", NAMESPACE, "-o", restarts) or 0) >= 1:
            break
        time.sleep(1)
    yield kubectl("config", "current-context").strip()
    kubectl("delete", "namespace", NAMESPACE, "--wait=false")


async def test_crashing_pod_can_be_diagnosed(agent, context: str) -> None:
    base = {"context": context, "namespace": NAMESPACE}
    # The pod keeps restarting, so its status is not stable, but its name and last exit code are.
    assert "crasher" in (await agent("kubernetes_inspect", action="get", kind="pods", **base))["output"]
    described = await agent("kubernetes_inspect", action="describe", kind="pod", name="crasher", **base)
    assert "Exit Code:    3" in described["output"]
    for previous in (True, False) * 10:  # each log is deleted soon after the next restart
        logs = await agent("kubernetes_inspect", action="logs", name="crasher", previous=previous, **base)
        if "database refused" in logs["output"]:
            break
        assert logs["note"] or not previous
        time.sleep(1)
    assert "database refused" in logs["output"]
    assert "Started" in (await agent("kubernetes_inspect", action="events", name="crasher", **base))["output"]
    pod = await agent("kubernetes_inspect", action="get", kind="pod", name="crasher", **base)
    assert "hunter2xyz" not in pod["output"] + described["output"]
    assert "nodes" not in await agent.error("kubernetes_inspect", action="get", kind="pod", name="absent", **base)
    nodes = await agent("kubernetes_inspect", action="get", kind="nodes", context=context)
    assert "Ready" in nodes["output"]

    # The pod has no Deployment. That it keeps failing must be reported all the same.
    for _ in range(60):
        live = await agent("kubernetes_reliability", context=context, namespace=NAMESPACE)
        if live["findings"]:
            break
        time.sleep(1)
    assert live["findings"][0]["location"] == f"{NAMESPACE}/Pod/crasher"
    system = await agent("kubernetes_reliability", context=context, namespace="kube-system")
    found = {(finding["rule"], finding["location"]) for finding in system["findings"]}
    assert ("no-disruption-budget", "kube-system/Deployment/coredns") in found
