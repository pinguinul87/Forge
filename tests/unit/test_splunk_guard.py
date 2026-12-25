"""Which searches may reach Splunk. The guard must refuse whenever it is not sure."""

import pytest

from platform_agent.tools.report import ToolError
from platform_agent.tools.splunk import read_only

pytestmark = pytest.mark.security


@pytest.mark.parametrize(
    "spl",
    [
        "search index=web status>=500",
        "| tstats count where index=web by sourcetype",
        'search index=web "GET /a|b" | rex "(?<ip>\\d+[.]\\d+)" | stats count by ip',
        "search index=web | append [search index=db error | stats count] | table _time count",
        "search index=web | append [| makeresults | eval a=1]",
        "search index=web | foreach * [eval <<FIELD>>=1]",
        "search index=web action=delete user=rest | stats latest(_time) as last by host",
        'search index=web message="say \\"hi\\" | now"',
    ],
)
def test_reading_is_allowed(spl: str) -> None:
    assert read_only(spl) == spl


def test_search_is_added_when_the_command_is_left_out() -> None:
    assert read_only(" index=web error ") == "search index=web error"
    # Without a pipe this only looks for the word, which is harmless.
    assert read_only("delete index=web") == "search delete index=web"


@pytest.mark.parametrize(
    "spl",
    [
        "search index=web | delete",
        "search index=web |DELETE",
        "search index=web | outputlookup users.csv",
        "search index=web | collect index=summary",
        "search index=web | sendemail to=a@example.com",
        "| rest /servicesNS/-/-/storage/passwords",
        "| savedsearch cleanup",
        "| from savedsearch:cleanup",
        "| dbxquery query=x",
        "search index=web | map search=x",
        "search index=web | append [| delete]",
        "search index=web | append [delete]",
        "search index=web | lookup dnslookup clienthost as h",
        "search index=web | customcommand",
        # Attempts to make the guard and Splunk read different things.
        "search index=web `cleanup`",
        "search index=web | ```x``` delete",
        'search index=web "a\\" | delete',
        'search index=web "a | delete',
        'search index=web \\"a | delete \\"',
        'search index=web x=\\"a\\" | customcommand "b"',
        'search index=web | "delete"',
        'search index=web | del"ete"',
        "search index=web | 'delete'",
        'search index=web "x" | delete "y"',
        "search index=web |\n\tdelete",
        "search index=web | stats count |delete",
        "search index=web | stats(count)",
    ],
)
def test_anything_else_is_refused(spl: str) -> None:
    with pytest.raises(ToolError):
        read_only(spl)


@pytest.mark.parametrize("term", ["earliest=-10y", "latest = now", "_index_earliest=0", "starttime=1", 'earliest="0"'])
def test_the_period_cannot_be_changed_from_inside(term: str) -> None:
    with pytest.raises(ToolError, match="start and end"):
        read_only(f"search index=web {term}")
