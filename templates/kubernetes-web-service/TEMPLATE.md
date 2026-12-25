---
name: kubernetes-web-service
description: Kubernetes manifests for a stateless web service with a Deployment, Service, disruption budget, autoscaler and network policies, for the restricted Pod Security level.
---

# Web service on Kubernetes

Implements `references/kubernetes-workload-baseline.md`.

## Settle with the user

- Name, namespace, image by digest, and port.
- CPU and memory, measured under load. The numbers in the file are placeholders to start from.
- The paths of the readiness and startup probes. Readiness must not depend on systems that all replicas share, or one failure removes them all.
- Smallest and largest number of replicas. Three survive the loss of a zone while one more is being replaced.
- Who may call the service, and what it may call.

## Use

Copy the files into the repository that deploys them. Replace `web`, the image, and the namespace of the ingress controller. The image must run as a user other than root, and may write only to `/tmp`.

Needs Kubernetes 1.30 or later, for the `sleep` action.

Add one egress rule for each dependency, such as the database: `network-policy.yaml` allows only DNS.

Check it with `kubernetes_reliability`, `security_scan`, and `kubectl apply --dry-run=server`.
