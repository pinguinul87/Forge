---
name: splunk-search-troubleshooting
description: Diagnose a Splunk search that returns no results, incomplete results, or runs slowly.
---

# Splunk search troubleshooting

## Symptoms

- A search returns no results, fewer than expected, or takes too long.

## Prerequisites

- The exact SPL, time range, time zone, application context and user role.

## Read-only checks

1. `splunk_search` refuses macros and commands that are not known to only read. Expand a macro by hand, or ask the user to run the search in Splunk.
2. Reduce to `index=<index> sourcetype=<sourcetype>` over a short range. Add conditions back one at a time until results disappear.
3. `| tstats count where index=<index> by sourcetype` shows quickly whether data exists.
4. Compare event time and index time: `| eval lag=_indextime-_time | stats avg(lag) max(lag) by host`.
5. Open the Job Inspector for warnings, expanded search and time per command.
6. Check that the role may search the index. Splunk returns nothing, without an error, for an index you cannot see.

## Diagnosis

| Evidence | Likely cause |
|---|---|
| No data in the index at all | Ingestion problem: forwarder, token, or network |
| Data exists, but not for this user | Role or index permissions, or a search filter |
| Events in the future or hours off | Time zone or timestamp extraction |
| A field condition removes everything | Field not extracted in this application context. Field **names** are case-sensitive. |
| Counts stop at a round number | Limit of `subsearch`, `join`, `sort` or `transaction` |
| Slow | Missing index, leading wildcard, or work done before filtering |

## Remediation

- Put `index`, `sourcetype` and literal terms before the first pipe.
- Replace `join` and `transaction` with `stats ... by <key>`.
- Use `sort 0` when every row matters.
- Changes to ingestion, extraction or roles need approval from the Splunk owner.

## Risks

- All-time searches over broad indexes slow the platform for everyone.
- Results can contain personal data and secrets. Report counts and examples with values removed.

## Rollback

Searches change nothing. Revert any saved search, extraction or role change.

## Verification

- The search returns a known event.
- The count agrees with `tstats` for the same range.
