"""AWS on-demand prices from the public price lists, which need no account.

The list of EC2 is about 300 MB per region. It is filtered while it downloads, and only the rows that are
used here are kept, for a week.
"""

import csv
import json
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2

from platform_agent.config import write_private
from platform_agent.tools.report import ToolError

_BASE = "https://pricing.us-east-1.amazonaws.com"
_MAX_AGE = 7 * 24 * 3600
_DEADLINE = 300
# Usage types start with a code for the region, such as EUC1-, except in us-east-1.
_PREFIX = re.compile(r"^(?:(?:EU|[A-Z]{2,5}\d)-|[a-z]{2}(?:-[a-z]+)+-\d-)")
_WANTED = {
    "AmazonEC2": r"BoxUsage:.+|EBS:Volume(?:Usage|P-IOPS|P-Throughput)\.(?:gp2|gp3|piops|io2|st1|sc1)|NatGateway-Hours",
    "AmazonRDS": r"(?:InstanceUsage|Multi-AZUsage):.+|RDS:(?:Multi-AZ-)?(?:GP2|GP3|PIOPS|StorageUsage).*",
    "AmazonElastiCache": r"NodeUsage:.+",
    "AWSELB": r"LoadBalancerUsage",
    "AmazonVPC": r"VpcEndpoint-Hours|PublicIPv4:InUseAddress",
    "AmazonEKS": r"AmazonEKS-Hours:perCluster",
    "AmazonECS": r"Fargate-(?:ARM-)?(?:vCPU-Hours:perCPU|GB-Hours)",
    "AWSSecretsManager": r"AWSSecretsManager-Secrets",
    "awskms": r"KMS-Keys",
}
_ENGINES = {
    "Any", "PostgreSQL", "MySQL", "MariaDB", "Aurora PostgreSQL", "Aurora MySQL", "Redis", "Valkey", "Memcached",
}  # fmt: skip


@dataclass(frozen=True)
class PriceList:
    published: str
    prices: dict[str, float]


class Prices:
    """Prices of one region. Lists are loaded when they are first needed."""

    def __init__(self, cache: Path, region: str) -> None:
        self._cache = cache / "prices"
        self.region = region
        self._lists: dict[str, PriceList] = {}

    def get(self, service: str, usage: str, qualifier: str = "") -> float | None:
        """The price of one unit. The qualifier is the operation, or the engine of a database or cache."""
        if service not in self._lists:
            self._lists[service] = self._load(service)
        return self._lists[service].prices.get(f"{usage}|{qualifier}")

    @property
    def published(self) -> str | None:
        """The date of the oldest list that was used."""
        return min((item.published for item in self._lists.values()), default=None)

    def _load(self, service: str) -> PriceList:
        path = self._cache / f"{self.region}-{service}.json"
        if path.exists() and time.time() - path.stat().st_mtime < _MAX_AGE:
            saved = json.loads(path.read_text(encoding="utf-8"))
        else:
            saved = _download(service, self.region)
            self._cache.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_private(path, json.dumps(saved))
        return PriceList(**saved)


def _download(service: str, region: str) -> dict[str, Any]:
    try:
        with httpx2.Client(base_url=_BASE, timeout=30) as client:
            index = client.get(f"/offers/v1.0/aws/{service}/current/region_index.json").raise_for_status().json()
            if region not in index["regions"]:
                known = ", ".join(sorted(index["regions"]))
                raise ToolError(f"AWS publishes no {service} prices for {region!r}. Regions: {known}.")
            address = index["regions"][region]["currentVersionUrl"].removesuffix(".json") + ".csv"
            with client.stream("GET", address) as response:
                return _parse(service, _lines(response.raise_for_status()))
    except (httpx2.HTTPError, ValueError, KeyError) as error:
        raise ToolError(f"The AWS price list for {service} could not be read: {error}") from error


def _lines(response: httpx2.Response) -> Iterator[str]:
    deadline = time.monotonic() + _DEADLINE
    for line in response.iter_lines():
        if time.monotonic() > deadline:
            raise ToolError("Downloading the AWS price list took more than 5 minutes.")
        yield line + "\n"


def _parse(service: str, lines: Iterator[str]) -> dict[str, Any]:
    wanted = re.compile(_WANTED[service])
    reader = csv.reader(lines)
    published = ""
    for row in reader:
        if row[0] == "Publication Date":
            published = row[1][:10]
        if row[0] == "SKU":
            column = {name: number for number, name in enumerate(row)}
            break
    else:
        raise ValueError("it has no header")
    engine = column.get("Database Engine", column.get("Cache Engine"))
    qualifier = column["operation"] if engine is None else engine
    market = column.get("MarketOption")
    prices: dict[str, float] = {}
    for row in reader:
        usage = _PREFIX.sub("", row[column["usageType"]])
        if row[column["TermType"]] != "OnDemand" or row[column["Currency"]] != "USD" or not wanted.fullmatch(usage):
            continue
        if market is not None and row[market] not in ("", "OnDemand"):  # reserved blocks of capacity
            continue
        if engine is not None and row[engine] not in _ENGINES:  # these need a licence, which has its own price
            continue
        if usage.startswith("BoxUsage:") and row[qualifier] != "RunInstances":  # Linux without a licence
            continue
        kind = re.match(r"(InstanceUsage|Multi-AZUsage):", usage)
        if kind:  # RDS shortens db.m5.4xlarge to db.m5.4xl here, but not always
            usage = kind[0] + row[column["Instance Type"]]
        prices[f"{usage}|{row[qualifier]}"] = float(row[column["PricePerUnit"]])
    if not prices:
        raise ValueError("its format has changed")
    return {"published": published, "prices": prices}
