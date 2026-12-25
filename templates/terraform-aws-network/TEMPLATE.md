---
name: terraform-aws-network
description: Terraform module for an AWS VPC with public and private subnets per zone, NAT gateways, an S3 endpoint and flow logs.
---

# AWS network module

Private subnets for workloads, public subnets for load balancers and NAT only.

## Settle with the user

- `cidr`: must not overlap with any network that may be connected later. It cannot be changed in place.
- `zones`: two or three. Load balancers and databases need at least two.
- `nat_per_zone`: `true` keeps the other zones online when one fails. `false` costs less, and one zone takes down all outgoing traffic. Compare them with `cost_estimate`.
- `flow_log_retention_days`: from the company's policy.

## Use

Call it from a root module such as `templates/terraform-aws-root/TEMPLATE.md`. Each zone gets a block 4 bits smaller than `cidr`, so a /16 gives /20 subnets with 4091 usable addresses.

It opens no security groups, and closes the default one.
