---
name: terraform-import-existing-resource
description: Bring an existing cloud resource that was created by hand under Terraform management without changing it.
---

# Import an existing resource into Terraform

## Symptoms

- A resource was created in the console or by another tool and must be managed as code.
- Apply fails because the resource already exists.

## Prerequisites

- Terraform 1.5 or later for `import` blocks. Earlier versions have only the `terraform import` command.
- The resource's import ID. The format differs per resource type and is at the end of its provider documentation page.
- Confirmation that no other Terraform state or tool manages the resource.

## Read-only checks

1. Confirm the account and region.
2. Read the live configuration with the cloud CLI.
3. Check tags such as `ManagedBy`, and search other repositories for the resource name.
4. Run `terraform plan` before starting. It should be clean, so later differences come from the import.

## Diagnosis

Decide which resources must come together. Many providers split one object into several resources, for example an S3 bucket and its versioning, encryption and policy. A missed part stays unmanaged and does not show in the plan.

## Remediation

1. Write an `import` block with `to` and `id`.
2. Write the resource by hand, or generate a draft with `terraform plan -generate-config-out=generated.tf` and tidy it.
3. Run the plan and adjust the **code** until it reads `1 to import, 0 to add, 0 to change, 0 to destroy`.
4. After approval, the human applies the saved plan.
5. Remove the `import` block in a later commit.

## Risks

- A `replace` in the plan would destroy the live resource. Stop and fix the code.
- Generated configuration can include read-only or conflicting arguments, and secrets.
- Two states managing the same resource will undo each other's changes.

## Rollback

Before apply, delete the new blocks. After apply, use a `removed` block with `lifecycle { destroy = false }` (Terraform 1.7 or later), which forgets the resource without deleting it.

## Verification

- A new plan shows no changes.
- The live configuration matches what was read at the start.
