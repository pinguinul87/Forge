"""What may be asked of GCP and Azure, and what is hidden in the answers, whatever their CLIs do."""

import json
from pathlib import Path
from typing import Any

import pytest

from platform_agent.config import Config

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("operation")]

ID = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-2222-3333-4444-555555555555"
CONFIGURATIONS = [
    {"name": "staging", "is_active": True, "properties": {"core": {"account": "a@example.com", "project": "shop-dev"}}},
    {"name": "empty", "is_active": False, "properties": {}},
]
SUBSCRIPTIONS = [{"name": "Shop dev", "id": ID, "tenantId": "t", "user": {"name": "a@example.com"}}]


class FakeCli:
    """Records its arguments and environment, and answers with a prepared document."""

    def __init__(self, folder: Path, name: str, listing: str, listed: Any) -> None:
        self.calls_file, self.answer = folder / f"{name}.calls", folder / f"{name}.answer"
        self.env_file, self.fail_file = folder / f"{name}.env", folder / f"{name}.fail"
        (folder / f"{name}.listed").write_text(json.dumps(listed))
        (folder / name).write_text(
            f"""#!/bin/sh
case "$*" in
  "{listing}"*) cat "{folder}/{name}.listed" ;;
  *) printf '%s\\n' "$@" >> "{self.calls_file}"; env > "{self.env_file}"
     [ -f "{self.fail_file}" ] && {{ cat "{self.fail_file}" >&2; exit 1; }}
     cat "{self.answer}" ;;
esac
"""
        )
        (folder / name).chmod(0o700)
        self.reply([])

    def reply(self, document: Any) -> None:
        self.answer.write_text(json.dumps(document))

    @property
    def calls(self) -> list[str]:
        return self.calls_file.read_text().splitlines() if self.calls_file.exists() else []


