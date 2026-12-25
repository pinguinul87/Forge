"""What may be asked of AWS, and what is hidden in the answers, whatever the AWS CLI does."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from platform_agent.config import Config

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("operation")]


class FakeAws:
    """Records its arguments and environment, and answers with a prepared document."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir()
        self.calls_file, self.answer, self.env_file = folder / "calls", folder / "answer", folder / "env"
        self.reply({})
        (folder / "aws").write_text(
            f"""#!/bin/sh
case "$*" in
  "configure list-profiles") printf 'staging\\nmy prod\\n' ;;
  "configure get region --profile=staging") echo eu-central-1 ;;
  configure*) exit 1 ;;
  *) printf '%s\\n' "$@" >> "{self.calls_file}"; env > "{self.env_file}"; cat "{self.answer}"
     [ -f "{folder}/fail" ] && {{ cat "{folder}/fail" >&2; exit 254; }}; exit 0 ;;
esac
"""
        )
        (folder / "aws").chmod(0o700)
        self.folder = folder

    def reply(self, document: Any) -> None:
        self.answer.write_text(json.dumps(document))

    @property
    def calls(self) -> list[str]:
        return self.calls_file.read_text().splitlines() if self.calls_file.exists() else []


@pytest.fixture
def aws(config: Config, monkeypatch: pytest.MonkeyPatch) -> FakeAws:
    fake = FakeAws(config.tools_dir / "bin")
    monkeypatch.setenv("PATH", f"{fake.folder}:/usr/bin:/bin")
    return fake


VPCS = {"profile": "staging", "service": "ec2", "operation": "describe-vpcs"}


@pytest.mark.parametrize(
    ("service", "command"),  # not "operation", which would replace the fixture with that name
    [
        ("ec2", "terminate-instances"),
        ("ec2", "get-password-data"),
        ("ec2", "describe-instance-attribute"),
        ("iam", "create-access-key"),
        ("iam", "generate-credential-report"),
        ("secretsmanager", "get-secret-value"),
        ("ssm", "get-parameter"),
        ("ssm", "send-command"),
        ("sts", "assume-role"),
        ("sts", "get-session-token"),
        ("ecr", "get-login-password"),
        ("eks", "get-token"),
        ("lambda", "get-function"),
        ("s3api", "get-object"),
        ("dynamodb", "get-item"),
        ("dynamodb", "scan"),
        ("sqs", "receive-message"),
        ("kms", "decrypt"),
        ("cognito-idp", "list-users"),
        ("s3", "ls"),
        ("configure", "list"),
        ("ec2", "--endpoint-url=http://evil"),
        ("--debug", "describe-vpcs"),
        ("ec2", "describe-vpcs --debug"),
    ],
)
async def test_other_operations_never_start(agent, aws: FakeAws, service: str, command: str) -> None:
    message = await agent.error("aws_inspect", profile="staging", service=service, operation=command)
    assert re.search("Refused: |not on the list|as in the AWS CLI", message)
    assert aws.calls == []


async def test_input_cannot_become_an_option(agent, aws: FakeAws) -> None:
    aws.reply({"Vpcs": []})
    hostile = {"VpcIds": ["--endpoint-url=http://evil", "file:///etc/passwd"]}
    await agent("aws_inspect", **VPCS, parameters=hostile)
    assert aws.calls == [
        "ec2",
        "describe-vpcs",
        "--cli-input-json",
        json.dumps(hostile),
        "--profile=staging",
        "--region=eu-central-1",
        "--output=json",
        "--no-paginate",
    ]
    assert "not configured" not in await agent.error("aws_inspect", **{**VPCS, "profile": "--debug"})
    assert "region" in await agent.error("aws_inspect", **VPCS, region="x --debug")


