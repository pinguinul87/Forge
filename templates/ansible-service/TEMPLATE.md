---
name: ansible-service
description: Ansible playbook that installs a service under systemd with its own user, validated configuration, handlers and a rolling update with health checks.
---

# Service on Linux hosts with Ansible

## Settle with the user

- Host group, service name, port, and the health address.
- Where the program comes from, and its SHA-256 checksum.
- How many hosts may be down at once. `serial: 1` with `max_fail_percentage: 0` stops at the first failure.
- Where the secrets are. Read them from Ansible Vault or a secret store into a file with mode 0640, never into the unit file.

## Use

Copy `playbook.yml` and `templates/`, and set the variables in the inventory. The playbook fails at the start if one is missing.

Check it with `ansible_validate`. Its check mode needs the user's approval, and reports the health check as skipped, because nothing is started.
