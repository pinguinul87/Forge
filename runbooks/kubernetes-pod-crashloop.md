---
name: kubernetes-pod-crashloop
description: Diagnose a Kubernetes pod in CrashLoopBackOff or restarting repeatedly, including OOMKilled and failing probes.
---

# Pod in CrashLoopBackOff

## Symptoms

- Status `CrashLoopBackOff` or `Error`, or a rising restart count.

## Prerequisites

- The confirmed context and namespace.
- Read access to pods, logs and events.

## Read-only checks

1. `kubectl get pod <pod> -o wide`: restarts, age and node.
2. `kubectl describe pod <pod>`: events, and `Last State` with its reason and exit code.
3. `kubectl logs <pod> -c <container> --previous`: output of the crashed container. Without `--previous` you may read the new one.
4. `kubectl rollout history deployment/<name>`, and compare the start of the failures with the last change.
5. Are all replicas failing, or only those on one node?

## Diagnosis

| Evidence | Likely cause |
|---|---|
| Exit 137 and `OOMKilled` | Memory limit reached |
| Exit 137 without `OOMKilled` | Killed after failing liveness, or not stopping in time. Check events. |
| Exit 143 | Asked to stop with SIGTERM, often by a liveness failure |
| Exit 1 or 2 with a stack trace | Application or configuration error |
| Exit 126 or 127 | Command not executable or not found |
| `exec format error` | Image built for another CPU architecture |
| Exit 0, repeating | The process finishes. It should be a Job, or run in the foreground. |
| `Liveness probe failed` | Wrong probe, or the application is too slow |
| `CreateContainerConfigError` | Missing ConfigMap, Secret or key. The container never started. |

State the cause as confirmed only when the logs or exit reason show it. Otherwise call it a hypothesis and name the check that would settle it.

## Remediation

Change the source manifest, with approval:

- Recent change responsible: roll back first, investigate afterwards.
- Out of memory: compare usage over time. Raise the limit if the need is real, fix the leak if it keeps growing.
- Slow start: add a startup probe instead of a longer liveness delay.
- Missing configuration: create the object, then restart the rollout.

## Risks

- Deleting the pod discards the previous logs and the evidence.
- Raising memory on a leaking application only delays the crash, and can pressure the node.

## Rollback

`kubectl rollout undo deployment/<name>`, or revert the commit when GitOps manages it.

## Verification

- `kubectl rollout status` completes, and the restart count stays flat for longer than the earlier time to failure.
- The service's error rate is back to normal.
