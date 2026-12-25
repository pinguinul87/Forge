---
name: sre
description: Reliability engineering. SLI, SLO and error budgets, capacity planning, single points of failure, backups, RTO and RPO, incident response and root cause analysis.
---

# SRE

SLO, RTO and RPO are business decisions. Ask for them, or propose values clearly marked as assumptions to confirm.

## SLI, SLO and SLA

- An SLA is a contract with consequences for missing it. Keep the internal SLO stricter, so that there is time to react before the contract is broken.
- Measure what users experience: the ratio of good events to valid events, as close to the user as possible.
- Start with availability and latency for the one or two journeys that matter most.
- Error budget is `1 - SLO`. Over 30 days, 99.9% allows 43.2 minutes of full outage and 99.99% allows 4.32 minutes.
- The target cannot exceed what hard dependencies provide. Three serial dependencies at 99.9% give about 99.7%.
- Agree beforehand what happens when the budget is spent. Without a consequence it is only a dashboard.

Measure an objective with `error_budget`, which reads the counters from Prometheus.

Page on burn rate over two windows, for example 14.4 times the budget over both 1 hour and 5 minutes, which spends 2% of a 30-day budget in an hour. Lower rates become tickets.

## Reliability review

Start with `kubernetes_reliability` for what the objects declare. It cannot see the rest, so walk the request path and ask of each component what happens when it is slow, unavailable, or returns errors. Slow is usually worse than down, because it consumes callers' threads and connections.

- Timeouts on every remote call, shorter than the caller's timeout.
- Retries only for idempotent operations, with a limit, backoff, jitter and a retry budget. Retrying at every layer multiplies load during an outage.
- Look for shared fate: one zone, one NAT gateway, one DNS provider, one expiring certificate, one person with access.

## Capacity

Estimate from measurements: peak rate, resource per request, headroom for losing one zone, and growth until the next review. With three zones, surviving the loss of one means running below about 66%. Find which resource ends first, because adding another one changes nothing:

| Resource | Ends first when | Measure |
|---|---|---|
| CPU | Work per request is high | Throttling, not only use |
| Memory | State, caches or connections grow with load | Working set against the limit, at peak |
| Storage | Data only grows, or disk operations are capped | Days until full, operations and throughput against the volume's cap |
| Network | Large answers, or many short connections | Throughput against the instance's cap, NAT ports in use |
| Request throughput | A pool, lock or quota is shared | Throughput that stops rising while latency rises, in a load test |
| GPU | Weights plus KV cache fill the VRAM, usually before compute does | VRAM at the longest context, times concurrent requests |

Every extra nine and every idle zone costs money. Show the cost next to the risk it removes, with `cost_estimate` where it applies, and let the owner of the budget choose.

## Backup and restore

A backup counts only after a restore has been tested and timed. Compare the measured time with the RTO, and the backup interval with the RPO. Keep one copy in a separate account with deletion protection, since the same credential that deletes the data can often delete its backups. Replication is not a backup: it copies the mistake.

## Incidents

Mitigate first, then diagnose. Follow `runbooks/incident-first-response.md`, and `runbooks/incident-investigation.md` to find the cause. Write the review with `references/incident-review-template.md`.

## Root cause analysis

- Build a timeline from evidence, with timestamps in UTC and links to queries.
- Label each statement as **confirmed**, **hypothesis** or **unknown**. A cause is confirmed when it explains all the symptoms and removing it removes them.
- Describe contributing conditions, not a person. Ask why the action made sense at the time and why nothing caught it.
- Every follow-up has an owner, a date, and either prevents recurrence or shortens detection or recovery.
