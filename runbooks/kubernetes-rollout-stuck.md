---
name: kubernetes-rollout-stuck
description: Diagnose a Kubernetes Deployment, StatefulSet or DaemonSet rollout that does not finish, with ProgressDeadlineExceeded or new pods that never become ready.
---

# Rollout does not finish

## Symptoms

- `kubectl rollout status` waits, or the Deployment reports `ProgressDeadlineExceeded`.
- Old and new pods run side by side for longer than usual.

## Prerequisites

- The confirmed context, namespace and workload. What was released, and when.

## Read-only checks

1. `kubernetes_inspect` with `rollout_status`, then `describe` on the workload: read its conditions and events.
2. List the pods with the workload's selector. Compare how many are new, ready and terminating.
3. `describe` one new pod. Its state decides the row below.
4. `get` the PodDisruptionBudgets, quotas and the workload's `strategy`.
5. For a StatefulSet, look at the highest ordinal that is not ready. The ones below it wait for it.

## Diagnosis

| New pod | Cause |
|---|---|
| None is created | Quota, an admission webhook, or `paused: true`. The ReplicaSet's events say which. |
| `Pending` | `runbooks/kubernetes-pending-pod.md` |
| `ImagePullBackOff` | Wrong tag or digest, or no access to the registry |
| `CrashLoopBackOff` | `runbooks/kubernetes-pod-crashloop.md` |
| `Running`, not ready | The readiness probe fails: wrong path or port, slow start, or a missing dependency |
| Ready, old pods stay `Terminating` | Long grace period, a finalizer, or a node that is not ready |
| `maxSurge: 0` and `maxUnavailable` rounds to 0 | The strategy allows no step |

## Remediation

- Users affected: propose `kubectl rollout undo <kind>/<name>`, or the revert in Git if a controller such as Argo CD manages the workload. It would undo a manual change.
- Users not affected: old pods still serve. Fix the cause and release again.

Both need approval.

## Risks

- `rollout undo` restores the pod template only. ConfigMaps, Secrets and database migrations stay as they are.
- A StatefulSet can stay stuck after an undo, until the broken pod is deleted.
- Deleting old pods to hurry the rollout removes the capacity that still works.

## Rollback

`kubectl rollout undo` with `--to-revision` for the revision noted before the change.

## Verification

- `rollout_status` reports success, and all pods run the intended image digest.
- The error rate and latency of the service match the period before the release.
