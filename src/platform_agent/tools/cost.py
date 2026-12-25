"""Monthly cost of a Terraform plan on AWS: what runs all the time is priced, the rest is listed.

An estimate that hides what it left out is worse than none, so every resource ends up in one of four groups:
priced, charged by use, free, or not known here.
"""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from platform_agent.tools import terraform
from platform_agent.tools.prices import Prices
from platform_agent.tools.runner import Runner

HOURS = 730
_MAX_ITEMS = 60

Values = dict[str, Any]

_BY_USE = {
    "aws_s3_bucket": "storage, requests and traffic",
    "aws_cloudwatch_log_group": "GB of logs written and stored",
    "aws_lambda_function": "requests and duration",
    "aws_cloudfront_distribution": "traffic and requests",
    "aws_dynamodb_table": "reads, writes and storage",
    "aws_sqs_queue": "requests",
    "aws_sns_topic": "messages",
    "aws_efs_file_system": "storage",
    "aws_ecr_repository": "storage",
    "aws_route53_zone": "a small fee per zone, and queries",
    "aws_api_gateway_rest_api": "requests",
    "aws_apigatewayv2_api": "requests",
    "aws_wafv2_web_acl": "a fee per ACL and rule, and requests",
    "aws_flow_log": "GB of logs delivered",
    "aws_cloudwatch_metric_alarm": "a small fee per alarm",
    "aws_rds_cluster": "Aurora storage and I/O. Its instances are priced separately",
}
_FREE = re.compile(
    r"aws_(?:iam_.+|security_group.*|vpc_security_group_.+|vpc|subnet|route|route_table.*|main_route_table_association"
    r"|internet_gateway|egress_only_internet_gateway|network_acl.*|default_.+|vpc_dhcp_options.*|db_subnet_group"
    r"|db_parameter_group|rds_cluster_parameter_group|elasticache_subnet_group|elasticache_parameter_group"
    r"|lb_listener.*|lb_target_group.*|alb_listener.*|alb_target_group.*|launch_template|key_pair|eip_association"
    r"|s3_bucket_.+|s3_account_.+|kms_alias|kms_key_policy|secretsmanager_secret_.+|ecs_cluster.*|ecs_task_definition"
    r"|eks_access_.+|autoscaling_policy|autoscaling_attachment|appautoscaling_.+|acm_certificate.*|route53_record"
    r"|lambda_permission|lambda_alias|cloudwatch_event_.+|cloudwatch_dashboard|ecr_lifecycle_policy"
    r"|ecr_repository_policy|volume_attachment|ebs_encryption_by_default|vpc_endpoint_.+|budgets_budget)"
    r"|(?:random|tls|null|time|local|terraform|archive|cloudinit|template)_.+"
)
_ENGINES = {"postgres": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB"}
_AURORA = {"aurora-postgresql": "Aurora PostgreSQL", "aurora-mysql": "Aurora MySQL"}


class Item(BaseModel):
    address: str
    change: str
    before: float
    after: float
    basis: str


class Estimate(BaseModel):
    region: str
    currency: str = "USD"
    monthly_before: float
    monthly_after: float
    monthly_difference: float
    prices_published: str | None
    items: list[Item]
    charged_by_use: dict[str, str]
    """Resources whose cost depends on traffic or stored data. Not in the total."""
    not_priced: dict[str, str]
    """Resources that may cost something, and why they are not in the total."""
    assumptions: list[str]


class _Unknown(Exception):
    """This resource cannot be priced. The message says why."""


@dataclass
class _Context:
    prices: Prices
    references: dict[tuple[str, str], list[str]]
    values: dict[str, Values]
    assumptions: set[str] = field(default_factory=set)

    def unit(self, service: str, usage: str, qualifier: str = "") -> float:
        price = self.prices.get(service, usage, qualifier)
        if price is None:
            raise _Unknown(f"no on-demand price for {usage} {qualifier}".strip())
        return price

    def linked(self, address: str, attribute: str, type: str) -> Values:
        """The resource that an attribute refers to. The plan has its address only in the configuration."""
        plain = _plain(address)
        module = "".join(re.findall(r"module\.[^.]+\.", plain))
        for reference in self.references.get((plain, attribute), []):
            target = module + ".".join(_plain(reference).split(".")[:2])
            if reference.startswith(f"{type}.") and target in self.values:
                return self.values[target]
        raise _Unknown(f"its {attribute} could not be followed in the plan")


Parts = list[tuple[float, float, str]]  # quantity, price of one per month, description


def estimate(runner: Runner, prices: Prices, workspace: Path, plan: dict[str, Any], file: Path) -> Estimate:
    """Price a saved plan, whose integrity the caller has checked."""
    data = terraform.read_plan(runner, plan["tool"], workspace, Path(plan["directory"]), file)
    return price(data, prices)


def price(data: dict[str, Any], prices: Prices) -> Estimate:
    changes = [change for change in data.get("resource_changes", []) if change.get("mode") != "data"]
    foreign = {r for c in changes if (r := (c["change"].get("after") or {}).get("region")) and r != prices.region}
    values = {_plain(c["address"]): c["change"].get("after") or c["change"].get("before") or {} for c in changes}
    context = _Context(prices, _references(data), values)
    if foreign:
        context.assumptions.add(f"Resources in {', '.join(sorted(foreign))} are priced as if in {prices.region}.")
    items: list[Item] = []
    by_use: dict[str, str] = {}
    not_priced: dict[str, str] = {}
    for change in changes:
        type, address = change["type"], change["address"]
        rule = _RULES.get(type)
        if rule is None:
            if type in _BY_USE:
                by_use[address] = _BY_USE[type]
            elif not _FREE.fullmatch(type):
                not_priced[address] = "this kind of resource is not known here"
            continue
        states = change["change"]
        try:
            before = rule(context, address, states["before"]) if states.get("before") is not None else []
            after = rule(context, address, states["after"]) if states.get("after") is not None else []
        except _Unknown as reason:
            not_priced[address] = str(reason)
            continue
        if not before and not after:  # free in this form, such as an endpoint of type Gateway
            continue
        items.append(
            Item(
                address=address,
                change="/".join(states["actions"]),
                before=_total(before),
                after=_total(after),
                basis="; ".join(f"{quantity:g} x {text}" for quantity, _, text in after or before),
            )
        )
    before_total, after_total = sum(item.before for item in items), sum(item.after for item in items)
    items.sort(key=lambda item: -max(item.before, item.after))
    assumptions = [
        f"On-demand prices without tax, discounts or free tier. A month is {HOURS} hours.",
        "Traffic is not included: internet egress, traffic between zones, and data through NAT and load balancers.",
        *sorted(context.assumptions),
    ]
    if len(items) > _MAX_ITEMS:
        assumptions.append(f"Showing the {_MAX_ITEMS} most expensive of {len(items)} priced resources.")
    return Estimate(
        region=prices.region,
        monthly_before=round(before_total, 2),
        monthly_after=round(after_total, 2),
        monthly_difference=round(after_total - before_total, 2),
        prices_published=prices.published,
        items=items[:_MAX_ITEMS],
        charged_by_use=by_use,
        not_priced=not_priced,
        assumptions=assumptions,
    )


def summarize(result: Estimate) -> str:
    left_out = len(result.charged_by_use) + len(result.not_priced)
    return (
        f"{result.monthly_before:.2f} to {result.monthly_after:.2f} USD per month in {result.region}, "
        f"without {left_out} resources that are not in the total"
    )


def _total(parts: Parts) -> float:
    return round(sum(quantity * monthly for quantity, monthly, _ in parts), 2)


def _plain(address: str) -> str:
    """The address as it is in the configuration, without count and for_each."""
    return re.sub(r"\[[^\]]*\]", "", address)


def _references(data: dict[str, Any]) -> dict[tuple[str, str], list[str]]:
    """What the attributes of each resource refer to, inside its own module."""
    return dict(_module_references(data.get("configuration", {}).get("root_module", {}), ""))


def _module_references(module: dict[str, Any], prefix: str) -> Iterator[tuple[tuple[str, str], list[str]]]:
    for name, call in module.get("module_calls", {}).items():
        yield from _module_references(call.get("module", {}), f"{prefix}module.{name}.")
    for resource in module.get("resources", []):
        for name, expression in resource.get("expressions", {}).items():
            parts = expression if isinstance(expression, list) else [expression]
            yield (
                (prefix + resource["address"], name),
                [
                    reference
                    for part in parts
                    if isinstance(part, dict)
                    for value in ([part] if "references" in part else part.values())
                    if isinstance(value, dict)
                    for reference in value.get("references", [])
                ],
            )


def _need(values: Values, name: str) -> Any:
    if values.get(name) in (None, ""):
        raise _Unknown(f"{name} is not known before apply")
    return values[name]


def _hourly(context: _Context, count: float, service: str, usage: str, qualifier: str, text: str) -> Parts:
    return [(count, context.unit(service, usage, qualifier) * HOURS, text)]


def _volume(context: _Context, kind: str, size: float, iops: float | None, throughput: float | None) -> Parts:
    name = {"io1": "piops"}.get(kind, kind)
    parts = [(size, context.unit("AmazonEC2", f"EBS:VolumeUsage.{name}"), f"GB of {kind}")]
    free_iops = 3000 if kind == "gp3" else 0
    if kind in ("gp3", "io1", "io2") and iops and iops > free_iops:
        parts.append((iops - free_iops, context.unit("AmazonEC2", f"EBS:VolumeP-IOPS.{name}"), f"{kind} IOPS"))
    if kind == "gp3" and throughput and throughput > 125:
        gibps = context.unit("AmazonEC2", "EBS:VolumeP-Throughput.gp3")
        parts.append((throughput - 125, gibps / 1024, "MiB/s of gp3 throughput"))
    return parts


def _instance(context: _Context, address: str, values: Values) -> Parts:
    kind = _need(values, "instance_type")
    if values.get("tenancy") not in (None, "", "default"):
        raise _Unknown("dedicated tenancy is not priced")
    context.assumptions.add("EC2 instances run Linux without a licence fee.")
    parts = _hourly(context, 1, "AmazonEC2", f"BoxUsage:{kind}", "RunInstances", kind)
    for disk in [*(values.get("root_block_device") or []), *(values.get("ebs_block_device") or [])]:
        if disk.get("volume_size"):
            kind = disk.get("volume_type")
            if not kind:
                kind = "gp3"
                context.assumptions.add("Disks without a type in the plan are priced as gp3.")
            parts += _volume(context, kind, disk["volume_size"], disk.get("iops"), disk.get("throughput"))
        else:
            context.assumptions.add("Disks without a size in the plan are left out.")
    if not values.get("root_block_device"):
        context.assumptions.add("Disks without a size in the plan are left out.")
    if values.get("associate_public_ip_address"):
        parts += _public_ip(context, address, values)
    return parts


def _public_ip(context: _Context, address: str, values: Values) -> Parts:
    return _hourly(context, 1, "AmazonVPC", "PublicIPv4:InUseAddress", "", "public IPv4 address")


def _ebs_volume(context: _Context, address: str, values: Values) -> Parts:
    kind = values.get("type") or "gp2"
    return _volume(context, kind, _need(values, "size"), values.get("iops"), values.get("throughput"))


def _db_instance(context: _Context, address: str, values: Values) -> Parts:
    if values.get("replicate_source_db") and not values.get("engine"):
        raise _Unknown("the engine of a replica is not in the plan")
    engine = _ENGINES.get(_need(values, "engine"))
    if engine is None:
        raise _Unknown(f"the licence of {values['engine']} is not priced")
    zones = "Multi-AZ" if values.get("multi_az") else "Single-AZ"
    kind = _need(values, "instance_class")
    usage = f"{'Multi-AZUsage' if values.get('multi_az') else 'InstanceUsage'}:{kind}"
    parts = _hourly(context, 1, "AmazonRDS", usage, engine, f"{kind} {engine} {zones}")
    storage = values.get("storage_type") or ("io1" if values.get("iops") else "gp2")
    names = {"gp2": "GP2-Storage", "gp3": "GP3-Storage", "io1": "PIOPS-Storage", "io2": "PIOPS-Storage-IO2"}
    if storage not in names:
        raise _Unknown(f"storage of type {storage} is not priced")
    prefix = "RDS:Multi-AZ-" if values.get("multi_az") else "RDS:"
    price = context.unit("AmazonRDS", prefix + names[storage], "Any")
    parts.append((_need(values, "allocated_storage"), price, f"GB of {storage}"))
    if storage in ("io1", "io2"):
        price = context.unit("AmazonRDS", f"{prefix}PIOPS", "Any")
        parts.append((_need(values, "iops"), price, f"{storage} IOPS"))
    context.assumptions.add("Backups of RDS beyond the size of the database are not included.")
    return parts


def _aurora_instance(context: _Context, address: str, values: Values) -> Parts:
    kind, engine = _need(values, "instance_class"), _AURORA.get(_need(values, "engine"))
    if engine is None or kind == "db.serverless":
        raise _Unknown("Aurora Serverless is charged by capacity used")
    return _hourly(context, 1, "AmazonRDS", f"InstanceUsage:{kind}", engine, f"{kind} {engine}")


def _cache(context: _Context, address: str, values: Values) -> Parts:
    kind, engine = _need(values, "node_type"), str(values.get("engine") or "redis").capitalize()
    if values.get("num_node_groups"):
        nodes = values["num_node_groups"] * (1 + (values.get("replicas_per_node_group") or 0))
    else:
        nodes = values.get("num_cache_clusters") or values.get("num_cache_nodes") or 1
    return _hourly(context, nodes, "AmazonElastiCache", f"NodeUsage:{kind}", engine, f"{kind} {engine}")


def _nat(context: _Context, address: str, values: Values) -> Parts:
    return _hourly(context, 1, "AmazonEC2", "NatGateway-Hours", "NatGateway", "NAT gateway")


def _load_balancer(context: _Context, address: str, values: Values) -> Parts:
    kind = str(values.get("load_balancer_type") or "application").capitalize()
    if not values.get("internal"):
        context.assumptions.add("Public IPv4 addresses of load balancers, one per zone, are not included.")
    return _hourly(context, 1, "AWSELB", "LoadBalancerUsage", f"LoadBalancing:{kind}", f"{kind.lower()} load balancer")


def _endpoint(context: _Context, address: str, values: Values) -> Parts:
    if (values.get("vpc_endpoint_type") or "Gateway") != "Interface":
        return []
    zones = len(values.get("subnet_ids") or [])
    if not zones:
        zones = 1
        context.assumptions.add("Interface endpoints are priced for one zone when their subnets are not known yet.")
    return _hourly(context, zones, "AmazonVPC", "VpcEndpoint-Hours", "VpcEndpoint", "interface endpoint zone")


def _eks_cluster(context: _Context, address: str, values: Values) -> Parts:
    context.assumptions.add("EKS clusters run a version in standard support. Extended support costs more.")
    return _hourly(context, 1, "AmazonEKS", "AmazonEKS-Hours:perCluster", "CreateOperation", "EKS cluster")


def _node_group(context: _Context, address: str, values: Values) -> Parts:
    if values.get("capacity_type") == "SPOT":
        raise _Unknown("spot prices change all the time")
    kinds = values.get("instance_types") or []
    if not kinds:
        raise _Unknown("its instance type is not in the plan")
    nodes = (values.get("scaling_config") or [{}])[0].get("desired_size")
    if nodes is None:
        raise _Unknown("its size is not known before apply")
    context.assumptions.add("Groups that scale are priced at their desired size.")
    parts = _hourly(context, nodes, "AmazonEC2", f"BoxUsage:{kinds[0]}", "RunInstances", f"{kinds[0]} node")
    if disk := values.get("disk_size"):
        parts += _volume(context, "gp3", nodes * disk, None, None)
        context.assumptions.add("Disks without a type in the plan are priced as gp3.")
    return parts


def _scaling_group(context: _Context, address: str, values: Values) -> Parts:
    template = context.linked(address, "launch_template", "aws_launch_template")
    kind = _need(template, "instance_type")
    size = values.get("desired_capacity") or _need(values, "min_size")
    context.assumptions.add("Groups that scale are priced at their desired size.")
    context.assumptions.add("EC2 instances run Linux without a licence fee.")
    return _hourly(context, size, "AmazonEC2", f"BoxUsage:{kind}", "RunInstances", kind)


def _fargate(context: _Context, address: str, values: Values) -> Parts:
    if values.get("launch_type") != "FARGATE":
        raise _Unknown("only services with launch_type FARGATE are priced")
    task = context.linked(address, "task_definition", "aws_ecs_task_definition")
    platform = (task.get("runtime_platform") or [{}])[0]
    if "WINDOWS" in str(platform.get("operating_system_family")):
        raise _Unknown("Windows containers are not priced")
    arm = "ARM-" if platform.get("cpu_architecture") == "ARM64" else ""
    tasks, cpu, memory = values.get("desired_count") or 0, _need(task, "cpu"), _need(task, "memory")
    context.assumptions.add("Groups that scale are priced at their desired size.")
    return [
        *_hourly(context, tasks * int(cpu) / 1024, "AmazonECS", f"Fargate-{arm}vCPU-Hours:perCPU", "", "Fargate vCPU"),
        *_hourly(context, tasks * int(memory) / 1024, "AmazonECS", f"Fargate-{arm}GB-Hours", "", "Fargate GB"),
    ]


def _key(context: _Context, address: str, values: Values) -> Parts:
    return [(1, context.unit("awskms", "KMS-Keys"), "KMS key")]


def _secret(context: _Context, address: str, values: Values) -> Parts:
    return [(1, context.unit("AWSSecretsManager", "AWSSecretsManager-Secrets"), "secret")]


_RULES: dict[str, Callable[[_Context, str, Values], Parts]] = {
    "aws_instance": _instance,
    "aws_ebs_volume": _ebs_volume,
    "aws_eip": _public_ip,
    "aws_db_instance": _db_instance,
    "aws_rds_cluster_instance": _aurora_instance,
    "aws_elasticache_cluster": _cache,
    "aws_elasticache_replication_group": _cache,
    "aws_nat_gateway": _nat,
    "aws_lb": _load_balancer,
    "aws_alb": _load_balancer,
    "aws_vpc_endpoint": _endpoint,
    "aws_eks_cluster": _eks_cluster,
    "aws_eks_node_group": _node_group,
    "aws_autoscaling_group": _scaling_group,
    "aws_ecs_service": _fargate,
    "aws_kms_key": _key,
    "aws_secretsmanager_secret": _secret,
}
