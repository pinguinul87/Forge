---
name: ci-pipeline-failure
description: Diagnose a failing or flaky CI/CD pipeline in GitHub Actions or a similar system, including runner, permission, cache and dependency problems.
---

# CI/CD pipeline fails

## Symptoms

- A job fails, hangs, or passes only on the second run.
- A pipeline fails on a change that has nothing to do with it.

## Prerequisites

- The link to the failed run and the last successful one. Read access to the workflow files.

## Read-only checks

1. The **first** error in the log: `gh run view <id> --log-failed`. Later errors are often consequences.
2. Does the default branch fail as well? Then the change is not the cause.
3. Differences between the good and the bad run: commit, workflow file, runner image, tool versions, and dependencies without a lock.
4. The event and branch that started the run. Forks get no secrets, and only read permission.
5. Run the same command locally, with the same versions.

## Diagnosis

| Error | Cause |
|---|---|
| `Resource not accessible by integration` | A missing entry under `permissions` |
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | The OIDC `sub` does not match: branch, environment or repository |
| Secret is empty | Fork, wrong environment, or a misspelt name |
| Exit code 137, or `lost communication with the server` | The runner is out of memory or disk |
| Works again without cache | Cache key does not include the lock file |
| 429 or timeouts from a registry | Rate limit. Sign in, or use a mirror. |
| Fails at random in tests | Order, time, ports or shared data between tests |
| Fails since a date, without a commit | An unpinned action, image or dependency changed |

## Remediation

- Fix the cause in the workflow or code, and test it on a branch.
- For a flaky test, open an issue with evidence. Quarantine it only with an owner and a date.
- To unblock production, propose a revert of the change that broke the pipeline.

## Risks

- Running again until it passes hides a real race.
- Broader permissions, long-lived keys or `pull_request_target` turn a build problem into a security problem.
- Debug logging can print secrets.
- Running a deployment job again can apply an old plan or version. Check what it would deploy.

## Rollback

Revert the workflow change. Clear the cache under a new key instead of deleting it.

## Verification

- The pipeline passes on the branch and on the default branch, without a repeat.
- Versions that changed unnoticed are pinned.
