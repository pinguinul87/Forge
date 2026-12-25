---
name: terraform-state-recovery
description: Recover Terraform state that is lost, corrupted, locked, or out of step with real infrastructure.
---

# Terraform state recovery

## Symptoms

- `Error acquiring the state lock`, or `state data in S3 does not have the expected content`.
- A plan proposes to create resources that already exist.
- State is empty, missing, or fails to parse.

## Prerequisites

- Everyone, including CI, has stopped running Terraform on this state.
- Read access to the backend and its version history.
- The correct backend key and workspace. A wrong key or workspace looks exactly like lost state, so rule it out first.

## Read-only checks

1. `terraform workspace show`, and compare the `backend` block with what CI uses.
2. `terraform state pull > <secure path outside the repository>/state-before.json`. The file contains secrets.
3. Note its `serial` and `lineage`, and count resources with `terraform state list`.
4. List older versions, for example `aws s3api list-object-versions --bucket <bucket> --prefix <key>`.
5. For a lock, read its ID, owner and creation time from the error message.

## Diagnosis

| Finding | Cause |
|---|---|
| Lock owner is a job that is still running | Not a fault. Wait. |
| Lock owner's process is confirmed dead | Stale lock |
| Current version smaller than the previous one, or empty | Overwritten or truncated state |
| `lineage` differs from older versions | A different state was pushed over this one |
| State intact, resources missing in the cloud | Drift, not a state problem |

## Remediation

Each option needs human approval.

- **Stale lock**: `terraform force-unlock <LOCK_ID>`, only after confirming the owner is dead.
- **Damaged state**: restore the last good version through the backend's own versioning. Prefer this to `terraform state push`.
- **DynamoDB digest mismatch**: restore the matching object first, then correct the digest entry.
- **No good version**: rebuild with `import` blocks, following `runbooks/terraform-import-existing-resource.md`.

## Risks

- Unlocking while an apply is running corrupts state.
- `terraform state push -force` skips the serial and lineage checks that protect you.
- Applying with incomplete state creates duplicates, or replaces live resources.

## Rollback

Restore the version that was current when you started, from the backend history or `state-before.json`.

## Verification

- `terraform plan` shows no changes, or only changes that are explained.
- `terraform state list` has the expected number of resources.
- The secure copy of the state is deleted once recovery is confirmed.
