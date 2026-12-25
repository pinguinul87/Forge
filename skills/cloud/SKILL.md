---
name: cloud
description: Cloud architecture on AWS first, with GCP and Azure equivalents. Accounts, IAM, VPC networking, compute, storage, databases, managed Kubernetes, tagging and cost.
---

# Cloud

## Requirements to settle first

Ask only for what is missing, and explain what each answer changes:

| Question | What it decides |
|---|---|
| Region and data residency | Region, backup location, some service choices |
| Expected traffic, steady or spiky | Compute model, scaling, caching |
| Tolerable downtime and data loss | Multi-AZ or multi-region, backup design |
| Personal, payment or health data | Encryption, logging, network isolation, compliance scope |
| Monthly budget | Everything above |
| Who operates it | Managed services or self-run |

When the user does not know, offer two or three options with their trade-offs. Record a chosen assumption as an assumption.

## Verify identity before anything else

- AWS: `aws_identity`, which shows the account, principal and region of a profile. Read the current state with `aws_inspect`.
- GCP: `gcp_identity`, which shows the account and project of a gcloud configuration. Then `gcp_inspect` and `gcp_logs`.
- Azure: `azure_identity`, which lists the subscriptions and checks one. Then `azure_inspect`.

Compare the account with the intended environment and show it to the user. Use SSO profiles and short-lived credentials.

## Choosing compute

Take the simplest option that meets the requirements:

1. Static site or files: object storage behind a CDN.
2. Event-driven or low traffic: functions.
3. A few containers: ECS on Fargate, Cloud Run or Container Apps.
4. Many services, platform team, need for the Kubernetes ecosystem: EKS, GKE or AKS.

Kubernetes for one web application costs more in upgrades and operations than it returns.

## AWS defaults

The baseline is in `references/aws-baseline.md`. Points that are often missed:

- Plan CIDR ranges against every network that may ever be peered. They cannot be changed in place. EKS with the default CNI uses one VPC address per pod.
- NAT gateways charge per hour and per gigabyte. Add gateway endpoints for S3 and DynamoDB, which are free, and interface endpoints where traffic justifies them.
- One NAT gateway is a single point of failure for egress. One per zone costs more. Ask, do not assume.
- RDS Multi-AZ protects against zone failure, not against a bad migration or deletion. Backups with tested restores do that.
- Security groups that reference other security groups survive address changes. CIDR rules do not.

Access errors: `runbooks/aws-iam-access-denied.md`.

## GCP and Azure equivalents

| Concept | AWS | GCP | Azure |
|---|---|---|---|
| Isolation boundary | Account | Project | Subscription |
| Workload identity | IAM role | Service account | Managed identity |
| Network scope | VPC is regional, subnets are zonal | VPC is global, subnets are regional | VNet is regional, subnets span zones |
| Managed Kubernetes | EKS | GKE | AKS |
| Secrets | Secrets Manager | Secret Manager | Key Vault |

Network scope differs enough that an AWS subnet layout must not be copied to GCP.

## Cost

Give an estimate with its assumptions and date, and name the largest three items. NAT, load balancers, cross-zone traffic, logs and idle databases are the usual surprises. For AWS, `cost_estimate` prices a Terraform plan from the public price lists and names what it leaves out: traffic, storage by use, and discounts. Add those from the user's expected usage. Elsewhere use the provider's calculator.
