---
name: secret-leak-response
description: Respond to a leaked credential, such as an API key, token, password or private key committed to Git, printed in logs or sent in chat.
---

# Leaked secret

## Symptoms

- `security_scan`, a provider or a person reports a credential in Git, a log, an image or a message.
- Use of a credential from an unknown address.

## Prerequisites

- The type of the credential and its owner. Refer to it by file, line and type, and never copy its value.
- Someone who can revoke it.

## Read-only checks

1. Where it is: `security_scan` checks the files and the Git history. Check forks, CI logs, images and artifacts.
2. Since when, and who could read it. Anything that was ever public counts as copied.
3. What it can do: for AWS, `iam get-user` and its policies through `aws_inspect`.
4. Whether it was used: `cloudtrail lookup-events` by `AccessKeyId`, or the audit log of the provider. Look for new users, keys, roles and machines, in all regions.
5. What depends on it, so that a replacement breaks nothing.

## Diagnosis

| Finding | Meaning |
|---|---|
| Example or already revoked value | Confirm with the owner, then add an exception with a reason |
| Valid, no sign of use | Exposed. Revoke it anyway: logs can be incomplete. |
| Valid, used from an unknown place | Security incident. Contain it first and keep the evidence. |

## Remediation

The owner acts, with approval, in this order:

1. **Revoke or disable.** With signs of use, do it now and accept the outage. Otherwise create the replacement first.
2. **Replace** it in the secret store, and restart what reads it.
3. **Undo** what the attacker created.
4. **Remove** it from the code. Rewriting Git history is optional once the credential is dead.
5. **Prevent**: a pre-commit scan, push protection, and short-lived credentials such as OIDC.

## Risks

- Deleting the file or the commit does not help. The value stays in history, forks and caches.
- Disabling an AWS key does not end temporary sessions made from it. Deny those by `aws:TokenIssueTime`.
- Force-pushing rewritten history breaks every clone.
- Deleting attacker resources too early destroys evidence.

## Rollback

A disabled key can be enabled again if something critical fails and nobody misused it. A revoked one cannot.

## Verification

- The old credential is refused when its owner tries it.
- `security_scan` finds no key in the files, and the services work with the new credential. The history check keeps failing until the history is rewritten, or the owner lists the dead key in `.gitleaksignore` as `commit:file:rule:line`.
- The timeline is recorded without the value, and a person decides whether anyone must be notified.
