---
name: observability
description: Metrics, logs and traces with OpenTelemetry, Prometheus and Splunk. Instrumentation, PromQL and SPL queries, alerting, dashboards, cardinality and telemetry for AI workloads.
---

# Observability

Reviewing or designing the observability of a service: `references/observability-baseline.md`.

## What to instrument

- Services: rate, errors and duration. Resources: utilisation, saturation and errors. Queues: depth and age of the oldest message.
- Logs: structured, one event per line, with trace ID, service, version and environment. No secrets or personal data.
- Traces: propagate W3C trace context across every hop, including queues. A single service that drops the header breaks the trace.
- Emit deployment events as annotations. "What changed" is the first question in most incidents.

## Prometheus

- Every unique label combination is a series. User IDs, raw URLs and error messages as labels will exhaust memory.
- Apply `rate()` before `sum()`. The other order hides counter resets.
- Use a rate window of at least four scrape intervals.
- Aggregate histograms before the quantile: `histogram_quantile(0.99, sum by (le) (rate(x_bucket[5m])))`. Averaging percentiles across instances has no meaning.
- An alert on a missing series never fires, because there is no data to compare. Add `absent()` or an `up == 0` rule.

Targets not scraped: `runbooks/prometheus-target-down.md`.

## Splunk

- Always bound the time range and name the index. Filter before the first pipe.
- Prefer `stats` to `transaction` and `join`, which are slow and truncate silently at their limits.
- Use `tstats` on indexed fields or accelerated data models for large ranges.
- Event time and index time can differ. Check `_indextime` when data seems missing.

Empty or slow searches: `runbooks/splunk-search-troubleshooting.md`.

## OpenTelemetry Collector

- Run an agent per node for collection, and a gateway for sampling, redaction and export.
- Start from `templates/opentelemetry-collector/TEMPLATE.md`.
- Put `memory_limiter` first. Batch in the exporter, with `sending_queue.batch`: the `batch` processor is deprecated.
- Tail sampling needs every span of a trace on the same collector, so load-balance by trace ID in front of it.
- Confirm with the user before adding a collector, since it consumes resources and adds an operational dependency.

## Alerts

Page a person only for symptoms users feel that need action now. Every page links to a runbook and names an owner. If the usual response is to ignore it, remove it. Use `for` to absorb noise, and test rules with `promtool test rules`.

## Dashboards

One per question. Put user-facing symptoms at the top, then dependencies, then resources. Show units, thresholds and deployments.

## AI workloads

Track time to first token, tokens per second, queue time, tokens in and out, cost per request, GPU memory and utilisation, batch size, and refusal, error and fallback rates. GPU utilisation of 100% only means a kernel was running, not that the GPU is efficiently used. Prompts and completions can contain personal data, so log metadata by default and content only by explicit decision.

## Investigating

Follow `runbooks/incident-investigation.md` when something is failing now. Query with `prometheus_query` and `splunk_search`.

Bound the time range, compare with a healthy period, and segment by version, zone and endpoint until the difference appears. Report the query and range with each finding, so someone else can repeat it. Loki, Tempo and Alertmanager have no tool here: give the user the LogQL, TraceQL or `amtool` query to run, and record what they report. No results may mean no problem, or a broken pipeline: check that data arrives at all.
