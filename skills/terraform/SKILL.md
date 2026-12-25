---
name: terraform
description: Infrastructure as code with Terraform or OpenTofu. Module design, providers, remote state and locking, imports, lifecycle, drift, and the validate, plan and apply workflow.
---

# Terraform

## Before writing code

For new infrastructure, load the `cloud` skill first. Its questions about traffic, downtime, data and budget decide what to build, and come before the ones below.

Settle these with the user when the repository does not already answer them. Each one is expensive to change later:

- Target account or project, region, and environment names.
- Where state lives, and who can read it. State contains secrets in plain text.
- Terraform or OpenTofu, and which version. Match `required_version` and `.terraform.lock.hcl` if present.
- Whether resources already exist and need importing.

Follow the conventions already in the repository over the ones below.

## Layout

- One root module per environment and blast radius, for example `envs/prod/network` and `envs/prod/app`. A plan that spans network and application puts both at risk in every change.
- Separate root modules per environment give each its own state, credentials and approval. Workspaces share a backend and are easy to apply to the wrong environment.
- Write a child module when a group of resources is used at least twice or enforces a standard. A module that wraps one resource only adds indirection.
- Child modules declare `required_providers` with minimum versions. Provider configuration belongs only in root modules, otherwise the module cannot be removed or used with `for_each`.

## State

- Use a remote backend with locking, encryption and versioning. Versioning is the recovery path.
- On S3, `use_lockfile = true` needs Terraform 1.10 or later. Earlier versions need a DynamoDB lock table.
- Create the state bucket outside the configuration that uses it.
- Prefer `moved`, `import` and `removed` blocks over `terraform state` commands: they are reviewed and appear in the plan.
- `terraform_remote_state` exposes the whole state to its reader. Prefer data sources or a parameter store for sharing values.

State problems: `runbooks/terraform-state-recovery.md`. Adopting existing resources: `runbooks/terraform-import-existing-resource.md`.

## Writing resources

- Key repeated resources with `for_each` over stable names. With `count`, removing one item renumbers and replaces the ones after it.
- `for_each` keys must be known at plan time. Derive them from input, never from resource attributes.
- Use `lifecycle.prevent_destroy` on databases, state buckets and keys. It does not help when the resource block itself is deleted, so also enable the provider's deletion protection.
- Use `ignore_changes` for one named attribute that another system owns, with a comment naming that system.
- Give variables a type, a description and a `validation` block. Leave out the default when the value is a decision, such as region or CIDR, so a missing answer fails loudly.
- `sensitive = true` hides a value from output but still writes it to state. Use ephemeral values and write-only arguments where the provider supports them.

## Workflow

1. `terraform fmt -check -recursive`, then `terraform init` and `terraform validate`.
2. Lint with TFLint (part of `terraform_validate`) and scan with Trivy (`security_scan`).
3. `terraform plan -out=tfplan`, then read it with `terraform show`. Done when every `destroy`, `replace` and in-place change to a stateful resource is explained.
4. A human approves that plan file for that environment.
5. The human applies the saved plan. A new plan needs a new approval.
6. Run `terraform plan -detailed-exitcode` again. Exit code 0 confirms convergence, 2 means there are still changes.

`init` and `plan` execute provider binaries, modules and `external` data sources, so treat them as running code from the repository. A plan file can contain secrets: keep it out of Git and out of memory.

`-target` is for recovery only, because it leaves configuration and state inconsistent. Follow it with a full plan.

## Tests

Use `terraform test` with `command = plan` and mock providers for module logic. Use `command = apply` only in a disposable account.
