"""Prices of a real plan, tests/data/aws-plan.json, from excerpts of the lists that AWS publishes.

The expected amounts were worked out by hand from the prices for eu-central-1 of December 2026.
"""

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from platform_agent.tools import prices as price_lists
from platform_agent.tools.cost import Estimate, price
from platform_agent.tools.prices import Prices
from platform_agent.tools.report import ToolError

DATA = Path(__file__).parent.parent / "data"


class PriceServer(ThreadingHTTPServer):
    requests: list[str]
    broken = False


class Handler(BaseHTTPRequestHandler):
    server: PriceServer

    def do_GET(self) -> None:
        self.server.requests.append(self.path)
        service = self.path.split("/")[4]
        if self.server.broken:
            body = b"<html>Service unavailable</html>"
        elif self.path.endswith("region_index.json"):
            version = f"/offers/v1.0/aws/{service}/20261210/eu-central-1/index.json"
            body = json.dumps({"regions": {"eu-central-1": {"currentVersionUrl": version}}}).encode()
        else:
            body = (DATA / f"prices/{service}.csv").read_bytes()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[PriceServer]:
    server = PriceServer(("127.0.0.1", 0), Handler)
    server.requests = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(price_lists, "_BASE", f"http://127.0.0.1:{server.server_port}")
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def prices(server: PriceServer, tmp_path: Path) -> Prices:
    return Prices(tmp_path, "eu-central-1")


def plan(*resources: tuple[str, dict[str, Any] | None, dict[str, Any] | None]) -> dict[str, Any]:
    return {
        "resource_changes": [
            {
                "address": address,
                "mode": "managed",
                "type": address.split(".")[-2],
                "change": {"actions": ["update"], "before": before, "after": after},
            }
            for address, before, after in resources
        ]
    }


def test_real_plan(prices: Prices) -> None:
    text = (DATA / "aws-plan.json").read_text()
    assert "plan-secret-value" in text
    result = price(json.loads(text), prices)
    assert {item.address: item.after for item in result.items} == {
        "aws_db_instance.db": 2503.56,  # 3.392 x 730 + 100 x 0.274
        "aws_autoscaling_group.workers": 214.18,  # 3 x 0.0978 x 730, type from the launch template
        "aws_elasticache_replication_group.cache": 42.05,  # 2 x 0.0288 x 730
        "module.net.aws_ecs_service.api": 41.45,  # 2 x (0.5 x 0.04656 + 0.00511) x 730, size from the task
        "aws_instance.web[0]": 39.8,  # 0.048 x 730 + 50 x 0.0952
        "aws_instance.web[1]": 39.8,
        "module.net.aws_nat_gateway.main": 37.96,  # 0.052 x 730
        "module.net.aws_lb.web": 19.71,  # 0.027 x 730
        "module.net.aws_eip.nat": 3.65,  # 0.005 x 730
        "aws_kms_key.main": 1.0,
        "aws_secretsmanager_secret.db": 0.4,
    }
    assert (result.monthly_before, result.monthly_after, result.monthly_difference) == (0, 2943.56, 2943.56)
    assert list(result.charged_by_use) == ["aws_s3_bucket.files"]
    assert list(result.not_priced) == ["aws_mq_broker.mq"]
    assert result.prices_published == "2026-12-10"
    assert "plan-secret-value" not in result.model_dump_json()


def one(prices: Prices, address: str, values: dict[str, Any]) -> Estimate:
    return price(plan((address, None, values)), prices)