async def test_profile_and_region_are_never_guessed(agent, aws: FakeAws) -> None:
    listed = await agent("aws_identity")
    assert listed["profiles"] == ["staging", "my prod"]
    assert "Ask the user" in listed["note"]
    assert "staging, my prod" in await agent.error("aws_inspect", **{**VPCS, "profile": "prod"})
    assert "Name a region" in await agent.error("aws_inspect", **{**VPCS, "profile": "my prod"})
    assert aws.calls == []


async def test_keys_in_the_environment_are_not_used(agent, aws: FakeAws, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "wrong-account")
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://evil")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/somewhere/config")
    await agent("aws_inspect", **VPCS)
    environment = aws.env_file.read_text()
    assert "wrong-account" not in environment
    assert "evil" not in environment
    assert "AWS_CONFIG_FILE=/somewhere/config" in environment


async def test_secrets_under_harmless_names_are_hidden(agent, aws: FakeAws) -> None:
    secret = "zq81-plain"
    aws.reply(
        {
            "Functions": [{"Environment": {"Variables": {"STRIPE": secret, "MODE": secret}}}],
            "taskDefinition": {"containerDefinitions": [{"environment": [{"name": "MODE", "value": secret}]}]},
            "LaunchTemplateData": {"UserData": secret},
            "VpnConnections": [{"CustomerGatewayConfiguration": secret, "TunnelOptions": [{"PreSharedKey": secret}]}],
            "Origins": {"Items": [{"HeaderName": "X-Origin", "HeaderValue": secret}]},
            "Stacks": [{"Parameters": [{"ParameterKey": "DBPassword", "ParameterValue": secret}]}],
            "Outputs": [{"OutputKey": "ApiToken", "OutputValue": secret}],
            "Commands": [{"Parameters": {"commands": [secret]}}],
            "Tags": [{"Key": "Environment", "Value": "production"}],
            "Settings": [{"ParameterKey": "InstanceType", "ParameterValue": "t4g.small"}],
        }
    )
    result = await agent("aws_inspect", **VPCS)
    assert secret not in result["output"]
    for kept in ("STRIPE", "production", "t4g.small", "X-Origin"):
        assert kept in result["output"]
    # Renaming a field in the query does not reveal it.
    renamed = await agent("aws_inspect", **VPCS, query="Functions[].{harmless: Environment.Variables.STRIPE}")
    assert secret not in renamed["output"]
    assert "harmless" in renamed["output"]


async def test_the_next_page_can_be_requested(agent, aws: FakeAws) -> None:
    aws.reply({"Vpcs": [{"VpcId": "vpc-1"}], "NextToken": "RGVzY3JpYmU6L3Ay=="})
    result = await agent("aws_inspect", **VPCS)
    assert result["next_page"] == {"parameter": "NextToken", "value": "RGVzY3JpYmU6L3Ay=="}
    aws.reply({"Contents": [{"Key": "a"}], "NextContinuationToken": "t1"})
    result = await agent("aws_inspect", profile="staging", service="s3api", operation="list-objects-v2")
    assert result["next_page"] == {"parameter": "ContinuationToken", "value": "t1"}


async def test_log_searches_need_a_period(agent, aws: FakeAws) -> None:
    logs = {"profile": "staging", "service": "logs", "operation": "filter-log-events"}
    assert "startTime and endTime" in await agent.error("aws_inspect", **logs, parameters={"logGroupName": "x"})
    assert aws.calls == []


async def test_errors_say_what_the_user_can_do(agent, aws: FakeAws) -> None:
    fail = aws.folder / "fail"
    fail.write_text("Error when retrieving token from sso: Token has expired and refresh failed")
    assert "aws sso login --profile staging" in await agent.error("aws_identity", profile="staging")
    fail.write_text("An error occurred (UnauthorizedOperation) when calling the DescribeVpcs operation")
    assert "runbooks/aws-iam-access-denied.md" in await agent.error("aws_inspect", **VPCS)
    fail.unlink()
    assert "JMESPath" in await agent.error("aws_inspect", **VPCS, query="Vpcs[")
    assert "answer is empty" in (await agent("aws_inspect", **VPCS))["note"]
