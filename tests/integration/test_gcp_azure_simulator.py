"""The real gcloud and az, against simulators.

    docker run --rm -p 127.0.0.1:4588:4588 -e FLOCI_GCP_SERVICES_GKE_MOCK=true floci/floci-gcp
    docker run --rm -p 127.0.0.1:4577:4577 -e FLOCI_AZ_TLS_ENABLED=true floci/floci-az

Then set PLATFORM_AGENT_TEST_GCP_ENDPOINT=http://localhost:4588 and
PLATFORM_AGENT_TEST_AZURE_ENDPOINT=https://localhost:4577. Both CLIs get their own configuration folder.
"""

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("operation")]

GCP = os.environ.get("PLATFORM_AGENT_TEST_GCP_ENDPOINT")
AZURE = os.environ.get("PLATFORM_AGENT_TEST_AZURE_ENDPOINT")
SECRET = "hunter2" + "xyz"
Cli = Callable[..., str]


def cli(name: str) -> Cli:
    program = shutil.which(name)
    if program is None:
        pytest.skip(f"{name} is not installed")

    def run(*arguments: str) -> str:
        done = subprocess.run([program, *arguments], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        assert done.returncode == 0, done.stderr
        return done.stdout

    return run


@pytest.fixture
def gcloud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Cli:
    folder = tmp_path / "gcloud"
    (folder / "configurations").mkdir(parents=True)
    apis = ("cloudresourcemanager", "pubsub", "secretmanager", "container", "logging", "iam")
    overrides = "\n".join(f"{api} = {GCP}/" for api in apis)
    (folder / "configurations/config_local").write_text(
        "[core]\naccount = tester@example.com\nproject = shop-dev\n[auth]\ndisable_credentials = true\n"
        f"[api_endpoint_overrides]\n{overrides}\n"
    )
    (folder / "active_config").write_text("local")
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(folder))
    return cli("gcloud")


@pytest.mark.skipif(not GCP, reason="set PLATFORM_AGENT_TEST_GCP_ENDPOINT")
async def test_gcp(agent, gcloud: Cli, tmp_path: Path) -> None:
    identity = await agent("gcp_identity", configuration="local")
    assert (identity["project"], identity["account"]) == ("shop-dev", "tester@example.com")
    assert "simulator" in identity["note"]

    call = {"configuration": "local", "project": "shop-dev"}
    if "orders" not in gcloud("pubsub", "topics", "list", "--format=value(name)"):
        gcloud("pubsub", "topics", "create", "orders")
        (tmp_path / "value").write_text(SECRET)
        gcloud("secrets", "create", "db-password", f"--data-file={tmp_path / 'value'}")
    topics = await agent("gcp_inspect", **call, resource="pubsub topics", action="list", query="[].name")
    assert "projects/shop-dev/topics/orders" in topics["output"]
    described = await agent("gcp_inspect", **call, resource="secrets", action="describe", name="db-password")
    assert "db-password" in described["output"]
    assert SECRET not in json.dumps(described)
    message = await agent.error("gcp_inspect", **call, resource="secrets", action="describe", name="missing")
    assert "NOT_FOUND" in message or "not found" in message.lower()

    gcloud("logging", "write", "app", f"login failed, password={SECRET}", "--severity=ERROR")
    logs = await agent("gcp_logs", **call, filter="severity>=ERROR", since="10m")
    assert "login failed" in logs["output"]
    assert SECRET not in json.dumps(logs)


@pytest.fixture
def az(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Cli:
    assert AZURE
    bundle = tmp_path / "ca.pem"
    certificate = httpx2.get(f"{AZURE.replace('https', 'http')}/_floci/tls-cert").text
    bundle.write_text(certificate)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(bundle))
    monkeypatch.setenv("AZURE_CONFIG_DIR", str(tmp_path / "azure"))
    monkeypatch.setenv("AZURE_CORE_COLLECT_TELEMETRY", "false")
    run = cli("az")
    names = ("resource-manager", "active-directory")
    ids = ("active-directory-resource-id", "active-directory-graph-resource-id", "microsoft-graph-resource-id")
    endpoints = [f"--endpoint-{name}={AZURE}" for name in names] + [f"--endpoint-{name}={AZURE}/" for name in ids]
    run("cloud", "register", "--name=floci", *endpoints, "--suffix-storage-endpoint=localhost")
    run("cloud", "set", "--name=floci")
    run("config", "set", "core.instance_discovery=false")
    tenant = "22222222-2222-2222-2222-222222222222"
    run("login", "--service-principal", f"--username={tenant}", "--password=simulator-only", f"--tenant={tenant}")
    return run


@pytest.mark.skipif(not AZURE, reason="set PLATFORM_AGENT_TEST_AZURE_ENDPOINT")
async def test_azure(agent, az: Cli) -> None:
    listed = await agent("azure_identity")
    name = listed["subscriptions"][0]["name"]
    az("group", "create", "--name=shop", "--location=westeurope")
    az("network", "vnet", "create", "--name=main", "--resource-group=shop", "--address-prefixes=10.1.0.0/16")
    identity = await agent("azure_identity", subscription=name)
    assert identity["resource_groups"] >= 1
    assert "not in the public Azure cloud" in identity["note"]

    call = {"subscription": name, "resource": "network vnet"}
    options = {"resource-group": "shop"}
    found = await agent("azure_inspect", **call, action="show", name="main", options=options)
    assert "10.1.0.0/16" in found["output"]
    assert "NotFound" in await agent.error("azure_inspect", **call, action="show", name="missing", options=options)
    changes = {"subscription": name, "resource": "monitor activity-log", "action": "list"}
    log = await agent("azure_inspect", **changes, options={"offset": "1h"}, query="[].operationName.value")
    assert "Microsoft.Resources" in log["output"] or "Microsoft.Network" in log["output"]
