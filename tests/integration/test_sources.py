"""Metric and log sources: configuration by the user, and what is sent to them.

The Splunk here is an imitation. Its answers follow the recorded ones in Splunk's own SDK for Java
(resultsMVOneshot5.json). It shows what this project sends and how it reads answers, not that a real Splunk
accepts it.
"""

import io
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from platform_agent.cli import main
from platform_agent.config import Config, Source, load_config, save_config, write_private
from platform_agent.doctor import diagnose
from platform_agent.tools import telemetry

pytestmark = pytest.mark.anyio
TOKEN = "s3cr3t-splunk-value"


class FakeServer:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, str], str | None]] = []
        self.answers: dict[str, tuple[int, Any]] = {
            "/services/server/info": (200, {"entry": [{"content": {"version": "10.0.1"}}]}),
            "/services/search/v2/jobs": (200, results([])),
            "/api/v1/query": (200, {"status": "success", "data": {"resultType": "vector", "result": []}}),
        }
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.answer(urlsplit(self.path).query)

            def do_POST(self) -> None:
                self.answer(self.rfile.read(int(self.headers["Content-Length"])).decode())

            def answer(self, form: str) -> None:
                path = urlsplit(self.path).path
                fields = {key: values[0] for key, values in parse_qs(form).items()}
                fake.requests.append((self.command, path, fields, self.headers["Authorization"]))
                status, body = fake.answers.get(path, (404, {}))
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/stolen")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"


def results(rows: list[dict[str, Any]], messages: list[dict[str, str]] | None = None) -> dict[str, Any]:
    return {"preview": False, "init_offset": 0, "messages": messages or [], "results": rows}


