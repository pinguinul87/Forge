"""Prometheus and compatible systems: queries, status and error budgets. Only GET requests are made."""

import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel

from platform_agent.tools.report import ToolError
from platform_agent.tools.telemetry import Endpoint, iso, time_range

Subject = Literal["targets", "alerts", "rules", "metrics"]

MAX_DAYS = 31
MAX_ITEMS = 100
_POINTS = 60
_MAX_POINTS = 500
_MAX_SERIES = 50
_SERIES_WITH_POINTS = 10
_MIN_STEP = 15
# A metric name with optional label matchers. Prometheus itself parses the rest.
_SELECTOR = re.compile(r"[a-zA-Z_:][\w:]*(\{.*\})?|\{.+\}")


class Series(BaseModel):
    labels: dict[str, str]
    last: str
    min: float | None = None
    max: float | None = None
    max_at: str | None = None
    mean: float | None = None
    samples: int = 1
    points: list[tuple[str, str]] | None = None


class QueryResult(BaseModel):
    source: str
    query: str
    period: str
    step_seconds: int | None
    series_total: int
    series: list[Series]
    notes: list[str]


class Listing(BaseModel):
    source: str
    subject: str
    total: int
    summary: dict[str, int]
    items: list[dict[str, Any]]
    notes: list[str]


class BurnRate(BaseModel):
    window: str
    error_percent: float | None
    burn_rate: float | None


class ErrorBudget(BaseModel):
    source: str
    objective_percent: float
    window_days: int
    achieved_percent: float | None
    budget_consumed_percent: float | None
    events: float | None
    failed_events: float | None
    burn_rates: list[BurnRate]
    assessment: str
    queries: list[str]
    notes: list[str]


def query(endpoint: Endpoint, expression: str, start: str | None, end: str, step: int | None) -> QueryResult:
    notes: list[str] = []
    if start is None:
        if step is not None:
            raise ToolError("step needs a start. Without a start the query is evaluated once, at the end time.")
        # The length of the range is irrelevant here: this only parses and checks the end.
        moment = time_range("2000-01-01T00:00:00Z", end, max_days=100_000).end
        data = _get(endpoint, "query", {"query": expression, "time": _unix(moment), "timeout": "20s"}, notes)
        period, step_used = iso(moment), None
    else:
        window = time_range(start, end, MAX_DAYS)
        step_used = step or max(_MIN_STEP, math.ceil(window.seconds / _POINTS))
        if window.seconds / step_used > _MAX_POINTS:
            raise ToolError(f"That step gives more than {_MAX_POINTS} points. Use a larger step or a shorter range.")
        params = {"query": expression, "start": _unix(window.start), "end": _unix(window.end)}
        data = _get(endpoint, "query_range", {**params, "step": str(step_used), "timeout": "20s"}, notes)
        period = str(window)

    kind, result = data["resultType"], data["result"]
    if kind in ("scalar", "string"):
        series = [Series(labels={}, last=str(result[1]))]
    else:
        series = [_series(item) for item in result]
        if any("histogram" in item or "histograms" in item for item in result):
            notes.append("Native histograms are not shown. Use histogram_quantile() or histogram_count().")
    if not series:
        notes.append(
            "No data. This can mean that nothing happened, that the name or a label is wrong, or that the target is "
            "not scraped. Check with prometheus_inspect before concluding anything."
        )
    # Largest first, so that what is cut off is what matters least in most queries.
    series.sort(key=lambda item: -(item.max if item.max is not None else -math.inf))
    if len(series) > _MAX_SERIES:
        notes.append(f"Showing the {_MAX_SERIES} series with the highest values of {len(series)}. Aggregate or filter.")
    if step_used and len(series) > _SERIES_WITH_POINTS:
        notes.append(f"Points are included only for the first {_SERIES_WITH_POINTS} series.")
        for item in series[_SERIES_WITH_POINTS:]:
            item.points = None
    return QueryResult(
        source=endpoint.name,
        query=expression,
        period=period,
        step_seconds=step_used,
        series_total=len(series),
        series=series[:_MAX_SERIES],
        notes=notes,
    )


