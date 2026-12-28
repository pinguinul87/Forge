"""MCP tools that run external programs. All of them read, validate or plan. None applies changes."""

import json
import secrets
import shlex
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from platform_agent import COMMAND
from platform_agent.security.approvals import Approval, ApprovalError, fingerprint, fingerprint_call
from platform_agent.security.workspace import WorkspaceError, resolve_workspace
from platform_agent.session import OperationId, Session
from platform_agent.tools import (
    ansible,
    aws,
    azure,
    clouds,
    cost,
    docker,
    gcp,
    kubernetes,
    prometheus,
    reliability,
    security,
    splunk,
    terraform,
)
from platform_agent.tools.plan_code import PlanCode
from platform_agent.tools.prices import Prices
from platform_agent.tools.report import Report, ToolError, build_report, summarize

Directory = Annotated[str, Field(description="Absolute path inside an approved workspace")]


PrometheusSource = Annotated[str, Field(description="Name of a configured Prometheus source")]
Start = Annotated[str, Field(description="Such as -1h, -2d, or 2026-01-31T14:05:00Z")]
End = Annotated[str, Field(description="Same formats, or now")]


class ApprovalState(BaseModel):
    approval: Approval
    next_step: str


def register_tools(session: Session) -> None:
    tool, runner, cache = session.tool, session.runner, session.config.cache_dir

    def approved(directory: str, operation_id: str) -> Path:
        path = resolve_workspace(directory, session.approved_workspaces())
        session.require_inside(operation_id, path)
        return path

    def permission(operation_id: str, scope: str, **request: str) -> str | None:
        """None when the user approved exactly this. Enforced here, whatever the model says or was told."""
        approval = session.approvals.permission(operation_id, scope=scope, **request)
        return None if approval.status == "approved" else _state(approval).next_step

    @tool(read_only=False, open_world=True, domain="terraform")
    def terraform_validate(operation_id: OperationId, directory: Directory) -> Report:
        """Check a Terraform or OpenTofu root module: format, validate and TFLint. Uses no cloud credentials.

        May download providers, and creates .terraform.lock.hcl if it is missing. The checks run in a sandbox,
        without the network and private files.
        """
        path = approved(directory, operation_id)
        return session.perform(
            operation_id,
            tool="terraform_validate",
            domain="terraform",
            input=str(path),
            work=lambda: terraform.validate(runner, cache, session.ledger.open_workspace(operation_id), path),
            describe=lambda report: (summarize(report), [str(path)]),
        )

    @tool(read_only=False, open_world=True, domain="terraform")
    def terraform_plan(
        operation_id: OperationId,
        directory: Directory,
        environment: Annotated[
            str, Field(min_length=1, description="The environment as the user names it, such as staging")
        ],
        var_files: Annotated[list[str] | None, Field(description="Variable files, relative to directory")] = None,
    ) -> terraform.PlanResult:
        """Create a Terraform plan with the user's credentials and summarise it. Nothing is applied.

        Returns attribute names, never values. When the code uses a cloud provider, first confirm with the user which
        account is active; terraform_validate lists the providers. To have the plan applied, pass its plan_id to
        request_approval. When planning would run programs or less common providers, the error says what the user has
        to approve first. Then repeat the same call.
        """
        path = approved(directory, operation_id)
        workspace = session.ledger.open_workspace(operation_id)
        file = session.ledger.artifact_folder(operation_id) / f"{secrets.token_hex(4)}.tfplan"

        def permit(code: PlanCode) -> None:
            call = {"tool": "terraform plan", "module": str(path), "environment": environment, "files": var_files}
            # Any file can be a program that the code names, or its input. A provider is fixed by its checksums.
            identify = partial(fingerprint, workspace) if code.programs else fingerprint_call
            runs = "; ".join([*code.programs, *(f"provider {name} is not from HashiCorp" for name in code.providers)])
            options = [f"-var-file={name}" for name in var_files or []]
            missing = permission(
                operation_id,
                identify(**call, code=code.model_dump()),
                action=f"Create a Terraform plan of {path}. This runs code: {runs}",
                environment=environment,
                command=f"cd {shlex.quote(str(path))} && {shlex.join(['terraform', 'plan', *options])}",
                impact="Applies nothing. But this code gets your cloud credentials and the network, so it could use or "
                "send them. It cannot write outside the project or read your other private files.",
                rollback="There is nothing to undo. If the code turns out to be malicious, renew the credentials.",
            )
            if missing:
                raise ApprovalError(f"This plan runs code that the user has to approve: {runs}. {missing}")

        def work() -> terraform.PlanResult:
            extra = session.settings().terraform_env
            result, detail = terraform.plan(runner, workspace, path, environment, var_files or [], file, extra, permit)
            if file.exists():
                artifact = session.ledger.add_artifact(operation_id, "terraform_plan", file, detail)
                result.plan_id = artifact.artifact_id
            return result

        return session.perform(
            operation_id,
            tool="terraform_plan",
            domain="terraform",
            input=f"{path} (environment: {environment})",
            work=work,
            describe=lambda result: (
                f"Plan {result.plan_id}: {result.summary}. Risk {result.risk}.",
                [f"{change.action} {change.address}" for change in result.changes],
            ),
        )

    @tool(read_only=True, open_world=True, domain="cloud")
    def cost_estimate(
        operation_id: OperationId,
        plan_id: Annotated[int, Field(description="From terraform_plan, in the same operation")],
        region: Annotated[str, Field(description="AWS region of the resources, such as eu-central-1")],
    ) -> cost.Estimate:
        """Estimate the monthly AWS cost of a Terraform plan, before and after, from public on-demand prices.

        Covers resources that are paid by the hour or by provisioned size. charged_by_use and not_priced list what
        the total leaves out: always show them to the user together with the total. The first call for a region
        downloads price lists and can take a minute.
        """
        plan = session.approvals.plan_detail(plan_id, operation_id)
        workspace = session.ledger.open_workspace(operation_id)
        artifacts = session.ledger.get(operation_id).artifacts
        file = next(Path(item.path) for item in artifacts if item.artifact_id == plan_id)
        return session.perform(
            operation_id,
            tool="cost_estimate",
            domain="cloud",
            input=f"plan {plan_id} in {region}",
            work=lambda: cost.estimate(runner, Prices(cache, region), workspace, plan, file),
            describe=lambda result: (cost.summarize(result), []),
        )

    @tool(read_only=False, open_world=True, domain="ansible")
    def ansible_validate(
        operation_id: OperationId,
        directory: Annotated[str, Field(description="Absolute path of the Ansible project")],
        playbook: Annotated[str, Field(description="Relative to directory")],
        inventory: Annotated[str | None, Field(description="Relative to directory")] = None,
        check_limit: Annotated[
            str | None,
            Field(
                description="Also run check mode against these hosts. This connects to real machines, so it runs "
                "only after the user approved it in their terminal. Start with one host."
            ),
        ] = None,
        show_diff: Annotated[
            bool, Field(description="Include file differences, which can contain sensitive content")
        ] = False,
    ) -> Report:
        """Check an Ansible playbook: syntax and ansible-lint, and optionally check mode on named hosts.

        When check mode still needs approval, its result says what the user has to run. Then repeat the same call.
        """
        path = approved(directory, operation_id)
        workspace = session.ledger.open_workspace(operation_id)

        def permit() -> str | None:
            call = {"playbook": playbook, "inventory": inventory, "limit": check_limit, "diff": show_diff}
            command = ["ansible-playbook", "-i", str(inventory), "--check", *(["--diff"] if show_diff else [])]
            return permission(
                operation_id,
                fingerprint(path, tool="ansible check mode", **call),
                action=f"Run {playbook} in check mode on {check_limit}",
                environment=str(check_limit),
                command=f"cd {shlex.quote(str(path))} && {shlex.join([*command, f'--limit={check_limit}', playbook])}",
                impact="Signs in to these hosts with your credentials and runs Ansible modules there. Modules should "
                "only report what they would change, but a module can ignore that. Plugins and lookups of the project "
                "run on this machine.",
                rollback="Check mode is meant to change nothing, so nothing is undone automatically.",
            )

        return session.perform(
            operation_id,
            tool="ansible_validate",
            domain="ansible",
            input=f"{path}/{playbook}" + (f" check mode on {check_limit}" if check_limit else ""),
            work=lambda: ansible.validate(
                runner, cache, workspace, path, playbook, inventory, check_limit, show_diff, permit
            ),
            describe=lambda report: (summarize(report), [check_limit] if check_limit else []),
        )

    @tool(read_only=True, open_world=True, domain="kubernetes")
    def kubernetes_inspect(
        operation_id: OperationId,
        action: Annotated[
            kubernetes.Action, Field(description="Use contexts first, to see which clusters are configured")
        ],
        context: Annotated[str | None, Field(description="Required, except for the contexts action")] = None,
        namespace: str | None = None,
        kind: Annotated[str | None, Field(description="One kind, for example: pods, deployment, nodes")] = None,
        name: str | None = None,
        selector: Annotated[str | None, Field(description="Label selector, such as app=web")] = None,
        container: str | None = None,
        previous: Annotated[bool, Field(description="Logs of the previous, crashed container")] = False,
        since: Annotated[str | None, Field(description="Log period, such as 30m")] = None,
        tail_lines: Annotated[int, Field(ge=1, le=1000)] = 200,
    ) -> kubernetes.Inspection:
        """Read from a Kubernetes cluster: get, describe, logs, events, rollout status. Secrets are refused.

        A single named object is returned as YAML, several as a table.
        """
        return session.perform(
            operation_id,
            tool="kubernetes_inspect",
            domain="kubernetes",
            input=" ".join(filter(None, [action, context, namespace, kind, name, selector])),
            work=lambda: kubernetes.inspect(
                runner,
                action,
                context=context,
                namespace=namespace,
                kind=kind,
                name=name,
                selector=selector,
                container=container,
                previous=previous,
                since=since,
                tail_lines=tail_lines,
            ),
            describe=lambda result: (result.command, [context] if context else []),
        )

    @tool(read_only=True, open_world=True, domain="sre")
    def kubernetes_reliability(
        operation_id: OperationId,
        directory: Annotated[str | None, Field(description="Manifests to review, in an approved workspace")] = None,
        context: Annotated[str | None, Field(description="Or a cluster context, together with namespace")] = None,
        namespace: str | None = None,
    ) -> Report:
        """Review Kubernetes workloads for single points of failure: replicas, probes, resources, disruption budgets.

        For a cluster it also reports pods that are restarting, out of memory or not ready.
        """
        if (directory is None) == (context is None) or (context is None) != (namespace is None):
            raise ToolError("Pass either directory, or context and namespace.")

        def work() -> Report:
            if context and namespace:
                return reliability.review_cluster(runner, context, namespace)
            return reliability.review_directory(approved(str(directory), operation_id))

        return session.perform(
            operation_id,
            tool="kubernetes_reliability",
            domain="sre",
            input=directory or f"{context}/{namespace}",
            work=work,
            describe=lambda report: (summarize(report), [f"{context}/{namespace}"] if context else []),
        )

    @tool(read_only=True, open_world=True, domain="cloud")
    def aws_identity(
        operation_id: OperationId,
        profile: Annotated[str | None, Field(description="Leave out to list the configured profiles")] = None,
    ) -> aws.Identity:
        """Show which AWS account, principal and region a CLI profile uses. Do this before any other AWS work."""
        return session.perform(
            operation_id,
            tool="aws_identity",
            domain="cloud",
            input=profile or "list profiles",
            work=lambda: aws.identity(runner, profile),
            describe=lambda result: (
                f"{result.arn} in {result.region or 'no region'}" if result.arn else f"{len(result.profiles)} profiles",
                [f"AWS account {result.account}"] if result.account else [],
            ),
        )

    @tool(read_only=True, open_world=True, domain="cloud")
    def aws_inspect(
        operation_id: OperationId,
        profile: Annotated[str, Field(description="Checked before with aws_identity")],
        service: Annotated[str, Field(description="As in the AWS CLI, such as ec2, elbv2, s3api, logs, cloudtrail")],
        operation: Annotated[str, Field(description="As in the AWS CLI, such as describe-instances")],
        parameters: Annotated[
            dict[str, Any] | None,
            Field(description='In the format of the AWS API, such as {"InstanceIds": ["i-0abc"], "MaxResults": 50}'),
        ] = None,
        region: Annotated[str | None, Field(description="Defaults to the region of the profile")] = None,
        query: Annotated[str | None, Field(description="JMESPath to select only the fields you need")] = None,
    ) -> aws.AwsResult:
        """Read AWS configuration, metrics, events or logs with the AWS CLI. One page is returned, as YAML.

        Only operations known to read are allowed. Secrets, environment variable values and user data are hidden.
        For recent changes use cloudtrail lookup-events with a StartTime.
        """
        return session.perform(
            operation_id,
            tool="aws_inspect",
            domain="cloud",
            input=f"{service} {operation} {json.dumps(parameters or {})}" + (f" query {query}" if query else ""),
            work=lambda: aws.inspect(runner, profile, service, operation, parameters or {}, region, query),
            describe=lambda result: (result.command, [f"AWS profile {profile}"]),
        )

    @tool(read_only=True, open_world=True, domain="cloud")
    def gcp_identity(
        operation_id: OperationId,
        configuration: Annotated[str | None, Field(description="Leave out to list the gcloud configurations")] = None,
        project: Annotated[str | None, Field(description="Defaults to the project of the configuration")] = None,
    ) -> gcp.Identity:
        """Show which GCP account and project a gcloud configuration uses. Do this before any other GCP work."""
        return session.perform(
            operation_id,
            tool="gcp_identity",
            domain="cloud",
            input=f"{configuration or 'list configurations'} {project or ''}".strip(),
            work=lambda: gcp.identity(runner, configuration, project),
            describe=lambda result: (
                f"Project {result.project} as {result.account}" if result.project else result.note,
                [f"GCP project {result.project}"] if result.project else [],
            ),
        )

    @tool(read_only=True, open_world=True, domain="cloud")
    def gcp_inspect(
        operation_id: OperationId,
        configuration: Annotated[str, Field(description="Checked before with gcp_identity")],
        project: Annotated[str, Field(description="Project ID, checked before with gcp_identity")],
        resource: Annotated[str, Field(description="As in gcloud, such as compute instances, or run services")],
        action: Annotated[str, Field(description="list, describe, or get-iam-policy")],
        name: Annotated[str | None, Field(description="Needed for everything but list")] = None,
        options: Annotated[
            dict[str, str] | None, Field(description='Without dashes, such as {"region": "europe-west3"}')
        ] = None,
        query: Annotated[str | None, Field(description="JMESPath to select only the fields you need")] = None,
    ) -> clouds.CloudResult:
        """Read GCP configuration with gcloud, as YAML.

        Only listed resources can be read. Environment variable values, instance metadata and keys are hidden.
        """
        return session.perform(
            operation_id,
            tool="gcp_inspect",
            domain="cloud",
            input=f"{resource} {action} {name or ''} {json.dumps(options or {})}"
            + (f" query {query}" if query else ""),
            work=lambda: gcp.inspect(runner, configuration, project, resource, action, name, options or {}, query),
            describe=lambda result: (result.command, [f"GCP project {project}"]),
        )

    @tool(read_only=True, open_world=True, domain="observability")
    def gcp_logs(
        operation_id: OperationId,
        configuration: Annotated[str, Field(description="Checked before with gcp_identity")],
        project: Annotated[str, Field(description="Project ID, checked before with gcp_identity")],
        filter: Annotated[
            str, Field(description='Logging filter, such as resource.type="k8s_container" AND severity>=ERROR')
        ],
        since: Annotated[str, Field(description="How far back, such as 30m, 6h or 2d")] = "1h",
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
        query: Annotated[str | None, Field(description="JMESPath to select only the fields you need")] = None,
    ) -> clouds.CloudResult:
        """Read entries from Cloud Logging, newest first. For recent changes, filter on logName:"cloudaudit"."""
        return session.perform(
            operation_id,
            tool="gcp_logs",
            domain="observability",
            input=f"{filter} since {since}" + (f" query {query}" if query else ""),
            work=lambda: gcp.logs(runner, configuration, project, filter, since, limit, query),
            describe=lambda result: (result.command, [f"GCP project {project}"]),
        )

    @tool(read_only=True, open_world=True, domain="cloud")
    def azure_identity(
        operation_id: OperationId,
        subscription: Annotated[str | None, Field(description="Name or ID. Leave out to list them")] = None,
    ) -> azure.Identity:
        """Show which Azure subscriptions the user can use, and check one. Do this before any other Azure work."""
        return session.perform(
            operation_id,
            tool="azure_identity",
            domain="cloud",
            input=subscription or "list subscriptions",
            work=lambda: azure.identity(runner, subscription),
            describe=lambda result: (
                f"{result.subscription.name} as {result.subscription.user}" if result.subscription else result.note,
                [f"Azure subscription {result.subscription.id}"] if result.subscription else [],
            ),
        )

    @tool(read_only=True, open_world=True, domain="cloud")
    def azure_inspect(
        operation_id: OperationId,
        subscription: Annotated[str, Field(description="Name or ID, checked before with azure_identity")],
        resource: Annotated[str, Field(description="As in az, such as aks, network nsg, or monitor activity-log")],
        action: Annotated[str, Field(description="list or show")],
        name: Annotated[str | None, Field(description="Needed for show")] = None,
        options: Annotated[
            dict[str, str] | None,
            Field(description='Without dashes, such as {"resource-group": "shop"}. show usually needs resource-group'),
        ] = None,
        query: Annotated[str | None, Field(description="JMESPath to select only the fields you need")] = None,
    ) -> clouds.CloudResult:
        """Read Azure configuration, metrics or the activity log with the az CLI, as YAML.

        Only listed resources can be read. Environment variable values, keys and request bodies are hidden.
        For recent changes use monitor activity-log with an offset, such as 6h.
        """
        return session.perform(
            operation_id,
            tool="azure_inspect",
            domain="cloud",
            input=f"{resource} {action} {name or ''} {json.dumps(options or {})}"
            + (f" query {query}" if query else ""),
            work=lambda: azure.inspect(runner, subscription, resource, action, name, options or {}, query),
            describe=lambda result: (result.command, [f"Azure subscription {subscription}"]),
        )

    @tool(read_only=True, open_world=True, domain="observability")
    def prometheus_query(
        operation_id: OperationId,
        source: PrometheusSource,
        query: Annotated[str, Field(min_length=1, max_length=4000, description="PromQL")],
        start: Annotated[
            str | None,
            Field(description="Such as -1h or 2026-01-31T14:05:00Z. Leave out to evaluate once, at the end time."),
        ] = None,
        end: End = "now",
        step_seconds: Annotated[
            int | None, Field(ge=1, description="Leave out to get about 60 points for any range")
        ] = None,
    ) -> prometheus.QueryResult:
        """Run a PromQL query, over a range of up to 31 days or at one moment.

        Every series comes with its minimum, maximum, mean and the time of the maximum. Compare an incident with a
        healthy period of the same length.
        """
        return session.perform(
            operation_id,
            tool="prometheus_query",
            domain="observability",
            input=f"{query} from {start or 'one moment'} to {end}",
            work=lambda: prometheus.query(session.source(source, "prometheus"), query, start, end, step_seconds),
            describe=lambda result: (f"{result.series_total} series for {result.period}", [source]),
        )

    @tool(read_only=True, open_world=True, domain="observability")
    def prometheus_inspect(
        operation_id: OperationId,
        source: PrometheusSource,
        subject: Annotated[
            prometheus.Subject, Field(description="Current scrape targets, active alerts, rules, or metric names")
        ],
        match: Annotated[str | None, Field(description="Keep only entries that contain this text")] = None,
    ) -> prometheus.Listing:
        """List what Prometheus scrapes, which alerts are active, which rules exist, or which metrics it has."""
        return session.perform(
            operation_id,
            tool="prometheus_inspect",
            domain="observability",
            input=f"{subject}" + (f" matching {match}" if match else ""),
            work=lambda: prometheus.inspect(session.source(source, "prometheus"), subject, match),
            describe=lambda result: (f"{result.total} {subject}: {result.summary}"[:500], [source]),
        )

    @tool(read_only=True, open_world=True, domain="sre")
    def error_budget(
        operation_id: OperationId,
        source: PrometheusSource,
        total: Annotated[str, Field(description="Counter of all valid events, such as http_requests_total{job='api'}")],
        objective_percent: Annotated[
            float, Field(gt=0, lt=100, description="The SLO, such as 99.9. Ask the user for it, never assume it.")
        ],
        bad: Annotated[str | None, Field(description="Counter of failed events. Either this or good.")] = None,
        good: Annotated[
            str | None, Field(description="Counter of good events, such as a latency histogram bucket")
        ] = None,
        window_days: Annotated[int, Field(ge=1, le=90)] = 30,
    ) -> prometheus.ErrorBudget:
        """Measure an SLO: how much of its error budget is consumed, and how fast it is burning now."""
        return session.perform(
            operation_id,
            tool="error_budget",
            domain="sre",
            input=f"{objective_percent}% over {window_days} days, total {total}, "
            + (f"bad {bad}" if bad else f"good {good}"),
            work=lambda: prometheus.error_budget(
                session.source(source, "prometheus"), total, bad, good, objective_percent, window_days
            ),
            describe=lambda result: (result.assessment, [source]),
        )

    @tool(read_only=True, open_world=True, domain="observability")
    def splunk_search(
        operation_id: OperationId,
        source: Annotated[str, Field(description="Name of a configured Splunk source")],
        search: Annotated[
            str, Field(min_length=1, max_length=8000, description="SPL that names an index. Aggregate where possible.")
        ],
        start: Start,
        end: End = "now",
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> splunk.SearchResult:
        """Search Splunk over at most 7 days. Only commands known to read are allowed, and no macros."""
        return session.perform(
            operation_id,
            tool="splunk_search",
            domain="observability",
            input=f"{search} from {start} to {end}",
            work=lambda: splunk.search(session.source(source, "splunk"), search, start, end, limit),
            describe=lambda result: (f"{result.returned} rows for {result.period}", [source]),
        )

    @tool(read_only=False, open_world=True, domain="docker")
    def docker_validate(
        operation_id: OperationId,
        directory: Annotated[str, Field(description="Absolute path of the build context")],
        dockerfile: Annotated[str, Field(description="Relative to directory")] = "Dockerfile",
        build: Annotated[
            bool,
            Field(
                description="Build, inspect and scan the image. This runs the Dockerfile's commands, so it runs only "
                "after the user approved it in their terminal."
            ),
        ] = False,
        platform: Annotated[str | None, Field(description="For example: linux/amd64")] = None,
    ) -> Report:
        """Check a Dockerfile with Hadolint. Optionally build it locally, inspect it and scan it. Never pushes.

        When the build still needs approval, its result says what the user has to run. Then repeat the same call.
        """
        path = approved(directory, operation_id)
        tag = f"platform-agent/{operation_id}:{secrets.token_hex(3)}"
        images: list[str] = []

        def permit(context: str, digests: dict[str, str]) -> str | None:
            call = {"dockerfile": dockerfile, "platform": platform, "context": context, "images": digests}
            starts = ", ".join(f"{name} ({digest})" for name, digest in digests.items()) or "no other image"
            options = [f"--file={dockerfile}", *([f"--platform={platform}"] if platform else [])]
            return permission(
                operation_id,
                fingerprint(path, tool="docker build", **call),
                action=f"Build {dockerfile} in {path}",
                environment=context,
                command=f"cd {shlex.quote(str(path))} && {shlex.join(['docker', 'build', '--pull', *options, '.'])}",
                impact="Runs the commands of the Dockerfile and downloads what they ask for, with the network access "
                "of your Docker engine. The files of this directory are sent to that engine. "
                f"Starts from exactly: {starts}.",
                rollback="The image stays in the Docker engine until it is removed with docker image rm.",
            )

        def work() -> Report:
            report, image = docker.validate(runner, cache, path, dockerfile, build, platform, tag, permit)
            if image:
                images.extend([tag, image])
            return report

        return session.perform(
            operation_id,
            tool="docker_validate",
            domain="docker",
            input=f"{path}/{dockerfile}" + (" with build" if build else ""),
            work=work,
            describe=lambda report: (summarize(report), images),
        )

    @tool(read_only=True, open_world=True, domain="security")
    def security_scan(
        operation_id: OperationId,
        directory: Annotated[str | None, Field(description="Absolute path inside an approved workspace")] = None,
        image: Annotated[str | None, Field(description="An image in the local Docker engine")] = None,
    ) -> Report:
        """Scan a directory, or a local image, for leaked secrets, vulnerable packages and misconfiguration.

        Covers Terraform, Kubernetes, Dockerfiles, Helm, dependencies and shell scripts. Secrets are also searched in
        the Git history: every branch, tag and stash of the local copy. Secret values are never returned.
        Checks whose scanner is not installed are listed as skipped.
        Scanners recognise known token formats, and can miss simple passwords, so also read configuration files.
        """
        if (directory is None) == (image is None):
            raise WorkspaceError("Pass either directory or image.")

        def work() -> Report:
            if image is not None:
                check, findings = security.scan_image(runner, cache, image)
                return build_report([check], findings)
            return security.scan_directory(runner, cache, approved(str(directory), operation_id))

        return session.perform(
            operation_id,
            tool="security_scan",
            domain="security",
            input=str(directory or image),
            work=work,
            describe=lambda report: (summarize(report), []),
        )

    @tool(read_only=False)
    def request_approval(
        operation_id: OperationId,
        impact: Annotated[str, Field(description="What changes, who is affected, and what could go wrong")],
        rollback: Annotated[str, Field(description="How to undo it, or why it cannot be undone")],
        plan_id: Annotated[
            int | None,
            Field(description="From terraform_plan. Action, environment and command follow from it."),
        ] = None,
        action: Annotated[str | None, Field(description="Required without plan_id")] = None,
        environment: Annotated[str | None, Field(description="Required without plan_id")] = None,
        command: Annotated[
            str | None, Field(description="Required without plan_id. The exact command the user would run.")
        ] = None,
        risk: Annotated[Literal["R2", "R3"], Field(description="See references/operation-risk-levels.md")] = "R3",
    ) -> ApprovalState:
        """Ask the user to approve one exact action. The user decides in their own terminal, not in this chat."""
        if plan_id is not None:
            if action or environment or command:
                raise ApprovalError("With plan_id, leave out action, environment and command.")
            plan = session.approvals.plan_detail(plan_id, operation_id)
            action, environment = f"Apply Terraform plan {plan_id}: {plan['summary']}", plan["environment"]
            command, risk = plan["command"], plan["risk"]
        if not (action and environment and command):
            raise ApprovalError("Pass plan_id, or all of action, environment and command.")
        approval = session.approvals.request(
            operation_id,
            action=action,
            environment=environment,
            command=command,
            impact=impact,
            rollback=rollback,
            risk=risk,
            plan_id=plan_id,
        )
        return _state(approval)

    @tool(read_only=True)
    def agent_get_approval(approval_id: str) -> ApprovalState:
        """Check whether the user approved, denied or has not yet decided an approval request."""
        return _state(session.approvals.get(approval_id))


def _state(approval: Approval) -> ApprovalState:
    server = approval.run_by == "server"
    steps = {
        "pending": "Not approved yet. Ask the user to review it by running this in their own terminal: "
        f"{COMMAND} approve {approval.approval_id}"
        + (" and then repeat the same call. Changing its files or arguments ends the approval." * server),
        "approved": "Approved. Repeat the same call."
        if server
        else "Approved. The user runs the command shown in their terminal. This server does not run it. "
        "Ask for the result, then record it with agent_record_event and reported_by human.",
        "denied": "Denied. Do not carry out this action. Ask the user what should change.",
        "expired": "Expired. If it is still needed, check that nothing has changed and request approval again.",
    }
    return ApprovalState(approval=approval, next_step=steps[approval.status])