@pytest.fixture
def fake() -> Iterator[FakeServer]:
    fake = FakeServer()
    threading.Thread(target=fake.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def splunk(config: Config, fake: FakeServer) -> FakeServer:
    logs = Source(type="splunk", url=fake.url, auth="bearer")
    metrics = Source(type="prometheus", url=fake.url)
    save_config(config.model_copy(update={"sources": {"logs": logs, "metrics": metrics}}))
    write_private(config.credential_path("logs"), TOKEN)
    return fake


SEARCH = {"source": "logs", "search": "index=web error", "start": "-1h"}


async def test_search_is_bounded_and_read_correctly(agent, operation: str, splunk: FakeServer) -> None:
    row = {
        "_bkt": "x", "_cd": "1:2", "_time": "2026-12-25T10:00:00.000+00:00", "host": "web-1",
        "_raw": "login password=hunter2xyz failed", "tag": ["a", "b"],
    }  # fmt: skip
    warning = {"type": "WARN", "text": "One indexer did not answer"}
    splunk.answers["/services/search/v2/jobs"] = (200, results([row] * 4, [warning, {"type": "DEBUG", "text": "x"}]))
    found = await agent("splunk_search", **SEARCH, limit=3)
    assert found["returned"] == 3
    assert found["more_available"]
    assert found["notes"] == ["WARN: One indexer did not answer"]
    assert found["rows"][0]["_raw"] == "login password=[REDACTED] failed"
    assert found["rows"][0]["tag"] == ["a", "b"]
    assert "_bkt" not in found["rows"][0]

    method, path, form, authorization = splunk.requests[-1]
    assert (method, path, authorization) == ("POST", "/services/search/v2/jobs", f"Bearer {TOKEN}")
    assert form["search"] == "search index=web error"
    assert (form["exec_mode"], form["output_mode"], form["count"]) == ("oneshot", "json", "4")
    assert float(form["latest_time"]) - float(form["earliest_time"]) == pytest.approx(3600, abs=1)
    assert float(form["max_time"]) <= 60

    event = (await agent("agent_get_operation", operation_id=operation))["events"][-1]
    assert "index=web error" in event["input"]
    assert "3 rows" in event["output"]
    assert "hunter2xyz" not in json.dumps(await agent("agent_get_operation", operation_id=operation))


async def test_a_refused_search_never_leaves_this_machine(agent, operation: str, splunk: FakeServer) -> None:
    assert "refused" in await agent.error("splunk_search", **{**SEARCH, "search": "index=web | delete"})
    assert "7 days" in await agent.error("splunk_search", **{**SEARCH, "start": "-30d"})
    assert splunk.requests == []


async def test_problems_are_explained_without_the_credential(agent, operation: str, splunk: FakeServer) -> None:
    jobs = "/services/search/v2/jobs"
    assert "index the role cannot see" in (await agent("splunk_search", **SEARCH))["notes"][0]
    fatal = {"messages": [{"type": "FATAL", "text": "Unknown search command 'x'."}]}
    for answer, expected in [
        ((400, fatal), "Unknown search command"),
        ((401, {}), "source login logs"),
        ((302, {}), "redirects"),
        ((500, b"<html>"), "HTTP 500"),
        ((200, b"[" * 100_000), "HTTP 200"),
    ]:
        splunk.answers[jobs] = answer
        message = await agent.error("splunk_search", **SEARCH)
        assert expected in message
        assert TOKEN not in message
    assert all(path == jobs for _, path, _, _ in splunk.requests), "a redirect was followed"


async def test_a_huge_answer_is_not_read_to_the_end(
    agent, operation: str, splunk: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telemetry, "MAX_RESPONSE", 1000)
    splunk.answers["/services/search/v2/jobs"] = (200, b"x" * 5000)
    assert "Narrow the query" in await agent.error("splunk_search", **SEARCH)


async def test_long_events_do_not_flood_the_model(agent, operation: str, splunk: FakeServer) -> None:
    splunk.answers["/services/search/v2/jobs"] = (200, results([{"_raw": "y" * 50_000}] * 40))
    found = await agent("splunk_search", **SEARCH)
    assert len(json.dumps(found)) < 40_000
    assert found["more_available"]
    assert "because of their size" in found["notes"][0]


async def test_an_unknown_source_lists_the_right_ones(agent, operation: str, splunk: FakeServer) -> None:
    assert "sources: metrics" in await agent.error("prometheus_query", source="logs", query="up")
    assert "sources: logs" in await agent.error("splunk_search", **{**SEARCH, "source": "metrics"})


async def test_without_sources_the_user_is_told_how_to_add_one(agent, operation: str) -> None:
    assert "source add" in await agent.error("prometheus_query", source="x", query="up")


async def test_a_source_added_while_the_server_runs_is_used(agent, operation: str, fake: FakeServer) -> None:
    assert main(["source", "add", "metrics", "--type", "prometheus", "--url", fake.url]) == 0
    result = await agent("prometheus_query", source="metrics", query="up")
    assert "No data" in result["notes"][0]


class TestCommand:
    def add(self, fake: FakeServer, *extra: str) -> int:
        return main(["source", "add", "logs", "--type", "splunk", "--url", fake.url, *extra])

    def test_token_is_checked_then_stored_privately(
        self, config: Config, fake: FakeServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr("sys.stdin", io.StringIO(TOKEN + "\n"))
        assert self.add(fake) == 0
        assert fake.requests[-1][3] == f"Bearer {TOKEN}"
        path = config.credential_path("logs")
        assert path.read_text() == TOKEN
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
        assert TOKEN not in config.path.read_text()
        assert main(["source", "list"]) == 0
        output = capsys.readouterr().out
        assert "Splunk 10.0.1" in output
        assert "stored privately" in output
        assert TOKEN not in output

        assert self.add(fake) == 1, "an existing source is not overwritten silently"
        monkeypatch.setattr("sys.stdin", io.StringIO("new-token\n"))
        assert main(["source", "login", "logs"]) == 0
        assert path.read_text() == "new-token"
        assert main(["source", "remove", "logs"]) == 0
        assert not path.exists()
        assert load_config().sources == {}

    def test_nothing_is_saved_when_the_check_fails(
        self, config: Config, fake: FakeServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake.answers["/services/server/info"] = (401, {})
        monkeypatch.setattr("sys.stdin", io.StringIO(TOKEN))
        assert self.add(fake) == 1
        assert "Not saved" in capsys.readouterr().err
        assert load_config().sources == {}
        assert not config.credential_path("logs").exists()

    def test_token_from_the_environment_is_not_stored(
        self, config: Config, fake: FakeServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert self.add(fake, "--token-env", "MY_TOKEN") == 1
        monkeypatch.setenv("MY_TOKEN", TOKEN)
        assert self.add(fake, "--token-env", "MY_TOKEN") == 0
        assert fake.requests[-1][3] == f"Bearer {TOKEN}"
        assert not config.credential_path("logs").exists()

    def test_basic_authentication(self, config: Config, fake: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("sys.stdin", io.StringIO("reader:pa:ss"))
        assert self.add(fake, "--auth", "basic") == 0
        assert fake.requests[-1][3] == "Basic cmVhZGVyOnBhOnNz"

    def test_mistakes_are_explained(self, config: Config, capsys: pytest.CaptureFixture[str]) -> None:
        for name, url, expected in [
            ("logs", "http://splunk.example.com:8089", "https"),
            ("../logs", "https://splunk.example.com", "not a valid source name"),
        ]:
            assert main(["source", "add", name, "--type", "splunk", "--url", url]) == 1
            assert expected in capsys.readouterr().err


def test_doctor_reports_each_source(splunk: FakeServer, config: Config) -> None:
    splunk.answers["/api/v1/query"] = (404, {})
    checks = {check.name: check for check in diagnose().checks}
    assert checks["Source logs"].status == "ok"
    assert checks["Source metrics"].status == "warning"
    config.credential_path("logs").chmod(0o644)
    checks = {check.name: check for check in diagnose().checks}
    assert "credentials/logs" in checks["Permissions"].detail
