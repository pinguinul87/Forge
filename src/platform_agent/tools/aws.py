"""AWS: identity and read-only operations of an explicitly named profile, through the user's AWS CLI."""

import json
import re
from typing import Any

import jmespath
import yaml
from jmespath.exceptions import JMESPathError
from pydantic import BaseModel

from platform_agent.security.redaction import MASK, is_sensitive_name, redact_value
from platform_agent.tools.report import ToolError, parse_json, tail
from platform_agent.tools.runner import Run, Runner

_MAX_CHARS = 30_000
_REGION = re.compile(r"[a-z]{2,}(-[a-z]+)+-\d")
_NAME = re.compile(r"[a-z][a-z0-9-]*")

# Operations are allowed by name, because "get" is no promise: several of them return credentials,
# file contents or messages. For these services describe-* and list-* return configuration only.
_SERVICES = frozenset(
    """
    acm apigateway apigatewayv2 application-autoscaling autoscaling backup budgets cloudformation cloudfront
    cloudtrail cloudwatch configservice dynamodb ec2 ecr ecs efs eks elasticache elb elbv2 events
    globalaccelerator guardduty health iam kms lambda logs opensearch organizations rds route53
    s3api secretsmanager securityhub service-quotas sns sqs ssm stepfunctions wafv2
    """.split()  # noqa: SIM905
)
_ALSO_ALLOWED = {
    "apigateway": ("get-rest-apis", "get-stages", "get-resources", "get-domain-names"),
    "apigatewayv2": ("get-apis", "get-stages", "get-routes", "get-integrations", "get-domain-names"),
    "cloudformation": ("get-template-summary",),
    "cloudfront": ("get-distribution",),
    "cloudtrail": ("lookup-events", "get-trail-status", "get-event-selectors"),
    "cloudwatch": ("get-metric-data", "get-metric-statistics"),
    "ecr": ("get-lifecycle-policy", "get-repository-policy"),
    "ec2": ("get-ebs-encryption-by-default", "get-instance-metadata-defaults"),
    "guardduty": ("get-detector", "get-findings"),
    "iam": (
        "get-account-summary", "get-account-password-policy", "get-role", "get-role-policy", "get-policy",
        "get-policy-version", "get-user", "get-user-policy", "get-group", "get-group-policy",
        "get-instance-profile", "get-account-authorization-details", "simulate-principal-policy",
    ),
    "kms": ("get-key-policy", "get-key-rotation-status"),
    "lambda": ("get-policy", "get-function-configuration", "get-function-concurrency"),
    "logs": ("filter-log-events",),
    "resourcegroupstaggingapi": ("get-resources", "get-tag-keys", "get-tag-values"),
    "route53": ("get-hosted-zone", "get-health-check", "get-health-check-status"),
    "s3api": (
        "get-bucket-acl", "get-bucket-encryption", "get-bucket-lifecycle-configuration", "get-bucket-location",
        "get-bucket-logging", "get-bucket-policy", "get-bucket-policy-status", "get-bucket-replication",
        "get-bucket-tagging", "get-bucket-versioning", "get-public-access-block", "get-object-lock-configuration",
    ),
    "s3control": ("get-public-access-block",),
    "secretsmanager": ("get-resource-policy",),
    "securityhub": ("get-findings",),
    "service-quotas": ("get-service-quota",),
    "sns": ("get-topic-attributes",),
    "sqs": ("get-queue-attributes",),
    "sts": ("get-caller-identity",),
    "wafv2": ("get-web-acl",),
}  # fmt: skip
# describe-* that hands out user data, which often holds secrets, or the input of a workload.
_REFUSED = frozenset({("ec2", "describe-instance-attribute"), ("stepfunctions", "describe-execution")})
_REQUIRED = {("logs", "filter-log-events"): ("startTime", "endTime")}
# Fields that hold pagination tokens. Their names look like secrets, so they are taken out before redaction.
_PAGE = {
    "NextToken": "NextToken", "nextToken": "nextToken", "PaginationToken": "PaginationToken",
    "NextMarker": "Marker", "Marker": "Marker", "NextContinuationToken": "ContinuationToken",
}  # fmt: skip
# Secrets under names that do not say so. Found by going through the CLI's own service definitions.
_HIDDEN = frozenset(
    {
        "UserData", "HeaderValue", "PreSharedKey", "CustomerGatewayConfiguration", "Base32StringSeed", "QRCodePNG",
        "UploadPolicy", "UploadPolicySignature",
    }
)  # fmt: skip
_PAIRS = (
    ("ParameterKey", "ParameterValue"),
    ("ParameterName", "ParameterValue"),
    ("OutputKey", "OutputValue"),
    ("Key", "Value"),
)


