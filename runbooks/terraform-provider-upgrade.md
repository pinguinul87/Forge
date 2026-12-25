---
name: terraform-provider-upgrade
description: Upgrade a Terraform provider version safely, including major versions with breaking changes.
---

# Terraform provider upgrade

## Symptoms

- A needed feature or fix exists only in a newer provider.
- Deprecation warnings, or `locked provider does not match configured version constraint`.

## Prerequisites

- A clean plan with the current version. Otherwise drift and upgrade effects cannot be told apart.
- State versioning is on. Newer providers may upgrade the state schema, which older ones cannot read.
- The provider's changelog, and its upgrade guide for a major version.

## Read-only checks

1. `terraform version` and `terraform providers` to see which modules constrain the version.
2. Read `.terraform.lock.hcl` for the version actually in use.
3. Search the code for every resource and argument named in the upgrade guide.

## Diagnosis

Child modules with an upper bound such as `~> 4.0` block the upgrade. Update those modules first. For several major versions, move one major version at a time.

## Remediation

1. On a branch, change the constraint and run `terraform init -upgrade`.
2. Run `terraform providers lock` for every platform in use, for example `-platform=linux_amd64 -platform=darwin_arm64`.
3. Fix the code until `validate` passes without deprecation warnings.
4. Plan in the least important environment and explain every difference.
5. After approval, the human applies there, waits, and promotes to the next environment.

## Risks

- Changed defaults can silently modify or replace resources. Look for `forces replacement`.
- Once the state schema is upgraded, colleagues and CI on the old version fail.

## Rollback

Before apply, revert the constraint and the lock file. After apply, revert both and also restore the earlier state version, following `runbooks/terraform-state-recovery.md`.

## Verification

- The plan is clean in each environment.
- CI installs from the committed lock file, using `terraform init -lockfile=readonly`.
