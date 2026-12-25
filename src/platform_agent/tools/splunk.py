"""Splunk: bounded, read-only searches.

SPL is a pipeline that can also delete, write, send mail and run scripts. Only commands known to read are
let through, and anything whose meaning cannot be seen here, such as a macro, is refused. The role behind
the credential is the real boundary. This check is there because that role may allow more than reading.
"""

import re
from typing import Any

from pydantic import BaseModel

from platform_agent.tools.report import ToolError
from platform_agent.tools.telemetry import Endpoint, time_range

MAX_DAYS = 7
_MAX_CHARS = 30_000
_MAX_VALUE = 2_000
_SECONDS = 60

_COMMANDS = frozenset(
    """
    abstract accum addcoltotals addtotals append appendcols appendpipe autoregress bin bucket chart cluster
    convert dbinspect dedup delta eval eventcount eventstats extract fields fieldsummary filldown fillnull foreach
    format head highlight inputlookup iplocation join kv lookup makemv makeresults mcatalog metadata metasearch
    mstats mvcombine mvexpand nomv outlier rangemap rare regex reltime rename replace return reverse rex search
    sort spath stats strcat streamstats table tags tail timechart timewrap top transaction transpose trendline
    tstats typeahead typer uniq untable walklex where xmlkv xpath xyseries
    """.split()  # noqa: SIM905
)
# Refused as words anywhere, quoted or not, in case Splunk reads the quoting differently from this module.
_FORBIDDEN = re.compile(
    r"[|\[]\s*(?:delete|collect|mcollect|meventcollect|outputlookup|outputcsv|outputtext|tscollect|sendemail|sendalert"
    r"|script|run|runshellscript|map|rest|savedsearch|savedsplunk|macro|dump|dbxquery|dbxoutput|dbxlookup|fit|ai)\b"
    r"|\bsavedsearch\b|\bdnslookup\b",
    re.IGNORECASE,
)
_TIME_TERM = re.compile(r"\b(?:_index_)?(?:earliest|latest)\s*=|\b(?:start|end)time\w*\s*=", re.IGNORECASE)
_STRING = re.compile(r'"(?:\\.|[^"\\])*"', re.DOTALL)
_SEPARATOR = re.compile(r"[|\[]")
_WORD = re.compile(r"\s*([a-z]+)(?=[\s\[]|$)", re.IGNORECASE)


class SearchResult(BaseModel):
    source: str
    search: str
    period: str
    returned: int
    more_available: bool
    rows: list[dict[str, Any]]
    notes: list[str]


def search(endpoint: Endpoint, spl: str, start: str, end: str, limit: int) -> SearchResult:
    spl = read_only(spl)
    period = time_range(start, end, MAX_DAYS)
    form = {
        "search": spl,
        "exec_mode": "oneshot",
        "output_mode": "json",
        "earliest_time": f"{period.start.timestamp():.3f}",
        "latest_time": f"{period.end.timestamp():.3f}",
        "count": str(limit + 1),
        "max_time": str(_SECONDS),
    }
    reply = endpoint.post("/services/search/v2/jobs", form, timeout=_SECONDS + 30)
    body = reply.body if isinstance(reply.body, dict) else {}
    messages = [f"{message.get('type')}: {message.get('text')}" for message in body.get("messages", [])]
    if reply.status >= 400 or "results" not in body:
        reason = "; ".join(messages) or f"HTTP {reply.status} without an explanation"
        raise ToolError(f"{endpoint.name} did not run the search. {reason}")
    notes = [message for message in messages if not message.startswith(("DEBUG", "INFO"))]
    results = body["results"]
    rows: list[dict[str, Any]] = []
    size = 0
    for result in results[:limit]:
        row = {key: _short(value) for key, value in result.items() if key == "_time" or key == "_raw" or key[0] != "_"}
        size += len(str(row))
        if size > _MAX_CHARS:
            notes.append(f"Showing {len(rows)} rows because of their size. Select fields with table, or aggregate.")
            break
        rows.append(row)
    if not results:
        notes.append(
            "No results. Splunk also returns nothing, without an error, for an index the role cannot see. "
            "Check that data exists: runbooks/splunk-search-troubleshooting.md."
        )
    return SearchResult(
        source=endpoint.name,
        search=spl,
        period=str(period),
        returned=len(rows),
        more_available=len(results) > len(rows),
        rows=rows,
        notes=notes,
    )


def read_only(spl: str) -> str:
    """Return the search as it will be sent, or refuse it."""
    spl = spl.strip()
    if "`" in spl:
        raise ToolError("Macros and comments are refused, because they can hide a command. Write the macro out.")
    if _TIME_TERM.search(spl):
        raise ToolError("Set the period with start and end, not with earliest or latest inside the search.")
    # The second reading catches a word that is split by quotes, such as "dele"te.
    if found := _FORBIDDEN.search(spl) or _FORBIDDEN.search(re.sub(r"[\"']", "", spl)):
        raise ToolError(f"{found[0].strip('|[ ')!r} is refused: it can write, send, run or reveal more than a search.")
    bare = _STRING.sub('""', spl)
    if bare.count('"') % 2 or '\\"' in bare:
        raise ToolError("The quotes in this search are not balanced.")
    if not spl.startswith("|") and not re.match(r"search\s", spl, re.IGNORECASE):
        spl, bare = f"search {spl}", f"search {bare}"
    first, *rest = _SEPARATOR.split(bare)
    segments = [first] if first.strip() else []
    for segment in [*segments, *rest]:
        if not segment.strip():  # "[|" and a leading "|": the command is in the next segment
            continue
        word = _WORD.match(segment)
        if word is None or word[1].lower() not in _COMMANDS:
            name = segment.split()[0][:40]
            raise ToolError(f"{name!r} is not on the list of commands known to only read, so the search was not run.")
    return spl


def check(endpoint: Endpoint) -> str:
    """Prove that the address, the credentials and the API work."""
    reply = endpoint.get("/services/server/info", {"output_mode": "json"}, timeout=10)
    try:
        return f"Splunk {reply.body['entry'][0]['content']['version']}"
    except (KeyError, IndexError, TypeError):
        raise ToolError(
            f"{endpoint.name} does not answer like Splunk (HTTP {reply.status}). Use the management address, "
            "usually port 8089, not the web interface."
        ) from None


def _short(value: Any) -> Any:
    if isinstance(value, str) and len(value) > _MAX_VALUE:
        return value[:_MAX_VALUE] + " [truncated]"
    return value
