---
name: docker-image-build-failure
description: Diagnose a Docker image build that fails, covering cache, network, platform, disk space and build context problems.
---

# Docker image build failure

## Symptoms

- `docker build` exits with an error, locally or in CI, or works in only one of them.

## Prerequisites

- The full output, from `docker build --progress=plain`.
- The Dockerfile and `.dockerignore` at the failing commit.

## Read-only checks

1. Find the **first** error. Later ones are usually consequences.
2. `docker version`, `docker buildx ls`, and the target platform.
3. `docker system df` for disk space.
4. What changed: Dockerfile, lockfile, base image tag, or the builder itself.

## Diagnosis

| Error | Likely cause |
|---|---|
| `COPY failed` or `not found` in the build context | Path outside the context, or excluded by `.dockerignore`. Linux is case-sensitive. |
| `exec format error` | Base image or binary for another architecture |
| `no space left on device` | Disk or inodes full |
| Exit 137 in a `RUN` step | Out of memory in the builder |
| 404 from `apt-get install` | Cached, stale `apt-get update` layer |
| `x509: certificate signed by unknown authority` | Company proxy whose CA is missing from the image |
| `toomanyrequests` | Registry rate limit. Authenticate or use a mirror. |
| `unauthorized` or `denied` | Registry login expired, or a wrong repository name |
| Works locally, fails in CI | Local cache, uncommitted files, or architecture |

Confirm a cache problem with one `--no-cache` build.

## Remediation

Fix the Dockerfile: merge `apt-get update` with `install`, pin versions, set `--platform`, correct `.dockerignore`, or add the CA certificate. Reclaim space with `docker builder prune` after approval.

## Risks

- `docker system prune --volumes` deletes data in unused volumes.
- Turning off TLS verification to get past a certificate error exposes the build to tampering.
- Verbose output can contain build arguments and tokens.

## Rollback

Revert the Dockerfile or lockfile change, and deploy the last good digest.

## Verification

- The build passes twice: once with `--no-cache`, once with the cache.
- The image starts, answers its health check, and passes the scan.
