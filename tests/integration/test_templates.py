"""The templates, copied into a project like a user would, pass the checks that this server offers.

The Terraform ones need the AWS provider, about 800 MB. Set PLATFORM_AGENT_TEST_PROVIDERS to a folder where
Terraform may keep it.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from platform_agent.config import Config
from platform_agent.knowledge import KNOWLEDGE_ROOT

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("real_tools", "operation")]

TEMPLATES = KNOWLEDGE_ROOT / "templates"
PROVIDERS = os.environ.get("PLATFORM_AGENT_TEST_PROVIDERS")
OTELCOL = os.environ.get("PLATFORM_AGENT_TEST_OTELCOL")
needs_providers = pytest.mark.skipif(not PROVIDERS, reason="set PLATFORM_AGENT_TEST_PROVIDERS")

NETWORK_TEST = """
mock_provider "aws" {
  mock_data "aws_region" { defaults = { region = "eu-central-1" } }
  mock_data "aws_iam_policy_document" { defaults = { json = "{}" } }
}
variables {
  name                    = "test"
  cidr                    = "10.20.0.0/16"
  zones                   = ["eu-central-1a", "eu-central-1b", "eu-central-1c"]
  nat_per_zone            = false
  flow_log_retention_days = 30
}
run "one_nat" {
  command = plan
  assert {
    condition     = join(",", keys(aws_nat_gateway.this)) == "eu-central-1a" && length(aws_route.private_nat) == 3
    error_message = "All private subnets must use the one NAT gateway."
  }
  assert {
    condition     = aws_subnet.public["eu-central-1b"].cidr_block == "10.20.16.0/20"
    error_message = "Wrong public range."
  }
  assert {
    condition     = aws_subnet.private["eu-central-1a"].cidr_block == "10.20.128.0/20"
    error_message = "Wrong private range."
  }
}
run "nat_per_zone" {
  command = plan
  variables { nat_per_zone = true }
  assert {
    condition     = length(aws_nat_gateway.this) == 3
    error_message = "Every zone needs its NAT gateway."
  }
}
run "too_small" {
  command = plan
  variables { cidr = "10.20.0.0/24" }
  expect_failures = [var.cidr]
}
run "one_zone" {
  command = plan
  variables { zones = ["eu-central-1a"] }
  expect_failures = [var.zones]
}
"""


@pytest.fixture
def copy(workspace: Path):
    return lambda name: Path(shutil.copytree(TEMPLATES / name, workspace / name))


def checks(report: dict) -> dict[str, str]:
    return {check["name"]: check["status"] for check in report["checks"]}


@pytest.fixture
def terraform_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One download for all modules."""
    assert PROVIDERS
    Path(PROVIDERS).mkdir(parents=True, exist_ok=True)
    (tmp_path / ".terraformrc").write_text(
        f'plugin_cache_dir = "{PROVIDERS}"\nplugin_cache_may_break_dependency_lock_file = true\n'
    )
    monkeypatch.setenv("HOME", str(tmp_path))


@needs_providers
@pytest.mark.usefixtures("terraform_home")
@pytest.mark.parametrize("name", ["terraform-aws-root", "terraform-aws-network", "github-actions-terraform"])
async def test_terraform_is_valid(agent, copy, name: str) -> None:
    report = await agent("terraform_validate", directory=str(copy(name)))
    assert report["checks"] and set(checks(report).values()) == {"passed"}, report
    assert [f for f in report["findings"] if f["severity"] in ("error", "warning")] == []


@needs_providers
@pytest.mark.usefixtures("terraform_home")
async def test_network_layout(copy, real_tools: Path) -> None:
    directory = copy("terraform-aws-network")
    (directory / "layout.tftest.hcl").write_text(NETWORK_TEST)
    for command in (["init", "-backend=false"], ["test"]):
        run = subprocess.run([real_tools / "terraform", *command, "-no-color"], cwd=directory, capture_output=True)
        assert run.returncode == 0, run.stdout.decode() + run.stderr.decode()
    assert b"4 passed" in run.stdout


async def test_dockerfile(agent, copy) -> None:
    report = await agent("docker_validate", directory=str(copy("dockerfile-python")))
    assert checks(report)["hadolint"] == "passed"
    assert report["findings"] == []


async def test_playbook(agent, copy) -> None:
    report = await agent("ansible_validate", directory=str(copy("ansible-service")), playbook="playbook.yml")
    assert "failed" not in checks(report).values(), report
    assert report["findings"] == []


@pytest.mark.skipif(not OTELCOL, reason="set PLATFORM_AGENT_TEST_OTELCOL")
async def test_collector_accepts_its_configuration(copy) -> None:
    variables = {
        "PROMETHEUS_OTLP_ENDPOINT": "https://prometheus.example.com/api/v1/otlp",
        "TRACES_OTLP_ENDPOINT": "https://traces.example.com",
        "SPLUNK_HEC_ENDPOINT": "https://splunk.example.com:8088/services/collector",
        "SPLUNK_HEC_TOKEN": "none",
        "SPLUNK_HEC_INDEX": "main",
    }
    config = copy("opentelemetry-collector") / "config.yaml"
    run = subprocess.run([str(OTELCOL), "validate", "--config", config], env=variables, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert "deprecated" not in run.stderr.lower()


async def test_kubernetes_manifests_have_no_single_point_of_failure(agent, copy) -> None:
    report = await agent("kubernetes_reliability", directory=str(copy("kubernetes-web-service")))
    assert report["checks"], "the manifests must be found"
    assert report["findings"] == []


async def test_nothing_serious_is_found_in_any_template(agent, workspace: Path) -> None:
    """What remains is about placeholders, such as the example registry, or is explained in the template."""
    shutil.copytree(TEMPLATES, workspace / "templates")
    report = await agent("security_scan", directory=str(workspace))
    assert checks(report)["gitleaks"] == "passed"
    assert {"critical", "high"}.isdisjoint(finding["severity"] for finding in report["findings"])
    assert report["findings"], "the scanner must have looked at the templates"


@needs_providers
@pytest.mark.usefixtures("terraform_home")
async def test_cost_of_the_network(agent, copy, workspace: Path, config: Config) -> None:
    """A real plan with the current price list of AWS. Nothing is created, and no account is needed."""
    copy("terraform-aws-network")
    prices = Path(str(PROVIDERS)) / "prices"
    prices.mkdir(exist_ok=True)
    (config.cache_dir / "prices").symlink_to(prices)
    (workspace / "main.tf").write_text(
        """
terraform {
  required_providers {
    aws = { source = "hashicorp/aws" }
  }
}
provider "aws" {
  region                      = "eu-central-1"
  access_key                  = "none"
  secret_key                  = "none"
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
}
module "network" {
  source                  = "./terraform-aws-network"
  name                    = "shop"
  cidr                    = "10.20.0.0/16"
  zones                   = ["eu-central-1a", "eu-central-1b", "eu-central-1c"]
  nat_per_zone            = true
  flow_log_retention_days = 30
}
"""
    )
    plan = await agent("terraform_plan", directory=str(workspace), environment="staging")
    cost = await agent("cost_estimate", plan_id=plan["plan_id"], region="eu-central-1")
    assert len(cost["items"]) == 6, "three NAT gateways, each with an address"
    assert 50 < cost["monthly_after"] < 500
    assert cost["not_priced"] == {}
    assert list(cost["charged_by_use"]) == [
        "module.network.aws_cloudwatch_log_group.flow_logs",
        "module.network.aws_flow_log.this",
    ]