@pytest.fixture
def folder(config: Config, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = config.tools_dir / "bin"
    path.mkdir()
    monkeypatch.setenv("PATH", f"{path}:/usr/bin:/bin")
    return path


@pytest.fixture
def gcloud(folder: Path) -> FakeCli:
    return FakeCli(folder, "gcloud", "config configurations list", CONFIGURATIONS)


@pytest.fixture
def az(folder: Path) -> FakeCli:
    return FakeCli(folder, "az", "account list", SUBSCRIPTIONS)


GCP = {"configuration": "staging", "project": "shop-dev"}
AZURE = {"subscription": "Shop dev"}


class TestGcp:
    async def test_command(self, agent, gcloud: FakeCli) -> None:
        gcloud.reply([{"name": "web", "zone": "z"}])
        found = await agent(
            "gcp_inspect", **GCP, resource="compute instances", action="list", options={"zone": "europe-west3-a"}
        )
        assert "name: web" in found["output"]
        assert gcloud.calls == [
            "compute", "instances", "list", "--zone=europe-west3-a", "--limit=200", "--project=shop-dev",
            "--configuration=staging", "--format=json", "--quiet",
        ]  # fmt: skip

    @pytest.mark.parametrize(
        ("resource", "action"),
        [
            ("compute instances", "delete"),
            ("compute instances", "get-serial-port-output"),
            ("secrets versions", "access"),
            ("secrets", "delete"),
            ("auth", "print-access-token"),
            ("iam service-accounts keys", "create"),
            ("container clusters", "get-credentials"),
            ("config", "set"),
            ("projects", "list"),
            ("compute instances --flags-file=/etc/passwd", "list"),
        ],
    )
    async def test_everything_else_is_refused(self, agent, gcloud: FakeCli, resource: str, action: str) -> None:
        message = await agent.error("gcp_inspect", **GCP, resource=resource, action=action, name="x")
        assert "Refused" in message
        assert gcloud.calls == []

    @pytest.mark.parametrize(
        "change",
        [
            {"name": "--impersonate-service-account=admin"},
            {"name": "projects/other-prod/zones/z/instances/web"},
            {"name": "https://evil.example.com/web"},
            {"options": {"zone": "-x"}},
            {"options": {"zone": "a\nb"}},
            {"options": {"impersonate-service-account": "admin"}},
            {"options": {"region": "projects/other-prod/regions/r"}},
            {"project": "--help"},
            {"configuration": "prod"},
        ],
    )
    async def test_input_cannot_widen_the_request(self, agent, gcloud: FakeCli, change: dict[str, Any]) -> None:
        arguments = {**GCP, "resource": "compute instances", "action": "describe", "name": "web", **change}
        await agent.error("gcp_inspect", **arguments)
        assert gcloud.calls == []

    async def test_secrets_are_hidden(self, agent, gcloud: FakeCli) -> None:
        secret = "hunter2" + "xyz"
        gcloud.reply(
            {
                "name": "web",
                "metadata": {"items": [{"key": "startup-script", "value": f"login {secret}"}]},
                "masterAuth": {"clientKey": secret, "clusterCaCertificate": "public"},
                "serviceConfig": {"environmentVariables": {"MODE": secret}},
                "template": {"containers": [{"image": "web:1", "env": [{"name": "MODE", "value": secret}]}]},
            }
        )
        call = {**GCP, "resource": "run services", "action": "describe", "name": "web"}
        found = await agent("gcp_inspect", **call)
        assert secret not in json.dumps(found)
        assert "startup-script" in found["output"] and "web:1" in found["output"] and "public" in found["output"]
        renamed = await agent("gcp_inspect", **call, query="{harmless: metadata.items[0].value}")
        assert secret not in json.dumps(renamed)

    async def test_identity(self, agent, gcloud: FakeCli) -> None:
        listed = await agent("gcp_identity")
        assert [item["name"] for item in listed["configurations"]] == ["staging", "empty"]
        assert gcloud.calls == []
        assert "no project" in await agent.error("gcp_identity", configuration="empty")
        gcloud.reply({"projectId": "shop-dev", "projectNumber": "42", "lifecycleState": "ACTIVE"})
        found = await agent("gcp_identity", configuration="staging")
        assert (found["account"], found["project"], found["project_number"]) == ("a@example.com", "shop-dev", "42")

    async def test_environment_cannot_change_the_account(
        self, agent, gcloud: FakeCli, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CLOUDSDK_CORE_ACCOUNT", "wrong@example.com")
        monkeypatch.setenv("CLOUDSDK_AUTH_ACCESS_TOKEN", "wrong-token")
        monkeypatch.setenv("CLOUDSDK_CONFIG", "/somewhere")
        await agent("gcp_inspect", **GCP, resource="services", action="list")
        environment = gcloud.env_file.read_text()
        assert "wrong" not in environment
        assert "CLOUDSDK_CONFIG=/somewhere" in environment

    async def test_logs(self, agent, gcloud: FakeCli) -> None:
        gcloud.reply([{"textPayload": "connect with password=hunter2xyz failed"}])
        found = await agent("gcp_logs", **GCP, filter="severity>=ERROR", since="2h", limit=10)
        assert "hunter2xyz" not in json.dumps(found)
        assert gcloud.calls[:5] == ["logging", "read", "severity>=ERROR", "--freshness=2h", "--limit=10"]
        for change in ({"filter": "--help"}, {"filter": " -a"}, {"filter": ""}, {"since": "2h --x"}, {"since": "0d"}):
            await agent.error("gcp_logs", **{**GCP, "filter": "severity>=ERROR", **change})

    async def test_failures_say_what_to_do(self, agent, gcloud: FakeCli) -> None:
        gcloud.fail_file.write_text("ERROR: There was a problem refreshing your current auth tokens: Reauthentication")
        message = await agent.error("gcp_inspect", **GCP, resource="services", action="list")
        assert "gcloud auth login" in message


class TestAzure:
    async def test_command(self, agent, az: FakeCli) -> None:
        az.reply({"name": "main", "powerState": {"code": "Running"}})
        call = {**AZURE, "resource": "aks", "action": "show", "name": "main", "options": {"resource-group": "shop"}}
        found = await agent("azure_inspect", **call)
        assert "Running" in found["output"]
        assert az.calls == [
            "aks", "show", "--name=main", "--resource-group=shop", f"--subscription={ID}", "--output=json",
        ]  # fmt: skip

    @pytest.mark.parametrize(
        ("resource", "action"),
        [
            ("vm", "delete"),
            ("vm run-command", "invoke"),
            ("storage account keys", "list"),
            ("storage account", "show-connection-string"),
            ("webapp config appsettings", "list"),
            ("functionapp keys", "list"),
            ("redis", "list-keys"),
            ("acr credential", "show"),
            ("keyvault secret", "show"),
            ("aks", "get-credentials"),
            ("account", "get-access-token"),
            ("rest", "list"),
        ],
    )
    async def test_everything_else_is_refused(self, agent, az: FakeCli, resource: str, action: str) -> None:
        assert "Refused" in await agent.error("azure_inspect", **AZURE, resource=resource, action=action, name="x")
        assert az.calls == []

    @pytest.mark.parametrize(
        "change",
        [
            {"name": "@/etc/passwd"},
            {"name": "--debug"},
            {"options": {"resource-group": "@/etc/passwd"}},
            {"options": {"query": "x"}},
            {"options": {"scope": f"/subscriptions/{OTHER}/resourceGroups/x"}},
            {"subscription": "Production"},
        ],
    )
    async def test_input_cannot_widen_the_request(self, agent, az: FakeCli, change: dict[str, Any]) -> None:
        await agent.error("azure_inspect", **{**AZURE, "resource": "vm", "action": "show", "name": "web", **change})
        assert az.calls == []

    async def test_activity_log_is_bounded_and_without_request_bodies(self, agent, az: FakeCli) -> None:
        call = {**AZURE, "resource": "monitor activity-log", "action": "list"}
        assert "offset" in await agent.error("azure_inspect", **call)
        az.reply([{"operationName": "write", "properties": {"requestbody": '{"adminPassword":"hunter2xyz"}'}}])
        found = await agent("azure_inspect", **call, options={"offset": "6h"})
        assert "hunter2xyz" not in json.dumps(found)
        assert "--max-events=200" in az.calls

    async def test_identity(self, agent, az: FakeCli) -> None:
        listed = await agent("azure_identity")
        assert [item["name"] for item in listed["subscriptions"]] == ["Shop dev"]
        az.reply([{"name": "shop"}])
        found = await agent("azure_identity", subscription="Shop dev")
        assert (found["subscription"]["id"], found["resource_groups"]) == (ID, 1)
        az.fail_file.write_text("AADSTS700082: The refresh token has expired")
        assert "az login" in await agent.error("azure_identity", subscription=ID)


async def test_missing_program_is_explained(agent, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(folder / "empty"))
    monkeypatch.setattr("platform_agent.tools.runner.EXTRA_DIRS", ())
    assert "cloud.google.com/sdk" in await agent.error("gcp_identity")
    assert "learn.microsoft.com" in await agent.error("azure_identity")
