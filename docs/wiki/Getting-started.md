Your first plan and your first approval, in about ten minutes. The project below only creates a small file on your computer, so you need no cloud account and cannot break anything.

## 1. Install Forge

Follow [Install](https://github.com/pinguinul87/Forge#install) in the README. When setup asks:

- connect at least one AI client,
- say yes to downloading the programs. This page needs Terraform.

Then check the result from the `Forge` folder:

```bash
.venv/bin/platform-agent doctor
```

Every line under **Checks** should say `ok`. If one does not, it contains the command that fixes it.

## 2. Make a project

```bash
mkdir ~/forge-demo
.venv/bin/platform-agent workspace add ~/forge-demo
```

Forge works only in folders that you approved, and the second command approves this one. Save this as `~/forge-demo/main.tf`:

```hcl
terraform {
  required_version = ">= 1.5"
  required_providers {
    local  = { source = "hashicorp/local", version = "~> 2.5" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }
}

variable "environment" {
  type    = string
  default = "dev"
}

resource "random_pet" "bucket" {
  prefix = "shop-${var.environment}"
}

resource "local_file" "settings" {
  filename = "${path.module}/settings.json"
  content  = jsonencode({ bucket = random_pet.bucket.id })
}
```

## 3. Ask

Restart your AI client, open it in `~/forge-demo`, and ask:

> Use Forge. Check this Terraform project and show me the plan for dev. If it looks fine, ask me for approval, because I want to apply it.

Your client may ask whether it can use Forge's tools. In our run, Claude Code took 35 seconds and used these:

| Tool | Result |
|---|---|
| `terraform_validate` | Format, validation and TFLint passed |
| `security_scan` | No secrets or misconfiguration found |
| `terraform_plan` | 2 to create, nothing changed or destroyed |
| `request_approval` | A request that waits for you |

It ended with this, shortened here. Yours will be worded differently:

> The plan for dev looks fine: it creates 2 resources and changes or destroys nothing. I've requested your approval, and nothing has been applied.
>
> - **Lock file:** validation created `.terraform.lock.hcl`. Commit it so everyone uses the same provider versions.
> - **State:** there is no remote backend, so state stays on this machine. That's fine for a local trial, but not for anything shared.
>
> Review and approve in your own terminal (a "yes" here in the chat doesn't count).

## 4. Decide

Your client gives you a command with the number of the request. Run it in a terminal of your own:

```bash
.venv/bin/platform-agent approve ap-477929a2
```

It shows the environment, the exact command, the impact and the rollback. It also checks the plan file again. To approve, type the name of the environment, `dev`. Anything else leaves the request undecided. To refuse it, run the same command with `deny` instead of `approve`.

Nothing has changed yet. Approving prints the command, and you run it yourself. It ends like this:

```text
local_file.settings: Creation complete after 0s [id=0c6992c6ea0ad970093a2d6585ba868826c5fc52]

Apply complete! Resources: 2 added, 0 changed, 0 destroyed.
```

## 5. Close the loop

Tell your client:

> I applied it. Check that nothing is left to change.

Forge plans again and records the outcome as reported by you. The history stays on your computer, for every client you connected:

```bash
.venv/bin/platform-agent memory list
```

## Clean up

In `~/forge-demo`, run `terraform destroy`. If your terminal does not find `terraform`, see [Troubleshooting](Troubleshooting#terraform-command-not-found). Then delete the folder, and in the `Forge` folder run:

```bash
.venv/bin/platform-agent workspace remove ~/forge-demo
```

## Next

- See Forge [investigate a crashing pod](Example-Crashing-pod), or [plan and price a network](Example-AWS-network).
- Read [how approval works](How-approval-works), before you use it on something that matters.
- Approve a real project with `workspace add`, and start with something that only reads: *"Use Forge. Review this repository for security problems and single points of failure."*
- [Connect AWS, GCP, Azure, Prometheus or Splunk](https://github.com/pinguinul87/Forge#connect-clouds-prometheus-and-splunk), with credentials that can only read.