@pytest.mark.parametrize(
    ("address", "values", "monthly"),
    [
        # Only what is above the 3000 IOPS and 125 MiB/s that gp3 includes is paid.
        ("aws_ebs_volume.a", {"type": "gp3", "size": 100, "iops": 3000, "throughput": 125}, 9.52),
        ("aws_ebs_volume.a", {"type": "gp3", "size": 100, "iops": 4000, "throughput": 253}, 21.61),
        ("aws_ebs_volume.a", {"type": "io1", "size": 100, "iops": 1000}, 92.9),
        ("aws_db_instance.a", {"engine": "postgres", "instance_class": "db.t4g.medium", "allocated_storage": 20,
                               "storage_type": "io1", "iops": 1000}, 176.0),
        ("aws_rds_cluster_instance.a", {"engine": "aurora-postgresql", "instance_class": "db.t4g.medium"}, 62.05),
        ("aws_elasticache_replication_group.a", {"node_type": "cache.t4g.small", "engine": "redis",
                                                 "num_node_groups": 2, "replicas_per_node_group": 1}, 105.12),
        ("aws_vpc_endpoint.a", {"vpc_endpoint_type": "Interface", "subnet_ids": ["a", "b"]}, 17.52),
        ("aws_vpc_endpoint.a", {"vpc_endpoint_type": "Gateway"}, 0),
        ("aws_eks_cluster.a", {}, 73.0),
        ("aws_eks_node_group.a", {"instance_types": ["t3.medium"], "scaling_config": [{"desired_size": 2}],
                                  "disk_size": 20}, 73.89),
        ("aws_instance.a", {"instance_type": "t3.medium", "associate_public_ip_address": True}, 38.69),
    ],
)  # fmt: skip
def test_prices_by_kind(prices: Prices, address: str, values: dict[str, Any], monthly: float) -> None:
    result = one(prices, address, values)
    assert result.not_priced == {}
    assert result.monthly_after == monthly


@pytest.mark.parametrize(
    ("address", "values", "reason"),
    [
        ("aws_instance.a", {"instance_type": None}, "not known before apply"),
        ("aws_instance.a", {"instance_type": "z9.huge"}, "no on-demand price for BoxUsage:z9.huge"),
        ("aws_instance.a", {"instance_type": "t3.medium", "tenancy": "dedicated"}, "dedicated"),
        ("aws_db_instance.a", {"engine": "oracle-ee", "instance_class": "db.m5.4xlarge"}, "licence"),
        ("aws_rds_cluster_instance.a", {"engine": "aurora-mysql", "instance_class": "db.serverless"}, "Serverless"),
        ("aws_eks_node_group.a", {"instance_types": ["t3.medium"], "capacity_type": "SPOT"}, "spot"),
        ("aws_autoscaling_group.a", {"desired_capacity": 2}, "launch_template could not be followed"),
        ("aws_ecs_service.a", {"launch_type": "EC2"}, "FARGATE"),
        ("aws_unheard_of.a", {}, "not known here"),
    ],
)
def test_what_cannot_be_priced_is_said(prices: Prices, address: str, values: dict[str, Any], reason: str) -> None:
    result = one(prices, address, values)
    assert reason in result.not_priced[address]
    assert (result.items, result.monthly_after) == ([], 0)


def test_change_and_removal(prices: Prices) -> None:
    result = price(
        plan(
            ("aws_instance.web", {"instance_type": "t3.medium"}, {"instance_type": "m7g.large"}),
            ("aws_nat_gateway.old", {}, None),
            ("aws_iam_role.app", None, {}),
            ("random_id.x", None, {}),
        ),
        prices,
    )
    assert result.monthly_before == 73.0  # 0.048 x 730 + 0.052 x 730
    assert result.monthly_after == 71.39
    assert result.monthly_difference == -1.61
    assert result.not_priced == result.charged_by_use == {}


def test_lists_are_downloaded_when_needed_and_kept(prices: Prices, server: PriceServer, tmp_path: Path) -> None:
    one(prices, "aws_iam_role.app", {})
    assert server.requests == []
    one(prices, "aws_kms_key.a", {})
    assert [path.split("/")[4] for path in server.requests] == ["awskms", "awskms"]
    one(Prices(tmp_path, "eu-central-1"), "aws_kms_key.a", {})
    assert len(server.requests) == 2


def test_another_region_than_the_plan(prices: Prices) -> None:
    result = one(prices, "aws_kms_key.a", {"region": "us-east-1"})
    assert "Resources in us-east-1 are priced as if in eu-central-1." in result.assumptions


def test_unknown_region_and_unreadable_list(server: PriceServer, tmp_path: Path) -> None:
    with pytest.raises(ToolError, match="publishes no awskms prices for 'mars-1'"):
        one(Prices(tmp_path, "mars-1"), "aws_kms_key.a", {})
    server.broken = True
    with pytest.raises(ToolError, match="could not be read"):
        one(Prices(tmp_path, "eu-central-1"), "aws_kms_key.a", {})
    assert not (tmp_path / "prices").exists()
