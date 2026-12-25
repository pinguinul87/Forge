---
name: cicd-gitops
description: Delivery pipelines and GitOps. GitHub Actions, validation stages, environments and approvals, artifact promotion, OIDC to cloud, Argo CD, rollout and rollback.
---

# CI/CD and GitOps

## Pipeline shape

- **Pull request**: format, lint, unit tests, scans, and a plan or rendered diff posted for review. Read-only credentials.
- **Main branch**: build one artifact, identified by commit and digest.
- **Promotion**: deploy that same artifact to each environment. Rebuilding per environment means production runs something nobody tested.
- **Production**: a protected environment with required reviewers.

Keep pull request feedback under about ten minutes. Move slow suites after merge instead of letting people learn to ignore them.

## GitHub Actions

- Set `permissions: contents: read` at the top and widen per job.
- Pin third-party actions to a full commit SHA with the version in a comment.
- Authenticate to clouds with OIDC, restricted by repository and environment.
- `pull_request_target` and `workflow_run` execute with secrets. Never check out and run pull request code in them.
- Pass untrusted values such as titles and branch names through `env:`. Interpolating `${{ }}` inside `run:` is shell injection.
- Set `concurrency` for deployments with `cancel-in-progress: false`, so a deployment is never cut off halfway. Set `timeout-minutes` on every job.

## Terraform in pipelines

Save the plan as an artifact, and apply exactly that file after approval. Treat the artifact as sensitive. If the state changed since the plan, apply fails: plan and review again.

## GitOps with Argo CD

- Keep application source and deployment configuration in separate repositories, so an image update does not trigger a build and access can differ.
- CI commits the new digest. The controller pulls it. CI needs no cluster credentials.
- Turn on `prune` and `selfHeal` after watching the diffs for a while. `prune` deletes whatever disappears from Git, including after a mistaken path change.
- Store secrets as references through External Secrets, or encrypted with SOPS.
- Order dependencies with sync waves, and run migrations as a PreSync hook that is safe to run twice.

## Rollback

Roll back by reverting in Git, so history matches reality. Database migrations rarely roll back, so use expand and contract: add the new form, deploy code that handles both, migrate, then remove the old form in a later release.

Choose rolling, canary or blue-green by how quickly a bad release can be detected. A canary without an automatic metric check is only a slow rollout.
