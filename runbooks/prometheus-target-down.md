---
name: prometheus-target-down
description: Diagnose a Prometheus target that is down or missing, covering scrape errors, service discovery, network policy and TLS.
---

# Prometheus target down

## Symptoms

- `up == 0`, a `TargetDown` alert, or metrics that stopped arriving.

## Prerequisites

- Read access to the Prometheus UI or API, and to the target's configuration.

## Read-only checks

1. `prometheus_inspect` with `targets`, the Targets page or `/api/v1/targets`: state, last error and last scrape. **Down** and **missing** are different problems.
2. Is the application itself healthy? If not, treat this as a service incident.
3. Request the metrics URL from the same network position as Prometheus.
4. For a missing target, check the Service Discovery page for dropped targets and their labels.
5. With the Prometheus Operator, compare the `ServiceMonitor` labels with the selectors of the `Prometheus` object, and the port **name** with the Service.

## Diagnosis

| Last error or state | Likely cause |
|---|---|
| `connection refused` | Wrong port, or the process listens only on localhost |
| `context deadline exceeded` | Slow endpoint, network policy or firewall |
| `401` or `403` | Missing or expired credentials |
| `x509` errors | Expired certificate, unknown CA or wrong server name |
| `404` | Wrong metrics path |
| `sample limit exceeded` | Cardinality growth in the target |
| Missing, listed as dropped | Relabelling removed it |
| Missing entirely | Selector, namespace selector or discovery permissions |

## Remediation

With approval, fix the cause in code: port, network policy, labels, credentials or certificate. For high cardinality, fix the label at its source.

## Risks

- Raising a sample limit without finding the cause can exhaust Prometheus memory.
- Opening a network policy too widely exposes internal metrics.

## Rollback

Revert the monitor, scrape configuration or policy change.

## Verification

- `up == 1` for several scrape intervals, and a known metric has fresh samples.
- Alerts that depend on the target evaluate again. The gap in the data is recorded.