def inspect(endpoint: Endpoint, subject: Subject, match: str | None) -> Listing:
    notes: list[str] = []
    items: list[dict[str, Any]]
    if subject == "targets":
        targets = _get(endpoint, "targets", {"state": "active"}, notes)["activeTargets"]
        items = [
            {
                "health": target["health"],
                "labels": target["labels"],
                "url": target["scrapeUrl"],
                "last_error": target["lastError"],
                "last_scrape": target["lastScrape"],
            }
            for target in targets
        ]
        items.sort(key=lambda item: item["health"] == "up")
        state = "health"
    elif subject == "alerts":
        items = [
            {
                "state": alert["state"],
                "labels": alert["labels"],
                "annotations": alert["annotations"],
                "active_since": alert.get("activeAt"),
                "value": alert.get("value"),
            }
            for alert in _get(endpoint, "alerts", {}, notes)["alerts"]
        ]
        items.sort(key=lambda item: item["state"] != "firing")
        state = "state"
        notes.append("These are the alerts of this server now. Silences and routing are in Alertmanager.")
    elif subject == "rules":
        items = [
            {
                "group": group["name"],
                "name": rule["name"],
                "type": rule["type"],
                "state": rule.get("state", "recording"),
                "query": rule["query"],
                "for_seconds": rule.get("duration"),
                "health": rule["health"],
                "last_error": rule.get("lastError", ""),
            }
            for group in _get(endpoint, "rules", {}, notes)["groups"]
            for rule in group["rules"]
        ]
        items.sort(key=lambda item: item["health"] == "ok")
        state = "state"
    else:
        names = _get(endpoint, "label/__name__/values", {}, notes)
        metadata = _get(endpoint, "metadata", {}, notes)
        items = []
        for name in names:
            known = (metadata.get(name) or [{}])[0]
            items.append({"name": name, "type": known.get("type", "unknown"), "help": known.get("help", "")})
        state = "type"
    if match:
        items = [item for item in items if match.lower() in str(item).lower()]
    if len(items) > MAX_ITEMS:
        notes.append(f"Showing {MAX_ITEMS} of {len(items)}. Filter with match.")
    summary: dict[str, int] = {}
    for item in items:
        summary[item[state]] = summary.get(item[state], 0) + 1
    return Listing(
        source=endpoint.name,
        subject=subject,
        total=len(items),
        summary=summary,
        items=items[:MAX_ITEMS],
        notes=notes,
    )


def error_budget(
    endpoint: Endpoint, total: str, bad: str | None, good: str | None, objective: float, window_days: int
) -> ErrorBudget:
    """Compare the ratio of failed events with an objective, over the SLO window and shorter ones."""
    if (bad is None) == (good is None):
        raise ToolError("Pass either bad or good, as a counter selector.")
    for selector in filter(None, (total, bad, good)):
        if not _SELECTOR.fullmatch(selector):
            raise ToolError(f"{selector!r} must be a counter selector, such as http_requests_total{{code=~'5..'}}.")
    allowed = 1 - objective / 100
    notes: list[str] = []
    queries: list[str] = []

    def count(selector: str, window: str) -> float | None:
        expression = f"sum(increase({selector}[{window}]))"
        queries.append(expression)
        result = _get(endpoint, "query", {"query": expression, "timeout": "20s"}, notes)["result"]
        value = float(result[0]["value"][1]) if result else None
        return value if value is not None and math.isfinite(value) else None

    def measure(window: str) -> tuple[float | None, float | None]:
        events = count(total, window)
        if not events:
            return events, None
        part = count(bad or str(good), window)
        if part is None:
            if good:
                notes.append(f"Nothing matches the good events over {window}, so every event counts as failed.")
                return events, events
            notes.append(f"Nothing matches the bad events over {window}: no failures, or a wrong selector.")
            return events, 0.0
        # increase() extrapolates each series separately, which can push the difference just below zero.
        return events, part if bad else max(0.0, events - part)

    window = f"{window_days}d"
    events, failed = measure(window)
    rates = []
    for short in ("6h", "1h", "30m", "5m"):
        some, wrong = measure(short)
        ratio = wrong / some if some and wrong is not None else None
        rates.append(
            BurnRate(
                window=short,
                error_percent=None if ratio is None else _round(ratio * 100),
                burn_rate=None if ratio is None else _round(ratio / allowed),
            )
        )
    before = iso(datetime.now(UTC) - timedelta(days=window_days))
    if events and not _get(endpoint, "query", {"query": f"count({total})", "time": before}, notes)["result"]:
        notes.append(f"There is no data from {before}, so the figures cover less than {window_days} days.")
    ratio = failed / events if events and failed is not None else None
    consumed = None if ratio is None else ratio / allowed * 100
    return ErrorBudget(
        source=endpoint.name,
        objective_percent=objective,
        window_days=window_days,
        achieved_percent=None if ratio is None else round(100 - ratio * 100, 5),
        budget_consumed_percent=None if consumed is None else _round(consumed),
        events=None if events is None else round(events, 1),
        failed_events=None if failed is None else round(failed, 1),
        burn_rates=rates,
        assessment=_assess(consumed, {rate.window: rate.burn_rate for rate in rates}, window_days),
        queries=queries,
        notes=list(dict.fromkeys(notes)),
    )


