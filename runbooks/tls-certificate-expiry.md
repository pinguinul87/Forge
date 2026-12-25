---
name: tls-certificate-expiry
description: Handle a TLS certificate that expired or is about to expire, including cert-manager and ACM renewals that fail.
---

# TLS certificate expired or not renewing

## Symptoms

- `certificate has expired`, `x509: certificate signed by unknown authority`, or an expiry alert.
- A cert-manager Certificate is not `Ready`, or ACM shows `PENDING_VALIDATION`.

## Prerequisites

- The exact host name and port that fail, seen from the client that fails.
- Who issues the certificate, and what should renew it.

## Read-only checks

1. What is served: `openssl s_client -connect <host>:443 -servername <host> </dev/null | openssl x509 -noout -subject -issuer -dates -ext subjectAltName`.
2. Repeat it against each address behind the name. One old server or listener is enough to fail some of the requests.
3. Compare it with the certificate that should be served. Never print the private key.
4. cert-manager: `describe` the Certificate, then its CertificateRequest, Order and Challenge. The last one that exists holds the reason.
5. ACM: `aws_inspect` with `acm describe-certificate`: status, validation records, `InUseBy` and `RenewalSummary`.
6. DNS: the validation record and any CAA record.

## Diagnosis

| Finding | Cause |
|---|---|
| New certificate exists, old one is served | The server was not reloaded, or the listener uses another certificate |
| HTTP-01 challenge fails | Port 80 blocked, redirected, or routed to another ingress |
| DNS-01 challenge fails | No permission for the zone, or the wrong zone |
| ACM renewal not eligible | Validation record deleted, or the certificate is not in use |
| `rateLimited` | Too many attempts. Wait: more attempts extend the limit. |
| Valid dates, unknown authority | The intermediate certificate is missing from the chain |
| `not yet valid` | The client's clock is wrong |

## Remediation

With approval, repair the cause and let the usual automation issue the certificate. If it is already expired and the repair takes longer than users can wait, issue one manually from the same authority and record that it must be replaced.

## Risks

- Repeated attempts against a public authority lead to a rate limit that lasts days. Test with its staging environment.
- A new key breaks clients that pin the old one.
- Turning off verification in clients removes the protection and tends to stay.

## Rollback

Attach the previous certificate again, if it is still valid. Otherwise there is no way back: test on one listener first.

## Verification

- Step 1 shows the new dates on every address, and `openssl` ends with `Verify return code: 0`.
- An alert exists for 21 days before expiry, on the certificate that is served.
