"""The real AWS CLI against an AWS simulator.

Set PLATFORM_AGENT_TEST_AWS_ENDPOINT to a disposable one, such as Floci (https://github.com/floci-io/floci)
on http://127.0.0.1:4566. The test creates resources there. Never point it at AWS.
"""

import json
import os
import secrets
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

ENDPOINT = os.environ.get("PLATFORM_AGENT_TEST_AWS_ENDPOINT", "")
pytestmark = [
    pytest.mark.anyio,
    pytest.mark.usefixtures("simulator", "operation"),
    pytest.mark.skipif(not ENDPOINT, reason="PLATFORM_AGENT_TEST_AWS_ENDPOINT is not set"),
]
SIM = {"profile": "simulator"}


@pytest.fixture
def simulator(real_tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., str]:
    assert "amazonaws" not in ENDPOINT
    settings, credentials = tmp_path / "aws-config", tmp_path / "aws-credentials"
    settings.write_text(f"[profile simulator]\nregion = eu-central-1\nendpoint_url = {ENDPOINT}\n")
    credentials.write_text("[simulator]\naws_access_key_id = test\naws_secret_access_key = test\n")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(settings))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(credentials))

    def change(*args: str) -> str:
        command = [str(real_tools / "aws"), "--profile=simulator", "--no-cli-pager", "--output=json", *args]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout

    return change


async def test_identity_says_that_this_is_not_aws(agent) -> None:
    assert (await agent("aws_identity"))["profiles"] == ["simulator"]
    identity = await agent("aws_identity", **SIM)
    assert identity["account"] == "000000000000"
    assert identity["region"] == "eu-central-1"
    assert "not to AWS itself" in identity["note"]


async def test_network_of_a_shop_is_read(agent, simulator: Callable[..., str], operation: str) -> None:
    vpc = json.loads(simulator("ec2", "create-vpc", "--cidr-block=10.42.0.0/16"))["Vpc"]["VpcId"]
    group = ("ec2", "create-security-group", "--group-name=open", "--description=x", f"--vpc-id={vpc}")
    group_id = json.loads(simulator(*group))["GroupId"]
    rule = ("--protocol=tcp", "--port=22", "--cidr=0.0.0.0/0")
    simulator("ec2", "authorize-security-group-ingress", f"--group-id={group_id}", *rule)

    vpcs = await agent(
        "aws_inspect", **SIM, service="ec2", operation="describe-vpcs", parameters={"VpcIds": [vpc]},
        query="Vpcs[].CidrBlock",
    )  # fmt: skip
    assert vpcs["output"] == "- 10.42.0.0/16\n"
    groups = await agent(
        "aws_inspect", **SIM, service="ec2", operation="describe-security-groups",
        parameters={"GroupIds": [group_id]}, query="SecurityGroups[].IpPermissions[].[FromPort, IpRanges[].CidrIp]",
    )  # fmt: skip
    assert "22" in groups["output"]
    assert "0.0.0.0/0" in groups["output"]
    event = (await agent("agent_get_operation", operation_id=operation))["events"][-1]
    assert event["input"].startswith("ec2 describe-security-groups")


async def test_function_settings_do_not_leak(agent, simulator: Callable[..., str], tmp_path: Path) -> None:
    name = f"pay-{secrets.token_hex(3)}"
    simulator(
        "iam",
        "create-role",
        f"--role-name={name}",
        '--assume-role-policy-document={"Version":"2012-10-17","Statement":[]}',
    )
    (tmp_path / "h.py").write_text("def h(e, c): pass")
    subprocess.run(["zip", "-q", "h.zip", "h.py"], cwd=tmp_path, check=True)
    simulator(
        "lambda", "create-function", f"--function-name={name}", "--runtime=python3.13", "--handler=h.h",
        f"--role=arn:aws:iam::000000000000:role/{name}", f"--zip-file=fileb://{tmp_path / 'h.zip'}",
        "--environment=Variables={STRIPE=zq81-plain}",
    )  # fmt: skip
    found = await agent(
        "aws_inspect",
        **SIM,
        service="lambda",
        operation="get-function-configuration",
        parameters={"FunctionName": name},
    )
    assert "STRIPE" in found["output"]
    assert "zq81-plain" not in found["output"]


async def test_pages_follow_each_other(agent, simulator: Callable[..., str]) -> None:
    prefix = f"/shop-{secrets.token_hex(3)}"
    for number in range(3):
        simulator("ssm", "put-parameter", f"--name={prefix}/{number}", "--value=v", "--type=String")
    names: list[str] = []
    listing = {**SIM, "service": "ssm", "operation": "describe-parameters", "query": "Parameters[].Name"}
    filters = {"MaxResults": 2, "ParameterFilters": [{"Key": "Name", "Option": "BeginsWith", "Values": [prefix]}]}
    page = await agent("aws_inspect", **listing, parameters=filters)
    names += page["output"].split()
    page = await agent(
        "aws_inspect", **listing, parameters={**filters, page["next_page"]["parameter"]: page["next_page"]["value"]}
    )
    names += page["output"].split()
    assert sorted(name for name in names if name != "-") == [f"{prefix}/{number}" for number in range(3)]
    assert page["next_page"] is None


async def test_errors_of_the_real_cli_are_readable(agent) -> None:
    role = {**SIM, "service": "iam", "operation": "get-role"}
    assert "NoSuchEntity" in await agent.error("aws_inspect", **role, parameters={"RoleName": "absent"})
    message = await agent.error("aws_inspect", **role, parameters={"Name": "x"})
    assert "RoleName" in message, "the CLI names the parameters that exist"


async def test_recent_changes_come_from_cloudtrail(agent, simulator: Callable[..., str]) -> None:
    simulator("s3api", "create-bucket", f"--bucket=b-{secrets.token_hex(4)}", "--region=us-east-1")
    events = await agent(
        "aws_inspect", **SIM, service="cloudtrail", operation="lookup-events", region="us-east-1",
        parameters={"MaxResults": 10}, query="Events[].EventName",
    )  # fmt: skip
    assert "CreateBucket" in events["output"]
