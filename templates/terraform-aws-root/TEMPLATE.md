---
name: terraform-aws-root
description: Terraform root module for AWS with remote state in S3, native locking, pinned versions, an account guard and default tags.
---

# Terraform root module for AWS

One copy per environment and blast radius, such as `envs/prod/network`.

## Settle with the user

- State bucket and key. The bucket must exist, with versioning, encryption and no public access, and is created outside this module.
- Account ID and region. `allowed_account_ids` stops a plan in the wrong account.
- Environment name and the owner for the tags.

## Use

Copy the files, then replace the values in the `backend` block, which cannot use variables. Commit `.terraform.lock.hcl`. Put the values that are not secret in `terraform.tfvars`.

Needs Terraform 1.10 or later, for `use_lockfile`.