def _assess(consumed: float | None, burn: dict[str, float | None], window_days: int) -> str:
    if consumed is None:
        return "Unknown: there are no events to measure. Check the selectors and that the target is scraped."
    # Multi-window burn rates: 2% of the budget in 1 hour, and 5% in 6 hours.
    fast, slow = 0.02 * window_days * 24, 0.05 * window_days * 24 / 6
    parts = [f"{consumed:.4g}% of the error budget is consumed."]
    if consumed >= 100:
        parts.append("The objective is missed for this window.")
    if (burn["1h"] or 0) >= fast and (burn["5m"] or 0) >= fast:
        parts.append(f"Burning fast now: over {fast:.3g} times the sustainable rate for 1h and 5m. This merits a page.")
    elif (burn["6h"] or 0) >= slow and (burn["30m"] or 0) >= slow:
        parts.append(f"Burning now: over {slow:.3g} times the sustainable rate for 6h and 30m. This merits a page.")
    else:
        parts.append("The current burn rate is below the paging thresholds.")
    return " ".join(parts)


def check(endpoint: Endpoint) -> str:
    """Prove that the address, the credentials and the API work."""
    _get(endpoint, "query", {"query": "1"}, [], timeout=10)
    return "answers queries"


def _get(endpoint: Endpoint, path: str, params: dict[str, str], notes: list[str], timeout: float = 30) -> Any:
    reply = endpoint.get(f"/api/v1/{path}", params, timeout)
    body = reply.body if isinstance(reply.body, dict) else {}
    if body.get("status") == "error":
        raise ToolError(f"{endpoint.name}: {body.get('error')}")
    if reply.status != 200 or "data" not in body:
        raise ToolError(f"{endpoint.name} does not answer like Prometheus (HTTP {reply.status} for /api/v1/{path}).")
    notes += [str(note) for note in [*body.get("warnings", []), *body.get("infos", [])]]
    return body["data"]


def _series(item: dict[str, Any]) -> Series:
    if "values" not in item:
        _, last = item.get("value") or (0, "native histogram")
        value = _number(last)
        return Series(labels=item["metric"], last=last, min=value, max=value, mean=value)
    values = item["values"]
    finite = [(number, moment) for moment, text in values if (number := _number(text)) is not None]
    numbers = [number for number, _ in finite]
    highest = max(finite) if finite else None
    return Series(
        labels=item["metric"],
        last=values[-1][1],
        min=min(numbers, default=None),
        max=highest[0] if highest else None,
        max_at=_text(highest[1]) if highest else None,
        mean=_round(sum(numbers) / len(numbers)) if numbers else None,
        samples=len(values),
        points=[(_text(moment), text) for moment, text in values],
    )


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _round(value: float) -> float:
    return float(f"{value:.6g}")


def _unix(moment: datetime) -> str:
    return f"{moment.timestamp():.3f}"


def _text(unix: float) -> str:
    return iso(datetime.fromtimestamp(unix, UTC))
