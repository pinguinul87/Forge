---
name: kubernetes-workload-baseline
description: Proposed minimum settings for a production Kubernetes workload, covering security context, resources, probes, availability, networking and images.
---

# Kubernetes workload baseline

Status: proposed default. Sizes and replica numbers have no defaults here: measure or agree them.

- Image by digest, from an approved registry.
- Requests for CPU and memory, and a memory limit.
- Readiness probe always. Startup probe for slow boots. Liveness probe only if a restart really fixes the failure, and with no external dependencies.
- Restricted Pod Security Standard.
- Dedicated ServiceAccount, with its token mounted only when the workload calls the API.
- For more than one replica: topology spread and a PodDisruptionBudget that permits at least one disruption.
- Default-deny NetworkPolicy with explicit allows, including DNS.
- Standard `app.kubernetes.io/*` labels.

Manifests that follow it: `templates/kubernetes-web-service/TEMPLATE.md`.

Check it with `kubectl apply --dry-run=server` in a namespace that enforces the `restricted` level.
