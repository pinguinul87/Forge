---
name: aws-baseline
description: Proposed AWS baseline for accounts, networking, encryption, logging, tagging and data protection. A checklist for designing or reviewing AWS infrastructure.
---

# AWS baseline

Status: proposed default. Region, CIDR ranges, sizes, retention and budget have no defaults here on purpose: ask for them.

## Account

- Separate accounts for production and non-production.
- Root user has MFA and no access keys. People sign in through IAM Identity Center.
- Organisation-wide CloudTrail delivered to a separate account. GuardDuty enabled.
- A budget alert exists before the first workload.

## Network

- Public subnets hold only load balancers and NAT. Applications and databases are in private subnets.
- At least two availability zones, or three where a quorum is needed.
- Gateway endpoints for S3 and DynamoDB. VPC flow logs enabled.
- The default security group has no rules. No administrative port is open to `0.0.0.0/0` or `::/0`.

## Compute and access

- One IAM role per workload, scoped to its resources.
- Instances require IMDSv2 (`http_tokens = "required"`). Access through Session Manager.

## Data

- Encryption at rest for S3, EBS, RDS and snapshots. TLS in transit.
- S3 Block Public Access at account level. Versioning on buckets whose data matters.
- RDS: private, deletion protection, automated backups, a final snapshot. Multi-AZ when the availability target requires it.
- Restores are tested on a schedule.
- Secrets in Secrets Manager or Parameter Store `SecureString`.

## Edge

- CloudFront or an ALB terminates TLS with ACM certificates. Add AWS WAF for public applications that handle accounts or payments.
- Card data goes directly from the browser to the payment provider, which keeps it out of the infrastructure and narrows PCI DSS scope.

## Tags

Apply `Project`, `Environment`, `Owner`, `ManagedBy` and `CostCenter` through the provider's `default_tags`. Tag values are visible in billing and logs, so they must not hold personal data or secrets.

## Logs

Every log group has an explicit retention. The CloudWatch default is to keep logs forever.
