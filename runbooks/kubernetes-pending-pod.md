---
name: kubernetes-pending-pod
description: Diagnose a Kubernetes pod stuck in Pending because it is unschedulable, lacks resources, or waits for a volume.
---

# Pod stuck in Pending

## Symptoms

- A pod stays `Pending`, with a `FailedScheduling` event or none at all.

## Prerequisites

- The confirmed context and namespace. Read access to nodes, events, quotas and volume claims.

## Read-only checks

1. `kubectl describe pod <pod>`: the scheduler lists how many nodes failed each condition. Read all of them, not only the first.
2. `kubectl describe node <node>`: compare `Allocated resources` with `Allocatable`. The scheduler counts requests, so `kubectl top` is the wrong tool here.
3. `kubectl get pvc`, and `kubectl describe pvc <name>` if one is not `Bound`.
4. `kubectl describe resourcequota,limitrange -n <namespace>`.
5. Autoscaler events or status, if the cluster has one.

## Diagnosis

| Event text | Cause |
|---|---|
| `Insufficient cpu` or `memory` | Requests exceed free capacity on every node |
| `untolerated taint` | Missing toleration, or the nodes are unhealthy |
| `didn't match Pod's node affinity/selector` | Label missing or misspelt |
| `volume node affinity conflict` | The volume is in a zone without a suitable node |
| `unbound immediate PersistentVolumeClaims` | No matching StorageClass, or the provisioner fails |
| `Too many pods` | Pod limit per node reached, often from the CNI's address limit |
| Pod missing and the ReplicaSet shows `exceeded quota` | Namespace quota. The pod was never created. |
| No events at all | Scheduler not running, or an unknown `schedulerName` |

If the autoscaler does not react, check its maximum size, cloud quota, and whether any node type could ever fit the pod.

## Remediation

With approval: correct the requests to measured usage, fix labels or tolerations, raise the node pool maximum or quota, or repair storage provisioning.

## Risks

- Lowering requests below real usage moves the problem to evictions and memory kills.
- Adding a toleration can place the pod on nodes reserved for something else.
- Deleting a claim to recreate it can destroy data.

## Rollback

Revert the manifest or node pool change.

## Verification

- The pod is `Running` and `Ready`, on a node of the intended type and zone.
- No other pod became `Pending` as a result.
