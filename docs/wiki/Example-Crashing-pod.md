A release goes out, and one pod keeps restarting. This is what Forge found, what it proposed, and what it refused to claim.

Everything below comes from a real run on 25 December 2026: Claude Code 2.1.358 with Claude Sonnet 5.6, and a local [kind](https://kind.sigs.k8s.io) cluster. Quotes are shortened where you see […]. You can [repeat it](#repeat-it).

## The question

```text
NAME                        READY   STATUS             RESTARTS      AGE
checkout-7486d8b6d7-7nrgw   0/1     CrashLoopBackOff   2 (13s ago)   25s
checkout-796cd85c4b-tr56x   1/1     Running            0             30s
checkout-796cd85c4b-x4qw8   1/1     Running            0             30s
```

> Use Forge. Since the last release, a checkout pod in the shop namespace keeps restarting. The cluster is kind-forge-demo, and the manifests are in this folder. What is wrong, and are customers affected? Don't change anything.

## What it did

It took 43 seconds. Every step only read something:

1. Read two runbooks: [first response to an incident](https://github.com/pinguinul87/Forge/blob/main/runbooks/incident-first-response.md) and [pod in CrashLoopBackOff](https://github.com/pinguinul87/Forge/blob/main/runbooks/kubernetes-pod-crashloop.md).
2. Listed the configured clusters, to be sure that it looks at the right one.
3. Read the pods and events, and then the log of the container **that crashed**. The log of its replacement can look innocent.
4. Compared the live ConfigMap with the manifest in the folder.
5. Checked the old pods, and looked for traffic and metrics.

## What it answered

> **The new release can't start because it expects `DATABASE_URL`, but the ConfigMap now provides only `DB_URL`.** The two old 4.1.0 pods are still Ready, so I found no sign that customers are affected. They have no safety net, though: **if either one restarts, it will probably fail the same way.**
>
> […]
>
> **Old pods:** they use the same ConfigMap and also require `DATABASE_URL`. They keep the value they read when they started. A container restart, eviction or replacement would read the new ConfigMap and fail. If both go, checkout is down.
>
> **Rollback won't help:** `kubectl rollout undo` restores the pod template but not the ConfigMap, so 4.1.0 pods would crash too.

## Was it right about the rollback?

A rollback is the first thing most of us would try, so we tried it. It **looked** like a success: the crashing pod disappeared, and the two old pods kept running.

Then we deleted one of the old pods, as a node upgrade would:

```text
NAME                        READY   STATUS             RESTARTS     AGE
checkout-796cd85c4b-l8gdb   0/1     CrashLoopBackOff   3 (4s ago)   43s
checkout-796cd85c4b-x4qw8   1/1     Running            0            2m18s

[pod/checkout-796cd85c4b-l8gdb/app] sh: DATABASE_URL: is not set
```

The same error, now in the old version. The rollback would have hidden the problem until the next node upgrade.

## The fix

Forge proposed to add the old name back and keep the new one:

```diff
 data:
+  DATABASE_URL: postgres://db.shop.svc:5432/checkout
   DB_URL: postgres://db.shop.svc:5432/checkout
```

We ran `kubectl apply` ourselves. The rollout finished without another step.

## Is it over?

In a **new session**, we asked:

> Use Forge. I added DATABASE_URL back to the checkout ConfigMap and ran kubectl apply myself. Is the incident over?

Forge searched its history for the earlier investigation, checked the cluster again, and answered:

> **The crash loop is over, but I can't confirm that checkout works for customers.**
>
> […]
>
> - **Database connection:** the startup script only checks that `DATABASE_URL` is set. The readiness probe fetches a static file. Ready pods therefore don't show that the database is reachable or the address is right.
> - **Longer-term stability:** I only watched for under a minute. […]
>
> **Commit `k8s/checkout.yaml`.** Your copy has the fix, but git showed it as uncommitted when this session started. A deploy from the last commit could bring the crash back.

This is the behaviour Forge is built for: say what is confirmed, say what is not, and name the check that would settle it. With [Prometheus connected](https://github.com/pinguinul87/Forge#connect-clouds-prometheus-and-splunk) it could also have looked at the error rate.

## The next time

The same incident became [a runbook of our own](Write-your-own-runbook). In a later session it answered in ten seconds, and stopped somebody who was about to roll back.

## Repeat it

You need Docker, [kind](https://kind.sigs.k8s.io/docs/user/quick-start/#installation), `kubectl`, and a [folder that Forge may work in](Getting-started#2-make-a-project).

<details>
<summary>Files and commands</summary>

Save this as `k8s/checkout.yaml` in the folder:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: checkout
  namespace: shop
data:
  DATABASE_URL: postgres://db.shop.svc:5432/checkout
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: checkout
  namespace: shop
  annotations:
    kubernetes.io/change-cause: "Release 4.1.0"
spec:
  replicas: 2
  selector:
    matchLabels: { app: checkout }
  template:
    metadata:
      labels: { app: checkout, version: "4.1.0" }
    spec:
      containers:
        - name: app
          image: busybox:1.37
          command: [sh, -c]
          args:
            - |
              echo "checkout starting"
              : "${DATABASE_URL:?is not set}"
              mkdir -p /tmp/www && echo ok > /tmp/www/healthz
              exec httpd -f -p 8080 -h /tmp/www
          envFrom:
            - configMapRef: { name: checkout }
          readinessProbe:
            httpGet: { path: /healthz, port: 8080 }
          resources:
            requests: { cpu: 10m, memory: 16Mi }
            limits: { memory: 32Mi }
```

Release the version that works:

```bash
git init
git add k8s && git commit -m "Release checkout 4.1.0"
kind create cluster --name forge-demo
kubectl create namespace shop
kubectl apply -f k8s/checkout.yaml
kubectl -n shop rollout status deployment/checkout
```

In the file, rename `DATABASE_URL` to `DB_URL` **in the ConfigMap only**, and change both `4.1.0` to `4.2.0`. Then release the version that does not:

```bash
git commit -am "Release checkout 4.2.0, use shorter names in the ConfigMap"
kubectl apply -f k8s/checkout.yaml
```

Now ask the question from the top of this page. When you are done, remove the cluster with `kind delete cluster --name forge-demo`.

</details>
