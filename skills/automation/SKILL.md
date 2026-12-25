---
name: automation
description: Robust Bash and Python automation, CLI and API integration. Retries, timeouts, pagination, structured output, locking, safe reruns and tests.
---

# Automation

## Choosing the tool

Use the declarative tool first: Terraform, Ansible or a Kubernetes manifest. Use Bash to glue commands together. Move to Python when there is parsing, branching, retries, or anything worth a unit test.

## Every script

- Safe to run twice, and safe to run again after stopping halfway. Check the state, then act.
- A `--dry-run` for anything that changes state. Make it the default when the change is destructive.
- Takes the environment as a required argument, never a default.
- Data on stdout, messages on stderr, a meaningful exit code. Offer `--json` if another program will read it.
- Secrets come from the environment or a secret store. Command-line arguments are visible in the process list and shell history.

## Bash

```bash
#!/usr/bin/env bash
set -euo pipefail
```

- `set -e` is ignored inside `if`, `&&`, `||` and in functions called from them. Check critical commands explicitly.
- `local x=$(cmd)` hides the failure of `cmd`. Declare, then assign.
- Quote every expansion. Build commands as arrays: `args=(--name "$name"); cmd "${args[@]}"`.
- Protect deletions: `rm -rf -- "${dir:?}/cache"`.
- Clean up with `trap cleanup EXIT` and create temporary files with `mktemp`.
- macOS ships Bash 3.2 and BSD versions of `sed`, `date` and `readlink`. Test on both platforms, or require GNU tools explicitly.
- Run ShellCheck.

## Python

- Call programs with an argument list, a `timeout` and `check=True`. Avoid `shell=True`.
- Set a timeout on every HTTP request. Several popular libraries wait forever by default.
- Pin dependencies with a lockfile.

## Calling APIs

- Retry on timeouts, 429 and 5xx, with exponential backoff, jitter and a limit. Honour `Retry-After`. Other 4xx responses will not improve with repetition.
- A timed-out write may have succeeded. Use an idempotency key, or read the state before trying again.
- Follow pagination to the end, and handle partial failure in batch calls, which often return 200 with errors inside.
- Prevent overlapping scheduled runs with a lock.

## Tests

Separate decisions from side effects, so that decisions can be tested without a cloud account. Test failure paths: a timeout, an empty result, a second run, an interrupted run.
