Forge makes the AI coding client you already use, such as Claude Code or Codex, work like a careful platform engineer. It looks things up before acting, checks its work with real tools, and stops at the plan. **You** decide, and you run the change.

It is a local [MCP](https://modelcontextprotocol.io) server. It needs no API key of its own and sends no telemetry.

```mermaid
flowchart LR
    you([You]) -->|ask| client[Your AI client]
    client -->|shows a plan| decide{You approve in<br>your terminal}
    decide -->|you run it| change[The change]
    client <--> forge[Forge<br>on your machine]
    forge -->|checks and reads| systems[(Your code, clusters,<br>clouds and metrics)]
```

## What that looks like

A checkout pod keeps restarting after a release. You ask what is wrong, and 43 seconds later you read:

> **The new release can't start because it expects `DATABASE_URL`, but the ConfigMap now provides only `DB_URL`.** The two old 4.1.0 pods are still Ready, so I found no sign that customers are affected. They have no safety net, though: **if either one restarts, it will probably fail the same way.**

That is a real answer from a real cluster. Read [the whole case](Example-Crashing-pod), including why the obvious rollback would have been a trap.

## Where to go

| You want to | Read |
|---|---|
| Try it in ten minutes, without a cloud account | [Getting started](Getting-started) |
| See it work on an incident | [Example: a crashing pod](Example-Crashing-pod) |
| See it plan and price infrastructure | [Example: an AWS network](Example-AWS-network) |
| See it review a repository | [Example: a leaked secret](Example-Leaked-secret) |
| Know what it can do without you | [How approval works](How-approval-works) and [Security model](Security-model) |
| Teach it about your own systems | [Write your own runbook](Write-your-own-runbook) |
| Fix something that does not work | [Troubleshooting](Troubleshooting) |
| Look up a tool, a command or a limit | [README](https://github.com/pinguinul87/Forge#readme) |

## What it will not do

- **Apply changes.** No tool runs `terraform apply`, `kubectl apply` or anything like them.
- **Approve its own requests.** Approval happens in your terminal, with a command that refuses to run inside an AI client. [How approval works](How-approval-works) explains why.
- **Watch your client's own shell.** Forge cannot see it. You can [make the client ask first](https://github.com/pinguinul87/Forge#the-shell-of-your-client), and credentials that can only read are the limit that holds.

Checking a project can still mean running its code, for example a Terraform provider. Forge does that in a sandbox. [What runs code](https://github.com/pinguinul87/Forge#what-runs-code) lists every case.