class Identity(BaseModel):
    profiles: list[str]
    profile: str | None = None
    account: str | None = None
    arn: str | None = None
    region: str | None = None
    endpoint: str | None = None
    note: str


class NextPage(BaseModel):
    parameter: str
    value: str


class AwsResult(BaseModel):
    profile: str
    region: str
    command: str
    output: str
    truncated: bool
    next_page: NextPage | None = None
    note: str | None = None


def identity(runner: Runner, profile: str | None) -> Identity:
    profiles = _profiles(runner)
    if profile is None:
        note = "Ask the user which profile to use, then call this again with it."
        if not profiles:
            note = "No profile is configured. The user can create one with: aws configure sso"
        return Identity(profiles=profiles, note=note)
    _known(profile, profiles)
    run = _aws(runner, "sts", "get-caller-identity", f"--profile={profile}", "--output=json")
    caller = parse_json(run) if run.ok else None
    if not isinstance(caller, dict):
        raise ToolError(_explain(run, profile))
    region = _setting(runner, profile, "region")
    endpoint = _setting(runner, profile, "endpoint_url")
    note = "Confirm with the user that this is the intended account before relying on it."
    if endpoint:
        note = f"This profile talks to {endpoint}, not to AWS itself. It may be a simulator."
    elif str(caller.get("Arn", "")).endswith(":root"):
        note = "This is the root user. Advise the user to use a role with read access instead. " + note
    return Identity(
        profiles=profiles,
        profile=profile,
        account=caller.get("Account"),
        arn=caller.get("Arn"),
        region=region,
        endpoint=endpoint,
        note=note,
    )


def inspect(
    runner: Runner,
    profile: str,
    service: str,
    operation: str,
    parameters: dict[str, Any],
    region: str | None,
    query: str | None,
) -> AwsResult:
    _known(profile, _profiles(runner))
    _allow(service, operation)
    if missing := [name for name in _REQUIRED.get((service, operation), ()) if name not in parameters]:
        raise ToolError(f"{operation} needs {' and '.join(missing)}, in milliseconds since 1970, to bound the search.")
    if region is None:
        region = _setting(runner, profile, "region")
    if region is None or not _REGION.fullmatch(region):
        raise ToolError(f"Name a region, such as eu-central-1. The profile {profile} has none, or it is not valid.")
    try:
        expression = jmespath.compile(query) if query else None
    except JMESPathError as error:
        raise ToolError(f"The query is not valid JMESPath: {error}") from error

    # All parameters travel as one JSON argument, so none of them can become an option of the CLI. It has to be
    # separate from its option: joined with "=", the CLI still asks for the required parameters.
    arguments = [service, operation, "--cli-input-json", json.dumps(parameters)]
    options = [f"--profile={profile}", f"--region={region}", "--output=json", "--no-paginate"]
    run = _aws(runner, *arguments, *options)
    if not run.ok:
        raise ToolError(_explain(run, profile))
    data = parse_json(run) or {}
    # Redact before the query, which could otherwise rename a field and so hide that it is a secret.
    next_page = _next_page(data)
    data = redact_value(_hide(data))
    if expression:
        try:
            data = expression.search(data)
        except JMESPathError as error:
            raise ToolError(f"The query failed: {error}") from error
    output = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=1000) if data else ""
    notes = [] if data else ["The answer is empty. Check the region, and the query if there was one."]
    if next_page:
        notes.append("There are more results. Repeat with the parameter in next_page added.")
    return AwsResult(
        profile=profile,
        region=region,
        command=f"aws {service} {operation} --profile {profile} --region {region}",
        output=output[:_MAX_CHARS],
        truncated=len(output) > _MAX_CHARS,
        next_page=next_page,
        note=" ".join(notes) or None,
    )


