---
name: kubernetes
description: Designing and operating Kubernetes workloads. Deployments, Services, Ingress and Gateway, RBAC, NetworkPolicy, probes, requests and limits, autoscaling, storage and upgrades.
---

# Kubernetes

## Before any command

Show the active context and namespace with `kubectl config current-context`, and pass `--context` and `--namespace` explicitly afterwards. The context can change between commands when another terminal shares the kubeconfig.

If a GitOps controller owns the resource (look for Argo CD or Flux labels and annotations), change Git. A live edit is reverted or causes drift.

## Workload baseline

The required settings are in `references/kubernetes-workload-baseline.md`. The decisions behind them:

- **Requests** decide scheduling and must reflect measured usage. Set a **memory limit** equal to the request for predictable eviction. A **CPU limit** throttles even when the node is idle, so add one only for a reason such as strict multi-tenancy.
- **Readiness** removes a pod from traffic, **liveness** restarts it, **startup** protects slow boots. A liveness probe that checks a database turns a database outage into a restart storm.
- **Graceful shutdown**: endpoint removal and SIGTERM happen concurrently, so the application must keep serving briefly after SIGTERM. Use a short `preStop` sleep and a longer `terminationGracePeriodSeconds`.
- **Availability** needs several replicas, topology spread across zones, and a PodDisruptionBudget. A budget that allows zero disruptions blocks node drains and upgrades.
- **Autoscaling** on CPU is a percentage of the request, so a wrong request makes the HPA wrong. Leave `replicas` out of manifests the HPA controls.

## Access and network

- One ServiceAccount per workload, with `automountServiceAccountToken: false` unless it calls the API.
- Use namespaced Roles. Permission to create pods in a namespace effectively grants every Secret and ServiceAccount in it.
- Start with a default-deny NetworkPolicy and allow DNS explicitly. Policies do nothing unless the CNI enforces them, so verify it.
- Secrets are base64, not encrypted, unless encryption at rest is configured. Prefer an external secret store.

## Storage and upgrades

- Check the StorageClass `reclaimPolicy` before deleting a claim. `Delete` destroys the data.
- Zonal volumes pin a pod to a zone. Use `volumeBindingMode: WaitForFirstConsumer`.
- Upgrade the control plane first, one minor version at a time, then nodes. Check for removed APIs and add-on compatibility before starting.

## Changing a cluster

`kubectl diff` shows the effect, and `--dry-run=server` also runs admission. Both send the manifest to the API server but do not persist it. Apply only after approval, then check `kubectl rollout status` and the error rate, because a completed rollout does not mean a healthy service.

## Troubleshooting

Read in this order: `get`, `describe` with its events, `logs --previous`, then metrics. Events expire after about an hour, so collect them first.

- Restarting pods: `runbooks/kubernetes-pod-crashloop.md`
- Unschedulable pods: `runbooks/kubernetes-pending-pod.md`
- Unhealthy nodes: `runbooks/kubernetes-node-not-ready.md`
