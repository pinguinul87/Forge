---
name: github-actions-terraform
description: GitHub Actions workflow that plans Terraform for AWS on pull requests and applies the reviewed plan after approval, with OIDC instead of stored keys.
---

# Terraform pipeline on GitHub Actions

A pull request shows a plan. After the merge a new plan is made and stored, a reviewer reads it, and exactly that file is applied.

## Settle with the user

- Directory of the root module, region, and Terraform version.
- Who approves production. Create the GitHub environment `production` with required reviewers. Without them the workflow applies on its own.
- The bucket for plan files. They contain secrets, so they do not go into workflow artifacts, which everyone with read access can download. The state bucket is suitable, under `plans/`, with a rule that deletes them after some days.

## Use

1. Create the two roles with `oidc.tf`, in a root module of its own and from an administrator's machine. The plan role can only read. Attach to the apply role the permissions that this module needs.
2. Set the repository variables `AWS_REGION`, `AWS_PLAN_ROLE`, `AWS_APPLY_ROLE` and `PLAN_BUCKET`. None of them is a secret.
3. Copy `terraform.yml` to `.github/workflows/`, and set `directory`.
4. Protect the main branch.

`ReadOnlyAccess` can read data, not only configuration. Pull requests can run any code with it during a plan, so narrow it for accounts with sensitive data. Pull requests from forks get no role, and their plan fails.

If the state changes between plan and apply, Terraform refuses the old plan. Run the workflow again.
