from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from platform_agent.config import Config, Source, load_config, save_config
from platform_agent.tools.report import ToolError
from platform_agent.tools.telemetry import time_range


def test_relative_and_absolute_times() -> None:
    assert time_range("-90m", "now", 1).seconds == 5400
    period = time_range("2026-01-31T14:00:00+02:00", "2026-01-31T13:30:00Z", 1)
    assert period.start == datetime(2026, 1, 31, 12, tzinfo=UTC)
    assert str(period) == "2026-01-31T12:00:00Z to 2026-01-31T13:30:00Z"


@pytest.mark.parametrize(
    ("start", "end", "reason"),
    [
        ("yesterday", "now", "is not a time"),
        ("2026-01-31T14:00:00", "now", "time zone"),
        ("-99999w", "now", "limited to 7 days"),
        ("-8d", "now", "limited to 7 days"),
        ("now", "-1h", "must be before"),
        ("now", "now", "must be before"),
    ],
)
def test_unclear_or_unbounded_periods_are_refused(start: str, end: str, reason: str) -> None:
    with pytest.raises(ToolError, match=reason):
        time_range(start, end, 7)


@pytest.mark.parametrize(
    "url",
    ["prom:9090", "ftp://prom", "https://user:pw@prom", "https://prom/?token=x", "https://", "file:///etc/passwd"],
)
def test_addresses_that_hide_something_are_refused(url: str) -> None:
    with pytest.raises(ValidationError):
        Source(type="prometheus", url=url)


@pytest.mark.parametrize("host", ["prom.example.com", "10.0.0.5", "localhost.example.com"])
def test_credentials_are_not_sent_in_the_clear(host: str) -> None:
    with pytest.raises(ValidationError, match="https"):
        Source(type="splunk", url=f"http://{host}:8089", auth="bearer")
    assert Source(type="prometheus", url=f"http://{host}:9090").auth == "none"
    assert Source(type="splunk", url="http://127.0.0.1:8089", auth="bearer")


def test_sources_survive_saving_and_names_stay_inside_the_folder(tmp_path: Path) -> None:
    source = Source(type="prometheus", url="https://prom.example.com/", auth="basic", ca_file=tmp_path / "ca.pem")
    save_config(Config(data_dir=tmp_path, sources={"prod-1": source}))
    assert load_config(tmp_path).sources == {"prod-1": source}
    assert source.url == "https://prom.example.com"
    with pytest.raises(ValidationError, match="not a valid source name"):
        Config(data_dir=tmp_path, sources={"../../evil": source})
