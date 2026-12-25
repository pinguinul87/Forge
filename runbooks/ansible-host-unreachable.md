---
name: ansible-host-unreachable
description: Diagnose Ansible hosts reported as UNREACHABLE, and SSH, sudo or Python interpreter failures at the start of a play.
---

# Ansible host unreachable

## Symptoms

- `UNREACHABLE!`, `Permission denied (publickey)`, `Host key verification failed`, or a play that stops at `Gathering Facts`.
- `Missing sudo password`, or `/usr/bin/python3: not found`.

## Prerequisites

- The inventory, the limit and the user that the play uses. Permission to connect to these hosts.

## Read-only checks

1. The variables that apply: `ansible-inventory --host <host>`. Its output can hold secrets, so read only the `ansible_*` names.
2. One host or many? Many at once point to the network, the bastion, the key or the inventory.
3. `ansible <host> -m ping -vvv`: the `ssh` command it prints can be run on its own.
4. Name and port: `nc -vz <address> 22`, from the machine that runs Ansible.
5. For cloud hosts: is the machine running, and do its security group and route allow this source?
6. `ansible <host> -m command -a id --become`, for sudo.

## Diagnosis

| Message | Cause |
|---|---|
| `Connection timed out` | Firewall, route, wrong address, or the machine is off |
| `Connection refused` | SSH is not running, or uses another port |
| `Permission denied (publickey)` | Wrong user or key, or the agent does not have the key |
| `Host key verification failed` | The machine was replaced, or someone is intercepting |
| `Missing sudo password` | The user needs a password for sudo |
| Interpreter not found | Python is missing, or `ansible_python_interpreter` is wrong |
| Works alone, fails with many hosts | Too many `forks` for the bastion: `MaxStartups` |
| Temporary directory error | Full disk, or `/tmp` mounted without execution |

## Remediation

Correct the inventory, key or network rule, with approval for anything outside the repository. For a new host key, compare the fingerprint with the console output of the machine before accepting it.

## Risks

- `host_key_checking = False` accepts an intercepted connection, with your credentials.
- Opening port 22 to every address to test it. Use the bastion or a session manager.
- Hosts that failed were skipped, and the others changed. The group is now inconsistent.

## Rollback

Revert the inventory or rule. For a partial run, decide with the user whether to finish or undo it on the hosts that changed.

## Verification

- `ansible <group> -m ping` succeeds for every host.
- `ansible_validate` in check mode on the hosts that were skipped, then the play limited to them after approval.
