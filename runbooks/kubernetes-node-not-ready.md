---
name: kubernetes-node-not-ready
description: Diagnose a Kubernetes node in NotReady or Unknown state, and recover its workloads safely.
---

# Node NotReady

## Symptoms

- `kubectl get nodes` shows `NotReady`. Pods on it become `Terminating` or `Unknown`, by default about five minutes later.

## Prerequisites

- The confirmed context. Read access to nodes and to the cloud console or CLI for the instance.

## Read-only checks

1. How many nodes are affected, and what they share: zone, node pool, version, age.
2. `kubectl describe node <node>`: conditions, their last transition, and events.
3. Instance state and system log from the cloud provider.
4. With approved node access: `systemctl status kubelet containerd`, `journalctl -u kubelet --since -30m`, `df -h`, `df -i`, `free -m`.
5. CNI and `kube-proxy` pods on that node.

## Diagnosis

| Evidence | Likely cause |
|---|---|
| Every condition `Unknown` | Kubelet stopped reporting: node down, network, or kubelet crash |
| `DiskPressure`, `MemoryPressure`, `PIDPressure` | Resource exhaustion |
| `container runtime is down` or PLEG errors | Container runtime overloaded or failed |
| `cni plugin not initialized` | Network add-on failed |
| Certificate errors in the kubelet log | Expired certificate or clock skew |
| Many nodes at once | Control plane, network or a bad rollout. Do not replace nodes yet. |

## Remediation

With approval, for one node:

1. `kubectl cordon <node>`.
2. `kubectl drain <node> --ignore-daemonsets`. If it refuses because of `emptyDir` data or a disruption budget, find out what would be lost before adding flags.
3. Replace the node through its node pool. Save its logs first.

## Risks

- Draining removes capacity: confirm the remaining nodes can hold the pods.
- An unreachable node may still be running its pods. Force-deleting a StatefulSet pod can start a second writer and corrupt data. Confirm the instance is stopped first.

## Rollback

`kubectl uncordon <node>` if the node recovers and the cause is understood.

## Verification

- The expected number of nodes is `Ready`, and no pods are `Pending`.
- Volumes attached to the new node, and the cause is recorded, not only the replacement.
