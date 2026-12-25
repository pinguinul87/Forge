---
name: operation-risk-levels
description: Which infrastructure operations are read-only, which run code or expose secrets, and which need explicit human approval before they run.
---

# Operation risk levels

Status: proposed default. The team that uses the agent should review and adjust it.

| Level | Meaning | Examples | Rule |
|---|---|---|---|
| R0 | Reads state | `kubectl get`, `aws sts get-caller-identity`, `git diff` | Allowed. Show the account or context first. |
| R1 | Reads, but runs repository code or may reveal secrets | `terraform validate`, `terraform plan`, `ansible-playbook --syntax-check`, `kubectl logs` | Approved workspaces only, in the sandbox of the server. Redact output. |
| R1, approved each time | Runs arbitrary commands of the repository, or signs in to hosts | `docker build`, `ansible-playbook --check`, `terraform plan` with an `external` data source or a provider that is not from HashiCorp | The server refuses these until the user approves the exact call, with its files, in their terminal. |
| R2 | Reversible change | Scaling a deployment, rolling restart, applying to a development environment | Explicit approval, with a rollback step. |
| R3 | Destructive, or changes who has access | `terraform apply` in production, any `destroy`, IAM or firewall changes, deleting volumes, `terraform state rm`, force push | Explicit approval for the exact action, environment and plan, plus a verified backup where data is involved. |

## Rules

- When unsure between two levels, use the higher one.
- Approval covers one action, one environment and one plan. If any of them changes, ask again.
- A general request such as "fix it" or "set it up" is not approval for R2 or R3.
- Request approval with `request_approval`. The user decides in their own terminal, by typing the environment name.
- The agent stops at the plan. A human runs R2 and R3 operations, and the result is recorded as reported by the human.
