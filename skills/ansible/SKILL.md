---
name: ansible
description: Configuration management with Ansible. Inventories, roles, playbooks, handlers, idempotency, variables, Vault and secrets, check mode and linting.
---

# Ansible

## Before writing code

Confirm the target hosts and environment, the operating systems and versions, how privilege escalation works, and the maximum number of hosts that may be down at once.

## Structure

- One inventory directory per environment: `inventories/prod/`, `inventories/staging/`. No default inventory in `ansible.cfg`, so choosing an environment is always explicit.
- Playbooks map host groups to roles. Logic lives in roles.
- `roles/x/defaults/main.yml` is the role's public interface. `vars/main.yml` overrides almost everything and is for constants.
- Prefix role variables with the role name. Ansible variables are global, so `port` in two roles collides.
- Pin collections in `requirements.yml` and Python dependencies in a lockfile.

## Idempotency

A second run must report `changed=0`. That is the acceptance test for a role.

- Prefer a module to `command` or `shell`. When a command is unavoidable, set `creates`, `removes`, or `changed_when` with a real condition.
- `changed_when: false` is correct only for commands that read.
- `state: latest` turns every run into an unplanned upgrade. Pin versions.
- Handlers run at the end of the play and are skipped if a later task fails. Use `meta: flush_handlers` when the next task depends on the restart, and `--force-handlers` when recovering.

## Secrets

- Read from a secret manager through a lookup, or use Ansible Vault with the password supplied by a script or environment, outside the repository.
- Add `no_log: true` to tasks that handle secrets, including loops. It also hides errors, so scope it to those tasks.
- Name vaulted values `vault_x` and reference them from a plain `x`, so searching the repository still finds them.

## Workflow

1. `ansible-playbook --syntax-check` and `ansible-lint`.
2. `ansible-inventory --graph` and `--list-hosts`. Done when the host list matches what the user intends.
3. `--check --diff` against a limited set. Check mode skips `command` and `shell`, so tasks that depend on their registered results can fail or mislead. State what was not exercised.
4. After approval, run against one canary host with `--limit`, verify the service, then continue in batches with `serial` and `max_fail_percentage`.
5. Run again and confirm `changed=0`.

Check mode is not a sandbox: lookups, `delegate_to: localhost` tasks marked `check_mode: false`, and dynamic inventory scripts still execute.
