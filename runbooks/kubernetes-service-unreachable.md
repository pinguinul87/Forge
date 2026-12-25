---
name: kubernetes-service-unreachable
description: Diagnose 502, 503 and 504 errors, timeouts or refused connections between an ingress or load balancer, a Kubernetes Service and its pods.
---

# Service unreachable, or ingress returns 5xx

## Symptoms

- The ingress or load balancer answers 502, 503 or 504, or clients time out.
- The pods look healthy.

## Prerequisites

- The failing URL, the first time it failed, and whether all requests fail or only some.
- The confirmed context and namespace.

## Read-only checks

Walk from the pod outwards and stop at the first broken link.

1. Pods: running **and** ready, with recent restarts noted.
2. Endpoints: `get` `endpointslices` with the selector `kubernetes.io/service-name=<service>`. Empty means that the Service matches no ready pod.
3. Service: its `selector` against the pod labels, and `targetPort` against the port that the container listens on.
4. NetworkPolicies in the namespace: do they allow the ingress controller and DNS?
5. Ingress or Gateway: `describe` it, and check class, host, path, service name, port and TLS secret name.
6. Controller logs for the failing host, over the failing minutes.
7. Cloud load balancer: target health and its reason, with `aws_inspect` and `elbv2 describe-target-health`.

## Diagnosis

| Answer | Usual cause |
|---|---|
| 503 at once | No endpoints: selector mismatch, or no pod is ready |
| 502 | The pod closed the connection: wrong port or protocol, a crash, or a keep-alive shorter than the proxy's |
| 504 or timeout | The application is slow, or a NetworkPolicy or security group drops the traffic |
| 404 from the controller | Host, path or ingress class does not match |
| 502 only during releases | Pods stop before the load balancer removes them |
| One zone or node only | Node networking, CNI, or a target group without targets in that zone |

## Remediation

With approval: correct the selector, port, policy or probe in the manifests. For errors during releases, add a `preStop` delay longer than the deregistration, and handle `SIGTERM`.

## Risks

- Changing a Service selector moves all traffic at once.
- Removing a NetworkPolicy to test opens the whole namespace. Add one narrow rule instead.
- Longer proxy timeouts hide a slow application and hold more connections.

## Rollback

Revert the manifest. Keep the previous Service and Ingress YAML before the change.

## Verification

- The failing URL answers from outside the cluster, several times in a row.
- The endpoints list all ready pods, and the 5xx rate is back to its earlier level.
