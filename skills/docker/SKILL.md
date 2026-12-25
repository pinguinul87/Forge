---
name: docker
description: Building and running container images. Dockerfiles, multi-stage builds, small and non-root images, registries, build cache, build secrets and image scanning.
---

# Docker

## Dockerfile

- Use multi-stage builds: compile with the full toolchain, then copy only the artifact into a minimal runtime image.
- Pin the base image by tag and digest, `image:1.2@sha256:...`, and let a bot update it. A tag alone can change under you.
- Choose the runtime base by need. Distroless and `-slim` suit most services. Alpine uses musl, which breaks or slows some prebuilt binaries, notably Python wheels.
- Order layers from least to most frequently changed: copy the dependency manifest and install before copying source.
- Run `apt-get update` and `install` in one `RUN`, with `--no-install-recommends`, and remove the package lists in the same layer.
- Set a numeric `USER`, for example `USER 10001`. Kubernetes `runAsNonRoot` cannot verify a user name.
- Use the exec form, `ENTRYPOINT ["app"]`. The shell form makes `sh` process 1 and swallows SIGTERM, so every stop becomes a kill.
- Keep a `.dockerignore` with `.git`, `.env`, state files and local dependencies.

## Secrets

`ARG`, `ENV` and files deleted in a later layer all remain readable in the image. Use `RUN --mount=type=secret` at build time, and the orchestrator's secret mechanism at run time. If a secret was ever in a pushed layer, rotate it.

## Tags and registries

- Tag with the Git commit and deploy by digest. `latest` cannot be rolled back or audited.
- Enable immutable tags and a retention policy that keeps every digest still deployed.
- Build for the target architecture. An image built on Apple Silicon fails on amd64 nodes with `exec format error`, so set `--platform`.

## Running

Default to a read-only root filesystem, dropped capabilities and `no-new-privileges`. `--privileged` or mounting the Docker socket gives root on the host: require an explicit reason and approval.

## Checks

1. Hadolint on the Dockerfile.
2. Build with `--pull`, without pushing. A build runs arbitrary code from the Dockerfile, so build only trusted workspaces.
3. Scan the image with Trivy. Triage by whether a fix exists and the code is reachable, and record accepted findings with an expiry date.
4. Run the container as its real user, then confirm it answers its health check and exits promptly on `docker stop`.

Build failures: `runbooks/docker-image-build-failure.md`.
