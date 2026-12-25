"""What the metric and log integrations share: a configured endpoint, bounded requests and time ranges."""

import json
import os
import re
import ssl
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2

from platform_agent import COMMAND
from platform_agent.config import Config, Source
from platform_agent.tools.report import ToolError

MAX_RESPONSE = 20 * 1024 * 1024
_RELATIVE = re.compile(r"-(\d{1,5})([smhdw])")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


@dataclass(frozen=True)
class Reply:
    status: int
    body: Any
    """The parsed JSON, or None if the response was something else."""


@dataclass(frozen=True)
class TimeRange:
    start: datetime
    end: datetime

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()

    def __str__(self) -> str:
        return f"{iso(self.start)} to {iso(self.end)}"


class Endpoint:
    """One configured source. Redirects are not followed, so credentials stay with the configured host."""

    def __init__(self, name: str, source: Source, credential: str | None) -> None:
        self.name = name
        self.source = source
        self._credential = credential

    def get(self, path: str, params: Mapping[str, str] | None = None, timeout: float = 30) -> Reply:
        return self._send("GET", path, timeout, params=dict(params or {}))

    def post(self, path: str, form: Mapping[str, str], timeout: float = 30) -> Reply:
        return self._send("POST", path, timeout, data=dict(form))

    def _send(self, method: str, path: str, timeout: float, **content: Any) -> Reply:
        deadline = time.monotonic() + timeout
        try:
            verify = ssl.create_default_context(cafile=self.source.ca_file) if self.source.ca_file else True
            with (
                httpx2.Client(verify=verify, timeout=timeout, headers=self._headers(), auth=self._auth()) as client,
                client.stream(method, self.source.url + path, **content) as response,
            ):
                body = bytearray()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_RESPONSE:
                        raise ToolError(f"{self.name} returned more than 20 MB. Narrow the query or the time range.")
                    if time.monotonic() > deadline:
                        raise ToolError(self._too_slow(timeout))
                status = response.status_code
        except httpx2.TimeoutException as error:
            raise ToolError(self._too_slow(timeout)) from error
        except (httpx2.HTTPError, httpx2.InvalidURL, OSError) as error:
            raise ToolError(f"{self.name} ({self.source.url}) cannot be reached: {error}") from error
        if status in (401, 403):
            raise ToolError(
                f"{self.name} refused the request (HTTP {status}): the credential is missing, wrong or expired, or "
                "its role is not allowed to do this. The user can set a new one with: "
                f"{COMMAND} source login {self.name}"
            )
        if 300 <= status < 400:
            raise ToolError(f"{self.name} redirects elsewhere (HTTP {status}). Configure its final address.")
        try:
            return Reply(status, json.loads(body))
        except (ValueError, RecursionError):  # not JSON, or nested absurdly deep
            return Reply(status, None)

    def _too_slow(self, timeout: float) -> str:
        return f"{self.name} did not answer within {timeout:g} seconds. Narrow the query or the time range."

    def _headers(self) -> dict[str, str]:
        if self.source.auth != "bearer":
            return {}
        return {"Authorization": f"Bearer {self._required()}"}

    def _auth(self) -> tuple[str, str] | None:
        if self.source.auth != "basic":
            return None
        user, _, password = self._required().partition(":")
        return user, password

    def _required(self) -> str:
        if self._credential:
            return self._credential
        if variable := self.source.token_env:
            raise ToolError(
                f"{variable} is not set in the environment of this server. AI clients pass on only some variables: "
                "the user can add it to the client's MCP configuration."
            )
        raise ToolError(f"{self.name} has no credential. The user can set it with: {COMMAND} source login {self.name}")


def find_source(config: Config, name: str, type: str) -> Endpoint:
    source = config.sources.get(name)
    if source is None or source.type != type:
        names = [key for key, value in config.sources.items() if value.type == type]
        if not names:
            raise ToolError(
                f"No {type} source is configured. The user can add one with: "
                f"{COMMAND} source add <name> --type {type} --url <address>"
            )
        raise ToolError(f"Name one of the configured {type} sources: {', '.join(names)}.")
    return Endpoint(name, source, read_credential(config, name))


def read_credential(config: Config, name: str) -> str | None:
    source = config.sources[name]
    if source.auth == "none":
        return None
    if source.token_env:
        return os.environ.get(source.token_env, "").strip() or None
    path = config.credential_path(name)
    return path.read_text(encoding="utf-8").strip() if path.exists() else None


def time_range(start: str, end: str, max_days: int) -> TimeRange:
    now = datetime.now(UTC)
    period = TimeRange(_moment(start, now), _moment(end, now))
    if period.seconds <= 0:
        raise ToolError(f"The start ({iso(period.start)}) must be before the end ({iso(period.end)}).")
    if period.seconds > timedelta(days=max_days).total_seconds():
        raise ToolError(f"The range is limited to {max_days} days. Query a shorter period.")
    return period


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _moment(text: str, now: datetime) -> datetime:
    text = text.strip()
    if text == "now":
        return now
    if match := _RELATIVE.fullmatch(text):
        return now - timedelta(**{_UNITS[match[2]]: int(match[1])})
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        moment = None
    if moment is None or moment.tzinfo is None:
        raise ToolError(f"{text!r} is not a time. Use now, -30m, -6h, -2d, or 2026-01-31T14:05:00Z with a time zone.")
    return moment.astimezone(UTC)
