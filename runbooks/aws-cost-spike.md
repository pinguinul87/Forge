---
name: aws-cost-spike
description: Find the cause of an unexpected rise in the AWS bill, by service, usage type, account and time, and stop it safely.
---

# Unexpected AWS cost

## Symptoms

- A budget or anomaly alert, or a bill higher than expected.

## Prerequisites

- The confirmed account, with `aws_identity`. In an organization, access to the account that pays.
- The expected monthly cost, and the day when the rise began. Cost data arrives up to 24 hours late.

## Read-only checks

The user runs the Cost Explorer commands, because each request costs 0.01 USD.

1. By service and day: `aws ce get-cost-and-usage --time-period Start=<date>,End=<date> --granularity DAILY --metrics UnblendedCost --group-by Type=DIMENSION,Key=SERVICE`.
2. For the service that grew, group by `USAGE_TYPE`. It names the region and the kind of use.
3. Group by `LINKED_ACCOUNT`, then by a tag, to find the owner.
4. Find what was created that day: `aws_inspect` with `cloudtrail lookup-events`, in the region from step 2.
5. Confirm with the metrics of the resource, such as `BytesOutToDestination` of a NAT gateway.

## Diagnosis

| Usage type contains | Look for |
|---|---|
| `NatGateway-Bytes` | Traffic to S3, ECR or logs that could use an endpoint |
| `DataTransfer-Regional-Bytes` | Traffic between zones |
| `DataTransfer-Out-Bytes` | A download, a backup, or data theft |
| `BoxUsage` | Scaling without a maximum, or forgotten test machines |
| `DataProcessing-Bytes` in CloudWatch | Debug logs in production |
| `Requests` in S3 or KMS | A loop, or many small objects |
| `ExtendedSupport` | An old version of EKS, RDS or ElastiCache |
| Machines in a region nobody uses | Stolen credentials: `runbooks/secret-leak-response.md` |

## Remediation

Agree with the owner of the resource, and get approval. Prefer steps that can be undone: scale down or stop first, take a snapshot, and delete after an agreed time. Then change the Terraform code, and compare it with `cost_estimate`.

## Risks

- A resource that looks idle can be a standby or a monthly job. Tags and metrics do not prove otherwise. Ask.
- Deleting volumes, snapshots and addresses cannot be undone.
- Reservations fix today's waste for a year or more. Clean up first.

## Rollback

Start or scale up again. Restore from the snapshot taken before deletion.

## Verification

- The daily cost of that usage type falls within two days.
- A budget with an alert exists, and an owner receives it.
