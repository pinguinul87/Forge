---
name: terraform-drift
description: Handle Terraform drift, when a plan shows changes nobody wrote because infrastructure was edited outside Terraform.
---

# Terraform drift

## Symptoms

- A plan on an unchanged branch wants to update or replace resources.
- `terraform_plan` lists resources under `drift`, or `terraform plan -detailed-exitcode` returns 2 in a scheduled job.

## Prerequisites

- The commit that was applied last, and the same Terraform and provider versions as that apply.
- Read access to the audit log, such as CloudTrail.
- State known to be intact. If the plan creates resources that exist, use `runbooks/terraform-state-recovery.md`.

## Read-only checks

1. `terraform_plan` on the last applied commit. Changes that remain are drift, or come from a different version.
2. For each changed attribute, note the value in the code, in state and in the cloud. `terraform plan -refresh-only` shows state against the cloud.
3. Find who changed it: `aws_inspect` with `cloudtrail lookup-events`, filtered by resource name.
4. Ask the owner of the change whether it was deliberate.

## Diagnosis

| Finding | Cause |
|---|---|
| Changed by a person during an incident | A hotfix that never reached the code |
| Changed again and again by a service role | Another system owns the attribute, such as an autoscaler |
| Differs only after a provider upgrade | New default or format, not drift: `runbooks/terraform-provider-upgrade.md` |
| Changed by an unknown principal | Possible intrusion. Follow `runbooks/incident-first-response.md`. |

## Remediation

Decide per attribute, with the owner:

- **Keep the change**: write it in the code until the plan is empty.
- **Undo the change**: apply the existing code, after approval of that plan.
- **Another system owns it**: add `ignore_changes` for that attribute, with a comment that names the system.
- **Deleted on purpose**: remove it from the code. Deleted by accident: the plan recreates it, without its data.

## Risks

- Applying to remove drift can revert the fix that keeps production alive. Ask first.
- Drift on a replaced attribute destroys the resource. Read every `replace`.
- `ignore_changes = all` hides every later problem.

## Rollback

Revert the code change and apply again after approval. Keep the values from step 2: state no longer has them after a refresh.

## Verification

- A full plan shows no changes, twice, some hours apart.
- The route that allowed the manual change is closed, or agreed as the emergency route.
