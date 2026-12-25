---
name: dockerfile-python
description: Dockerfile for a Python service with a build stage, dependencies locked by hash, a base image pinned by digest and an unprivileged user.
---

# Container image for a Python service

## Settle with the user

- Python version, and the start command. The file uses `python -m app` on port 8080.
- How the dependencies are locked. The file expects `requirements.lock` with hashes, from `uv pip compile --generate-hashes` or `pip-compile --generate-hashes`.
- Who updates the digest of the base image. Without a bot such as Renovate or Dependabot, security fixes never arrive.

## Use

Copy both files next to the code in `src/app`. Look up the current digest of the base image, and replace both places.

The user ID matches `templates/kubernetes-web-service/TEMPLATE.md`. Health is checked by the platform, so there is no `HEALTHCHECK`.

Check it with `docker_validate`, first without and then with `build`, which needs the user's approval.
