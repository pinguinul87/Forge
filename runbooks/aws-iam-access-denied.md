---
name: aws-iam-access-denied
description: Diagnose AWS AccessDenied and not authorized errors across IAM policies, SCPs, resource policies, boundaries and KMS.
---

# AWS IAM access denied

## Symptoms

- `AccessDenied`, `UnauthorizedOperation`, or `is not authorized to perform`.

## Prerequisites

- The full error message, request ID, time and region.
- Read access to IAM and CloudTrail.

## Read-only checks

1. `aws sts get-caller-identity`, run in the same place as the failing call. A wrong profile, role or account is the most common cause.
2. Read the end of the message. It often names the policy type: `because no identity-based policy allows`, or `with an explicit deny in a service control policy`.
3. Find the event in CloudTrail (`aws_inspect` with `cloudtrail lookup-events`) for the exact action, resource and context. Data events such as S3 object reads appear only if enabled.
4. For an `Encoded authorization failure message`, use `aws sts decode-authorization-message`.
5. `aws iam simulate-principal-policy` for a hypothesis. It does not cover every policy type or condition.

## Diagnosis

An explicit deny anywhere wins. Otherwise every applicable layer must allow the call. Check in this order:

1. Service or resource control policy of the organisation.
2. Identity policy: action name, resource ARN, conditions.
3. Permissions boundary, and session policy of the assumed role.
4. Resource policy: bucket, queue, key or secret. Cross-account access needs an allow on **both** sides.
5. KMS key policy, when the object is encrypted.
6. VPC endpoint policy, when the call works from elsewhere.

Frequent mistakes: `s3:ListBucket` needs the bucket ARN and `s3:GetObject` needs `bucket/*`. `iam:PassRole` is missing when a service is given a role. S3 returns 403 for a missing object when the caller cannot list the bucket.

For a failing `sts:AssumeRole`, check the trust policy on the target role and the permission on the caller.

## Remediation

Propose the smallest statement that allows the exact action on the exact resource, as a code change. IAM changes always need explicit human review.

## Risks

- `Action: "*"` or `Resource: "*"` to get unblocked tends to become permanent.
- An edit to a trust policy or key policy can lock everyone out.
- The denial may be intended. Ask the policy's owner before changing an organisation policy.

## Rollback

Revert the policy change. IAM is eventually consistent, so allow a few minutes in each direction.

## Verification

- The original call succeeds as the original principal.
- A neighbouring action that should be denied still is.
