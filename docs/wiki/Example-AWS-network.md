An empty repository, and a shop that needs a network in AWS. This is how Forge gets from one sentence to a plan with a price.

It comes from a real run on 25 December 2026: Claude Code 2.1.358 with Claude Sonnet 5.6. The plan ran against [Floci](https://github.com/floci-io/floci), a local simulator, so no AWS account was involved. The prices are the public ones of AWS. Quotes are shortened where you see […].

## The question

> Use Forge. Our online shop needs a network in AWS, for a dev environment to start with. Ask me what you need to know before you write anything.

## It asked first

After 22 seconds it had written nothing. It had looked at the repository, read [the template for a network](https://github.com/pinguinul87/Forge/blob/main/templates/terraform-aws-network/TEMPLATE.md) and [the AWS baseline](https://github.com/pinguinul87/Forge/blob/main/references/aws-baseline.md), and split its questions in two.

Some only you can answer:

> - **AWS account:** what is the 12-digit ID of the dev account, and is it separate from where production will be? The code will refuse to plan against any other account.
> - **Connected networks:** will this ever connect to an office, VPN, another VPC or a partner? […] The VPC's range can't be changed in place later.
>
> […]

For the others it had a suggestion, with what each choice changes:

> | Question | Suggestion for dev | What it changes |
> |---|---|---|
> | Availability zones | 2 | 3 adds resilience, mainly worth it for clustered services |
> | NAT gateway | One, shared | Cheaper, but if its zone fails, private subnets in both zones lose outbound internet. One per zone avoids that and costs more |
> | Flow log retention | 14 days | Longer keeps more history and costs more. Follow your company policy if you have one |

These are the decisions that hurt when somebody guesses them. One short reply answered them all, and Forge recorded it with the task.

## It wrote, checked and planned

> […] Your suggestions are OK, no real customer data. Please write it, show me the plan, and tell me what it costs per month with one NAT gateway and with one per zone.

That took 100 seconds. It wrote a module and a dev environment that uses it, and then ran:

| Tool | Result |
|---|---|
| `terraform_validate` | Format, validation and TFLint passed |
| `security_scan` | No secrets. One low finding, which it reported and explained |
| `terraform_plan`, twice | 25 resources with one NAT gateway, 27 with one per zone |
| `cost_estimate`, twice | The table below |

## What it costs

| | One shared NAT | One NAT per zone |
|---|---|---|
| NAT gateways | 37.96 | 75.92 |
| Public IPv4 addresses | 3.65 | 7.30 |
| **Fixed total, USD per month in Frankfurt** | **41.61** | **83.22** |

An estimate is only useful if you know what is missing from it, so the answer went on:

> **Not in the totals:**
> - data processed by the NAT gateways
> - internet egress and traffic between zones
> - writing and storing flow logs
>
> These depend on how much traffic you have.

## What it did not claim

> **Not verified:** nothing has been created, so routing and flow log delivery are untested.

It also listed what is still open: security groups belong with the application, and local state has to move to an encrypted S3 bucket before anyone else works on this. It ended with an offer to request approval. [How approval works](How-approval-works) explains what happens then.

## Do it with your own account

Sign in with the AWS CLI and give Forge a profile with a read-only role, as described in [Connect clouds](https://github.com/pinguinul87/Forge#connect-clouds-prometheus-and-splunk). Then ask the question above in an empty repository.

To price a change to something that already exists, ask for the plan and *"what does this change per month?"*. The estimate shows the cost before and after.
