---
name: observability-baseline
description: Proposed minimum telemetry for a production service, covering metrics, logs, traces, alerts, SLOs and dashboards, with example Prometheus rules. A checklist for recommendations and reviews.
---

# Observability baseline

Status: proposed default. Objectives, thresholds, retention and owners have no defaults here on purpose: ask for them.

Review a service by answering each line with evidence: a metric name from `prometheus_inspect`, a log search, or a file in the repository. Report what is missing as a recommendation, ordered by what would have shortened the last incident.

## Every service

- Request counter by route template, method and status. Latency histogram with buckets around the objective.
- Version, environment and instance on every metric. No user IDs, raw URLs or error text as labels.
- Structured logs with time, level, service, version and trace ID. No secrets or personal data.
- Trace context passed to every call and queue message.
- Deployments recorded as events.

## Every dependency and resource

- For each call to a database, queue or external service: rate, errors, duration, and timeouts separately.
- Pools and queues: size, use, waiting, and age of the oldest message.
- CPU throttling, memory against its limit, disk use with a forecast, and restarts.
- Certificates and credentials: days until expiry.

## Every alert

- Pages only for what users feel, as a burn rate of the objective. Everything else is a ticket.
- An owner, a runbook link, and a tested expression.
- One alert for missing data, because a silent target cannot fire the others.

```yaml
groups:
  - name: <service>-availability
    rules:
      - record: service:errors:ratio_rate5m
        expr: |
          sum(rate(http_requests_total{job="<service>", code=~"5.."}[5m]))
            / sum(rate(http_requests_total{job="<service>"}[5m]))
      - record: service:errors:ratio_rate1h
        expr: |
          sum(rate(http_requests_total{job="<service>", code=~"5.."}[1h]))
            / sum(rate(http_requests_total{job="<service>"}[1h]))
      - alert: ErrorBudgetBurningFast
        # 14.4 times the budget of a 30-day objective. Replace 0.001 with 1 - <objective>.
        expr: service:errors:ratio_rate1h > 14.4 * 0.001 and service:errors:ratio_rate5m > 14.4 * 0.001
        labels: {severity: page}
        annotations: {runbook: <link>}
      - alert: ServiceNotScraped
        expr: absent(up{job="<service>"} == 1)
        for: 5m
        labels: {severity: page}
        annotations: {runbook: runbooks/prometheus-target-down.md}
```

Check the rules with `promtool check rules`, and their behaviour with `promtool test rules`.

## Every team

- One dashboard per service that starts with the objective and the remaining budget.
- Retention that covers the objective's window. `error_budget` says when it does not.
- Read-only access for investigation, separate from the accounts that write.
