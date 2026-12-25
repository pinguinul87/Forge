"""Queries against a real Prometheus.

Set PLATFORM_AGENT_TEST_PROMETHEUS to a prometheus program. The test starts it on this machine with its own
configuration and data, together with a small target to scrape, and stops both afterwards.
"""

import os
import socket
import subprocess
import threading
import time
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from platform_agent.config import Config, Source, save_config

PROMETHEUS = os.environ.get("PLATFORM_AGENT_TEST_PROMETHEUS", "")
pytestmark = [
    pytest.mark.anyio,
    pytest.mark.usefixtures("metrics", "operation"),
    pytest.mark.skipif(not PROMETHEUS, reason="PLATFORM_AGENT_TEST_PROMETHEUS is not set"),
]

SETTINGS = """
global: {{scrape_interval: 1s, evaluation_interval: 1s}}
rule_files: [rules.yml]
scrape_configs:
  - job_name: shop
    static_configs: [{{targets: ["127.0.0.1:{target}"]}}]
  - job_name: broken
    static_configs: [{{targets: ["127.0.0.1:1"]}}]
"""
RULES = """
groups:
  - name: shop
    rules:
      - {alert: TargetDown, expr: up == 0, annotations: {summary: "{{ $labels.job }} is down"}}
      - {record: "job:up", expr: "sum by (job) (up)"}
"""


class Target(BaseHTTPRequestHandler):
    """90 good and 10 failed requests per second, and enough series to need a limit."""

    started = time.time()

    def do_GET(self) -> None:
        age = time.time() - self.started
        lines = [
            "# HELP http_requests_total Requests by status.",
            "# TYPE http_requests_total counter",
            f'http_requests_total{{code="200"}} {age * 90}',
            f'http_requests_total{{code="500"}} {age * 10}',
            "# TYPE strange gauge",
            "strange NaN",
            "# TYPE many gauge",
            *(f'many{{n="{number}"}} {number}' for number in range(70)),
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write("\n".join([*lines, ""]).encode())

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture(scope="module")
def address(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    folder = tmp_path_factory.mktemp("prometheus")
    target = ThreadingHTTPServer(("127.0.0.1", 0), Target)
    threading.Thread(target=target.serve_forever, daemon=True).start()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    (folder / "prometheus.yml").write_text(SETTINGS.format(target=target.server_port))
    (folder / "rules.yml").write_text(RULES)
    url = f"http://127.0.0.1:{port}"
    with (folder / "log").open("w") as log:
        process = subprocess.Popen(
            [
                PROMETHEUS,
                f"--config.file={folder / 'prometheus.yml'}",
                f"--storage.tsdb.path={folder / 'data'}",
                f"--web.listen-address=127.0.0.1:{port}",
            ],
            stdout=log,
            stderr=log,
        )
    try:
        for _ in range(60):  # until the recording rule has data, so scraping and rules both work
            try:
                with urllib.request.urlopen(f"{url}/api/v1/query?query=job:up%20offset%203s", timeout=2) as reply:
                    if b'"shop"' in reply.read():
                        break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            pytest.fail((folder / "log").read_text()[-2000:])
        yield url
    finally:
        process.terminate()
        process.wait(20)
        target.shutdown()


@pytest.fixture
def metrics(config: Config, address: str) -> None:
    source = Source(type="prometheus", url=address)
    save_config(config.model_copy(update={"sources": {"local": source}}))


async def test_range_query_summarises_each_series(agent) -> None:
    query = "sum by (code) (rate(http_requests_total[4s]))"
    result = await agent("prometheus_query", source="local", query=query, start="-1m", step_seconds=1)
    assert result["series_total"] == 2
    good, failed = result["series"]  # the largest comes first
    assert good["labels"] == {"code": "200"}
    assert float(good["last"]) == pytest.approx(90, rel=0.2)
    assert failed["mean"] == pytest.approx(10, rel=0.3)
    assert failed["min"] <= failed["mean"] <= failed["max"]
    assert len(failed["points"]) == failed["samples"] > 1
    assert failed["max_at"].endswith("Z")


async def test_limits_and_special_values(agent) -> None:
    many = await agent("prometheus_query", source="local", query="many", start="-1m")
    assert many["series_total"] == 70
    assert len(many["series"]) == 50
    assert many["series"][0]["labels"]["n"] == "69"
    assert many["step_seconds"] == 15
    assert sum(series["points"] is not None for series in many["series"]) == 10
    strange = await agent("prometheus_query", source="local", query="strange")
    assert strange["series"][0]["last"] == "NaN"
    assert strange["series"][0]["max"] is None
    assert (await agent("prometheus_query", source="local", query="scalar(vector(3))"))["series"][0]["last"] == "3"
    assert "No data" in (await agent("prometheus_query", source="local", query="absent_metric"))["notes"][0]


async def test_mistakes_are_explained(agent) -> None:
    assert "parse error" in await agent.error("prometheus_query", source="local", query="sum((")
    assert "31 days" in await agent.error("prometheus_query", source="local", query="up", start="-40d")
    message = await agent.error("prometheus_query", source="local", query="up", start="-1d", step_seconds=1)
    assert "500 points" in message


async def test_status_puts_problems_first(agent) -> None:
    targets = await agent("prometheus_inspect", source="local", subject="targets")
    assert targets["summary"] == {"down": 1, "up": 1}
    assert "connection refused" in targets["items"][0]["last_error"]
    alerts = await agent("prometheus_inspect", source="local", subject="alerts")
    assert alerts["items"][0]["annotations"]["summary"] == "broken is down"
    rules = await agent("prometheus_inspect", source="local", subject="rules")
    assert {rule["type"] for rule in rules["items"]} == {"alerting", "recording"}
    names = await agent("prometheus_inspect", source="local", subject="metrics", match="http_requests")
    assert names["items"] == [{"name": "http_requests_total", "type": "counter", "help": "Requests by status."}]


async def test_error_budget_of_a_service_that_fails_one_request_in_ten(agent) -> None:
    counters = {"total": "http_requests_total", "source": "local"}
    failed = 'http_requests_total{code=~"5.{2}"}'
    result = await agent("error_budget", **counters, bad=failed, objective_percent=99)
    assert result["achieved_percent"] == pytest.approx(90, abs=1)
    assert result["budget_consumed_percent"] == pytest.approx(1000, rel=0.1)  # 10% failed, 1% allowed
    assert {rate["window"]: rate["burn_rate"] for rate in result["burn_rates"]}["5m"] == pytest.approx(10, rel=0.1)
    assert "missed" in result["assessment"]
    assert "merits a page" in result["assessment"]  # 10 is above 6, the slow threshold, but below 14.4
    assert "6h and 30m" in result["assessment"]
    assert any("cover less than 30 days" in note for note in result["notes"])

    same = await agent("error_budget", **counters, good='http_requests_total{code="200"}', objective_percent=99)
    assert same["achieved_percent"] == pytest.approx(90, abs=1)


async def test_error_budget_does_not_mistake_silence_for_success(agent) -> None:
    nothing = await agent("error_budget", source="local", total="absent_total", bad="absent", objective_percent=99)
    assert nothing["achieved_percent"] is None
    assert "Unknown" in nothing["assessment"]
    wrong = {"source": "local", "total": "http_requests_total", "objective_percent": 99}
    perfect = await agent("error_budget", **wrong, bad="absent_total")
    assert perfect["achieved_percent"] == 100
    assert "wrong selector" in perfect["notes"][0]
    assert "counter selector" in await agent.error("error_budget", **wrong, bad="rate(x[5m])")
    assert "either" in await agent.error("error_budget", **wrong)
