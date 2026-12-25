---
name: opentelemetry-collector
description: OpenTelemetry Collector gateway configuration that receives OTLP and sends metrics to Prometheus, logs to Splunk and traces to an OTLP backend, with redaction and memory limits.
---

# OpenTelemetry Collector gateway

## Settle with the user

- Whether a collector is wanted at all. It uses resources and is one more system to run. With one backend, the SDKs can often export to it directly.
- Which backends exist. Remove the pipeline and the exporter of any that does not: without its variables the collector does not start.
- Which attributes may leave the service. The list in `redaction` is a start, and catches patterns, not personal data.
- Memory of the container. `memory_limiter` works with a percentage of it, so the container needs a limit.
- What may be lost on a restart: the queues are in memory. Keeping them needs the `file_storage` extension and a volume.

## Use

Run the `contrib` distribution, pinned by version and digest: the core one has neither `redaction` nor `splunk_hec`. Written for 0.167. Component names change between versions, so check before each upgrade:

`otelcol-contrib validate --config config.yaml`

- Set the variables of the exporters. The Splunk token comes from a secret store. Endpoints use `https` outside the cluster.
- For Prometheus, the endpoint is `https://<host>/api/v1/otlp`, with `--web.enable-otlp-receiver`. It has no authentication of its own.
- The receivers listen on every address without authentication. Limit who reaches ports 4317 and 4318 with a network policy, or add `tls` and an authenticator.
- Ports 8888 (metrics) and 13133 (health) are for the platform only. Run two replicas or more, unless tail sampling is added, which needs all spans of a trace in one place.

Check the result by sending one known record, and finding it in the backend with `prometheus_query` or `splunk_search`.
