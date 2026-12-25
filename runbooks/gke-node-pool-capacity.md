---
name: gke-node-pool-capacity
description: Diagnose a GKE node pool that cannot scale up because of autoscaler limits, quota, stockout or IP exhaustion.
---

# GKE node pool capacity

## Symptoms

- Pods stay `Pending` while the node pool does not grow, or node creation fails.

## Prerequisites

- The confirmed project, cluster and location, from `gcloud config list`.
- Read access to GKE, Compute quotas and Cloud Logging.

## Read-only checks

1. Rule out scheduling causes with `runbooks/kubernetes-pending-pod.md`.
2. `gcp_inspect` with `container node-pools describe`, and the cluster and location: machine type, locations and autoscaling limits. `minNodeCount` and `maxNodeCount` are per zone, while the `total` variants cover the whole pool.
3. `gcp_logs` with the filter `logName:"cluster-autoscaler-visibility"`: `noScaleUp` in particular, which state the reason.
4. `gcp_inspect` with `compute regions describe`: compare quota usage with limits for CPUs, addresses, disks and GPUs.
5. Failed operations: `gcp_inspect` with `container operations list`, and the location.

## Diagnosis

| Evidence | Cause |
|---|---|
| Current size equals the maximum | Autoscaler limit |
| `QUOTA_EXCEEDED` | Project quota in that region |
| `ZONE_RESOURCE_POOL_EXHAUSTED` | Google has no capacity for that machine type in the zone |
| `IP_SPACE_EXHAUSTED` | Pod or node range is full. By default each node reserves a /24 for pods. |
| `noScaleUp` because the pod does not fit | The pod is larger than any node, or its constraints cannot be met |

## Remediation

With approval, matching the cause: raise the limit through code, request quota, add zones or an alternative machine type, or add a secondary pod range. Quota requests can take days, so start them early.

## Risks

- Higher limits raise cost. State the new maximum monthly cost.
- Lower pods-per-node settings apply only to new node pools.
- Spot capacity can be reclaimed at any time, so it does not suit critical workloads on its own.

## Rollback

Restore the previous limits. Drain nodes before removing a pool.

## Verification

- New nodes join and the pending pods run.
- There is headroom for losing one zone, and an alert on quota use before it fills.