def _allow(service: str, operation: str) -> None:
    if not (_NAME.fullmatch(service) and _NAME.fullmatch(operation)):
        raise ToolError("Write service and operation as in the AWS CLI, such as ec2 and describe-instances.")
    general = service in _SERVICES and operation.startswith(("describe-", "list-"))
    if operation in _ALSO_ALLOWED.get(service, ()) or (general and (service, operation) not in _REFUSED):
        return
    if service not in _SERVICES and service not in _ALSO_ALLOWED:
        known = ", ".join(sorted(_SERVICES | _ALSO_ALLOWED.keys()))
        raise ToolError(f"The service {service!r} is not on the list of readable ones: {known}.")
    extra = ", ".join(_ALSO_ALLOWED.get(service, ())) or "no others"
    raise ToolError(
        f"Refused: {service} {operation}. Allowed are describe-* and list-* that return configuration, and for "
        f"{service} also: {extra}. Operations that change something, or return secrets or stored data, are not run."
    )


def _aws(runner: Runner, *args: str) -> Run:
    # Named profiles only: access keys in the environment would silently win or be sent to the wrong account.
    return runner.run(
        "aws",
        *args,
        timeout=60,
        pass_env=("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "AWS_CA_BUNDLE"),
        env={"AWS_PAGER": "", "AWS_CLI_AUTO_PROMPT": "off"},
    )


def _profiles(runner: Runner) -> list[str]:
    run = _aws(runner, "configure", "list-profiles")
    if not run.ok:
        raise ToolError(f"The AWS CLI could not read its configuration. {tail(run)}")
    return run.stdout.split("\n")[:-1]


def _known(profile: str, profiles: list[str]) -> None:
    if profile not in profiles:
        raise ToolError(
            f"Name one of the configured profiles: {', '.join(profiles) or 'none are configured'}. "
            "Confirm with the user which account is meant."
        )


def _setting(runner: Runner, profile: str, name: str) -> str | None:
    return _aws(runner, "configure", "get", name, f"--profile={profile}").stdout.strip() or None


def _explain(run: Run, profile: str) -> str:
    if run.timed_out:
        return "AWS did not answer within 60 seconds."
    message = tail(run)
    if re.search(r"sso|expired|ExpiredToken|refresh", message, re.IGNORECASE):
        message += f"\nThe user can sign in again with: aws sso login --profile {profile}"
    if re.search(r"AccessDenied|UnauthorizedOperation|not authorized", message):
        message += "\nSee runbooks/aws-iam-access-denied.md."
    return message


def _next_page(data: dict[str, Any]) -> NextPage | None:
    found = [
        NextPage(parameter=name, value=data.pop(key))
        for key, name in _PAGE.items()
        if isinstance(data.get(key), str) and data[key]
    ]
    return found[0] if found else None


def _hide(value: Any) -> Any:
    """Mask places that hold secrets under harmless names, such as environment variables and user data."""
    if isinstance(value, list):
        return [_hide(item) for item in value]
    if not isinstance(value, dict):
        return value
    for name, content in _PAIRS:
        if isinstance(value.get(name), str) and content in value and is_sensitive_name(value[name]):
            value = {**value, content: MASK}
    hidden: dict[str, Any] = {}
    for key, item in value.items():
        if key in _HIDDEN and item:
            hidden[key] = MASK
        elif key in ("Parameters", "TaskParameters") and isinstance(item, dict):  # of commands run on machines
            hidden[key] = dict.fromkeys(item, MASK)
        elif key == "Environment" and isinstance(item, dict) and isinstance(item.get("Variables"), dict):
            hidden[key] = {**item, "Variables": dict.fromkeys(item["Variables"], MASK)}
        elif key in ("environment", "environmentVariables") and isinstance(item, list):
            hidden[key] = [{**entry, "value": MASK} if "value" in entry else entry for entry in item]
        else:
            hidden[key] = _hide(item)
    return hidden
