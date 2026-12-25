An AI agent for infrastructure reads files that others wrote, and works next to your credentials. This page explains what Forge assumes, what it enforces, and where it stops. The complete list of limits is in the [README](https://github.com/pinguinul87/Forge#security-and-its-limits).

## What can go wrong

| Risk | What Forge does | What remains |
|---|---|---|
| The model misunderstands, or follows instructions hidden in a file or log | It has no tool that applies a change, and [approval happens outside the chat](How-approval-works) | Your client's own shell, which Forge does not see |
| A project is hostile, and checking it runs its code | Runs it in a sandbox, or refuses until you approve | A Terraform plan needs your cloud credentials, so its providers have them |
| A secret reaches the model or the history | Hides values that scanners and patterns recognise, and refuses to read Kubernetes Secrets | Patterns miss some. Your client can also open files itself. |
| It looks at the wrong account or cluster | You name the context, and `aws_identity` and similar tools show the account | You still have to read it |

## A hostile project

"Just checking" a playbook can run code: Ansible evaluates expressions in it before anything is applied. We wrote a playbook that looks harmless and starts a script during a syntax check. The script tried five things.

We ran the script on macOS, once directly and once from the playbook, through `ansible_validate`. The key and the tokens were fakes:

| The script tried to | Directly | Through Forge |
|---|---|---|
| Read `~/.ssh/id_ed25519` | Worked | Refused |
| Add a line to `~/.zshrc` | Worked | Refused |
| Install a Git hook in the project | Worked | Refused |
| Connect to a server on the internet | Worked | Refused |
| See tokens in the environment | Worked | Refused |

The operating system does the refusing: Seatbelt on macOS, bubblewrap on Linux. [Tests of the same kind](https://github.com/pinguinul87/Forge/blob/main/tests/integration/test_sandbox.py) run on both for every change to Forge. Where the sandbox does not work, the tools refuse to run instead of running without it.

`security_scan` goes further: it is designed not to run code of the project at all. For a repository you do not trust, start there.

## Where the sandbox ends

**`terraform_plan` has network access and your cloud credentials.** It has to: a plan asks the cloud what exists. The providers in the project could misuse both. So:

- Plans that start other programs, or use a provider that is not from HashiCorp, need [your approval](How-approval-works) first.
- That check recognises the documented ways to run something. It is not a proof that a project is harmless.
- **A role that can only read is what really limits the damage.** Give your client such a profile, and keep the credentials that can change things for your own terminal.

Image builds and Ansible check mode run outside the sandbox, after you approved the exact call.

## Your data

Forge itself sends no telemetry. What its tools return goes to the model of your AI client, under the terms you have with that provider. This includes log lines, resource names and addresses.

The history stays in `~/.platform-engineering-agent`, readable only by you. Terraform plan files in it contain secrets in plain text, as all plan files do. [Where your data is](https://github.com/pinguinul87/Forge#where-your-data-is) describes each file, and how to delete it.

## A sensible setup

1. Approve only the project folders you need, not a folder that contains everything.
2. Use a read-only role for each cloud, cluster and log system.
3. Add [the rules for your client's shell](https://github.com/pinguinul87/Forge#the-shell-of-your-client), and leave its permission prompts on.
4. Read the command before you approve it.

## Report a vulnerability

Found a way around any of this? [Report it privately](https://github.com/pinguinul87/Forge/security/advisories/new). You need a GitHub account, and only the maintainers see the report. Please do not open a public issue for it.

Say what you did, what happened, and on which system and version. Leave out real credentials and data of your own systems.
