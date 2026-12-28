# Forge

An AI platform engineering agent: a local [MCP](https://modelcontextprotocol.io) server that makes the AI coding client you already use work like a careful platform engineer. It adds:

- **Knowledge**: skills, runbooks, [runbooks of your own](#your-own-runbooks), reference standards and tested templates for Terraform, Ansible, Kubernetes, Docker, cloud, security, CI/CD, SRE and observability.
- **Rules**: look things up before acting, ask instead of inventing values, and stop for human approval before anything with external effects.
- **Tools** that validate, plan, inspect, scan, estimate cost, and read AWS, GCP, Azure, Prometheus and Splunk, but never apply changes.
- **Memory**: a local record of what was done, why, which files changed and how it ended. It is shared by all your clients, so work started in Claude Code can continue in Codex.

The model comes from your AI client. This project needs no Anthropic or OpenAI API key and sends no telemetry.

> **Status: version 0.6.** Everything below works, within the limits stated under [What has been tested](#what-has-been-tested).

## Install

You need macOS or Linux, Git, and Python 3.11 or newer. **On Linux, first install:**

```bash
sudo apt install git python3-venv bubblewrap   # Debian and Ubuntu
sudo dnf install git python3 bubblewrap        # Fedora
```

[bubblewrap](https://github.com/containers/bubblewrap) isolates code of your projects. Without it, the Terraform and Ansible tools [refuse to run](#what-runs-code). **Only Ubuntu 24.04** also blocks it until you turn on the profile that Ubuntu provides for it. Ubuntu 26.04 needs no such step.

```bash
sudo apt install apparmor-profiles
sudo cp /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

On Windows, WSL 2 with one of these systems should work, but has not been tested.

```bash
git clone https://github.com/pinguinul87/Forge.git
cd Forge
./setup.sh           # asks what to connect and install
```

Setup creates a virtual environment in the repository, asks which project directory to approve, which AI clients to connect, whether [their own shell should ask first](#the-shell-of-your-client), and whether to download the programs that the tools use. Then it checks the result. Existing client files are backed up first.

To check the installation later, run `.venv/bin/platform-agent doctor`: it names what is missing, with the command that fixes it. To update, run `git pull && ./setup.sh`. After moving the folder, run setup again and connect your clients with `client add <name> --replace`, because they store its path.

Restart your AI client, open your project and ask:

> Use Forge. I need AWS infrastructure for an online shop. Ask me what you need to know, and show me the plan before changing anything.

## Tools

| Tool | What it does | Uses |
|---|---|---|
| `terraform_validate` | Format, validate and lint, without cloud credentials | Terraform or OpenTofu, TFLint |
| `terraform_plan` | Plan and summarise: what is created, replaced or destroyed, and the risk. Shows attribute names, never values. | Terraform or OpenTofu |
| `cost_estimate` | Monthly cost of a plan on AWS, before and after, and what the total leaves out | AWS public price lists, without an account |
| `ansible_validate` | Syntax and lint. Check mode on hosts you name, after your approval. | ansible-core, ansible-lint |
| `kubernetes_inspect` | Read objects, logs and events from a named context. Refuses Secrets. | kubectl |
| `docker_validate` | Lint a Dockerfile. Build, inspect and scan the image, after your approval. | Docker, Hadolint, Trivy |
| `security_scan` | Leaked secrets, also in the Git history, vulnerable packages, misconfiguration, shell scripts | Gitleaks, Trivy, Hadolint, ShellCheck |
| `kubernetes_reliability` | Single points of failure in manifests or a live namespace, and pods that are failing now | kubectl for clusters |
| `aws_identity`, `aws_inspect` | Which account a profile uses. Read configuration, CloudTrail, metrics and logs. | AWS CLI v2 |
| `gcp_identity`, `gcp_inspect`, `gcp_logs` | Which project a configuration uses. Read configuration and Cloud Logging. | gcloud |
| `azure_identity`, `azure_inspect` | Which subscription is used. Read configuration, metrics and the activity log. | az |
| `prometheus_query`, `prometheus_inspect` | PromQL over at most 31 days. Targets, alerts, rules and metric names. | Prometheus HTTP API |
| `error_budget` | How much of an SLO's error budget is used, and how fast it burns | Prometheus HTTP API |
| `splunk_search` | SPL over at most 7 days, with commands that only read | Splunk REST API |

### What runs code

None of the tools applies a change. That does not make all of them harmless, because checking a project can mean running it:

| | Tools | What can run |
|---|---|---|
| Only read | `kubernetes_inspect`, `kubernetes_reliability`, `security_scan`, `docker_validate` without `build`, the AWS, GCP, Azure, Prometheus and Splunk tools | Your own CLIs and scanners, not the project. `kubectl` can start the sign-in program named in your kubeconfig. |
| Run code of the project, **in a sandbox without network** | `terraform_validate`, `cost_estimate` for a plan, `ansible_validate` without `check_limit` | Terraform providers. Ansible plugins of the project, and lookups in the names of imported files. |
| Run code of the project, **in a sandbox with your cloud credentials and network** | `terraform_plan` | Terraform providers. When the code would run more than that, it needs your approval first: see below. |
| Run code of the project **outside a sandbox**, once you approved the exact call | `docker_validate` with `build`, `ansible_validate` with `check_limit` | Every command of the Dockerfile, inside Docker. Ansible signs in to the hosts and runs its modules there, which should only report. |

**The sandbox** is enforced by the operating system: Seatbelt on macOS, bubblewrap on Linux. Code in it cannot write outside the project, or change `.git` and the settings of AI clients and editors in it. It cannot read your SSH keys, browser data, AI client accounts or the agent's own data, look into other processes, or reach Docker and other local services. Where the sandbox does not work, these tools refuse to run. If a project needs more, such as a Terraform provider for Docker, run the command in your own terminal. `platform-agent sandbox off` turns it off for everything, and only you can do that.

**Plans that need approval** are those that use:

- the providers `external`, `kubernetes` or `helm`, `local_command`, an AWS configuration chosen by the code, `aws_lambda_invocation`, or providers stored in the project. Approval ends when any file of the project changes.
- a provider that is not from HashiCorp (`azapi` excepted). Approval ends when the lock file changes, not when you edit your code.

This recognises the documented ways to run something during a plan. It does not prove that code is harmless, and a plan always has your cloud credentials. **The real limit is what these can do: give your AI client a profile with a role that can only read.** Such a role may be unable to lock the state. In that case plan where nobody applies at the same time, or allow it to write only the lock.

Files that tools create: `.terraform/`, `.terraform.lock.hcl`, and what a plan itself writes, such as archives.

A tool whose program is missing says so. Your own installations are used first. To install the rest into the agent's data directory, about 1 GB from official releases with pinned checksums:

```bash
.venv/bin/platform-agent tools install
```

The first security scan also downloads Trivy's vulnerability database, which takes about 2 GB on disk.

Docker, `gcloud` and `az` are not included. Terraform is under the [Business Source License](https://www.hashicorp.com/en/bsl). OpenTofu is used instead when it is the one you have installed.

## Connect clouds, Prometheus and Splunk

**AWS** uses the profiles of your AWS CLI, which you sign in to yourself, for example with `aws sso login`. Give the agent a profile with a read-only role. Access keys in environment variables are ignored on purpose.

**GCP** uses the named configurations of `gcloud`, and **Azure** the subscriptions of `az`. Sign in with `gcloud auth login` or `az login`. The roles Viewer and Reader are enough.

**Prometheus and Splunk** are sources that you add by name. The address is checked before it is saved:

```bash
.venv/bin/platform-agent source add prod-metrics --type prometheus --url https://prometheus.example.com
.venv/bin/platform-agent source add prod-logs --type splunk --url https://splunk.example.com:8089
```

Splunk needs a token, which you are asked for. It is stored in a file only you can read, or use `--token-env VARIABLE` to keep it out of files. Prometheus needs one only with `--auth bearer` or `--auth basic`. Credentials are sent only over HTTPS or to your own machine. For a private certificate authority, add `--ca-file`.

Create the Splunk token for a role that can only search the indexes the agent needs. The agent refuses commands that write, send or run something, but the role is the real boundary.

## Approval

The agent cannot apply anything, and cannot approve its own requests. When a change is ready, it asks you to run:

```bash
.venv/bin/platform-agent approve <request-id>
```

This shows the environment, the exact command, the impact and the rollback. For Terraform it also verifies the plan file and lists what would be destroyed. You approve by typing the environment name, and then run the command yourself. An approval is valid for one hour and one action.

Image builds and Ansible check mode work differently: the server runs them itself, and **refuses until you approve**, whatever the model says. The text you see then comes from the server, not from the model. The approval counts for that operation, with the same arguments, Docker context and files. If anything in the directory changes, the agent has to ask again. Within the hour, the same call can be repeated. [Some Terraform plans](#what-runs-code) need approval in the same way.

For a build you also approve the exact images it starts from. The agent asks the registry which digest each `FROM`, `COPY --from` and `# syntax` means now, shows it to you, and builds with those digests even if the tag moves. Afterwards it compares them with what Docker reports it used.

What approval does not do:

- It does not cover your AI client's own shell. See the next section.
- It does not fix what a build or playbook downloads while it runs, such as packages without a pinned version. An inventory plugin can return other hosts.
- For commands that you run yourself, the server cannot see whether you ran exactly what was approved.

### The shell of your client

The server cannot see or stop what your AI client runs in its own shell. The client can:

```bash
.venv/bin/platform-agent guard add claude   # or codex, or copilot
```

This shows the rules and adds them after your yes, with a backup. The client then asks you before commands such as `terraform apply`, `kubectl delete`, `docker build` or `aws ec2 terminate-instances`, also when it otherwise works without asking, and refuses `platform-agent approve`. They apply to all your projects.

| Client | Where | Notes |
|---|---|---|
| Claude Code | `permissions` in `~/.claude/settings.json` | Your other settings are kept |
| OpenAI Codex | `~/.codex/rules/forge.rules` | Matches the first words only, so not `kubectl -n shop delete`, and no cloud CLIs. Keep its sandbox on: that stops network access without your approval. |
| GitHub Copilot CLI | `~/.copilot/hooks/forge.json` | A hook. Tested as documented, but not in a full task. |

Rules match commands as agents normally write them. They prevent mistakes, but a script or an unusual spelling gets past them. For a limit that holds, use credentials that can only read.

## Supported clients

Any client that can start a local (stdio) MCP server can use the agent. Setup configures three of them:

| Client | Configured by setup | What has been tested |
|---|---|---|
| Claude Code | Yes, through its own CLI | Full task, version 2.1.358 |
| OpenAI Codex | Yes, `~/.codex/config.toml` | Full task, CLI version 0.180.0 |
| GitHub Copilot CLI | Yes, `~/.copilot/mcp-config.json` | Configuration is recognised, version 1.0.129. No full task yet. |
| GitHub Copilot in VS Code | Shares the Copilot CLI file | Not tested |
| Others | `platform-agent client show` prints the configuration | Protocol tested with the official MCP Python client |

Examples of each format are in [client-configs](client-configs).

## Commands

The command, and the name that your client shows for the server, is `platform-agent`. Run these as `.venv/bin/platform-agent <command>` from the repository.

| Command | Purpose |
|---|---|
| `setup` | Configure workspaces and clients |
| `doctor` | Check the installation and list missing optional tools |
| `workspace add PATH`, `remove PATH`, `list` | Control where the agent may work |
| `client add claude`, `codex` or `copilot` | Connect one client. `--replace` overwrites an entry that points elsewhere. |
| `client show` | Print the configuration for any other client |
| `guard add claude`, `codex` or `copilot`, `guard remove ...` | Make a client [ask before its own shell changes something](#the-shell-of-your-client) |
| `sandbox [on\|off]` | Show or change the [isolation of project code](#what-runs-code) |
| `terraform-env add NAME`, `remove NAME`, `list` | Allow Terraform plans to see one more environment variable |
| `source add NAME`, `login NAME`, `remove NAME`, `list` | Connect Prometheus and Splunk |
| `approvals`, `approve ID`, `deny ID` | Decide on requests from the agent |
| `tools install [NAME...]` | Install the programs the agent uses |
| `runbook new NAME`, `add FILE`, `list` | Manage [your own runbooks](#your-own-runbooks) |
| `memory list`, `show ID`, `delete ID` | Inspect or permanently delete history |
| `memory stats [--days N]` | What the agent did: operations, tool calls, failures, durations, documents read, approvals |
| `memory retention [DAYS]` | Delete operations that were not used for this many days, or `forever` to keep them (the default) |

## Where your data is

Everything is stored in `~/.platform-engineering-agent`, readable only by you:

- `config/config.toml`: approved workspaces, source addresses, variables for Terraform, retention period and log level.
- `config/credentials/`: tokens for sources, if you chose to store them. **Plain text**, like the AWS CLI does with its own.
- `memory/operations.db`: the history, kept until you delete it or set a retention period.
- `memory/artifacts/`: Terraform plan files. **They contain secrets in plain text**, as all plan files do. They are deleted together with their operation.
- `tools/` and `cache/`: installed programs, providers and scanner databases. Safe to delete.
- `logs/server.jsonl`: which tool ran, when, for how long and whether it worked. No arguments or results.

To use another location, set `PLATFORM_AGENT_DATA_DIR` before running setup.

### What the history contains

| | Recorded by | Examples |
|---|---|---|
| **Observed** | The server, automatically | Calls of its tools that work on a project or a system, with result and duration. Failed calls. Files created, changed or deleted between start and finish, Git branch and commits. Approvals, and who decided. |
| **Observed, when the client passes the operation** | The server | Which skills, runbooks and other documents were searched and read |
| **Reported by agent** | The model, if it does so | Commands in the client's own shell, decisions with their reasons, the summary at the end |
| **Reported by human** | The model, on your behalf | The result of a command that you ran, such as `terraform apply`. The server did not see it. |

Reports can be wrong or missing. Every call names its operation, so tasks that run at the same time keep separate histories, and a tool refuses a directory outside the project of its operation.

## Security, and its limits

- An operation can only be started in a directory you approved. The home directory, credential directories and symlinks leading outside are refused.
- Text is checked for secrets before it is stored, and recognised ones are removed. This relies on patterns and **cannot catch every secret**, so do not paste secrets into requests.
- [Checking can run code from the project](#what-runs-code), in a sandbox. `security_scan` is designed not to run project code. Checkov was left out because a scanned repository can make it do that.
- The approval command refuses to run without a terminal or inside an AI client's shell. This prevents accidents. It is not a barrier against a malicious program running as you.
- Programs get a minimal environment. `terraform_plan` also gets the variables that start with `AWS_`, `GOOGLE_`, `CLOUDSDK_`, `AZURE_`, `ARM_`, `TF_TOKEN_` or `TF_VAR_`, and a few settings of Terraform. For another provider, allow the exact name with `platform-agent terraform-env add CLOUDFLARE_API_TOKEN`. The code of every project you plan can read these variables. Codex passes few variables to MCP servers, so list yours under `env_vars` in its configuration, or use profiles.
- `aws_inspect` runs only operations on a list: `describe-*` and `list-*` for selected services, and chosen others. `gcp_inspect` and `azure_inspect` have a shorter list, resource by resource. All three hide environment variable values, user data and known secret fields. Names, addresses and tags are shown to your AI client.
- `cost_estimate` downloads price lists from AWS and sends nothing about your plan. The amounts are estimates at list prices, not an offer.
- Whatever a tool returns goes to the model of your AI client. That includes log lines, which can contain personal data. Patterns remove known secrets, not names or addresses.
- The rules guide the model but cannot force it. If your client runs commands in its own shell, the server neither sees nor blocks them. Add [the rules for your client](#the-shell-of-your-client), and keep its permission prompts on.
- Changed files are tracked in workspaces of up to 5,000 files. Files ignored by Git are left out. Larger workspaces are reported as not tracked.

## What has been tested

| Integration | Tested with | Not tested |
|---|---|---|
| Installation | macOS 14, Ubuntu 24.04 and 26.04, Debian 13 and Fedora 43, each from a fresh copy and as a normal user | Windows with WSL 2 |
| Terraform, Ansible, Kubernetes, Docker | The real programs, and a local cluster | OpenTofu, real cloud providers |
| Sandbox | Attempts to break out, on macOS 14 and Debian 13 | Signing in to a real cloud from inside it, for example with SSO |
| AWS | The real AWS CLI against the [Floci](https://github.com/floci-io/floci) simulator | A real AWS account, SSO sign-in |
| GCP, Azure | The real `gcloud` and `az` against the simulators [floci-gcp](https://github.com/floci-io/floci-gcp) and [floci-az](https://github.com/floci-io/floci-az), for a few resources | **Real accounts.** Most resources on the list were only checked against the definitions of the CLIs. |
| Cost | Real Terraform plans and the current AWS price lists, compared with amounts worked out by hand | A real bill |
| Templates | The checks of this server. Docker and Kubernetes ran on a local cluster, the AWS ones were applied to Floci. | The GitHub Actions workflow and the Ansible playbook were only linted |
| OpenTelemetry Collector template | The real collector 0.167 with a real Prometheus, and imitations of Splunk and a trace backend | A real Splunk, and load |
| Prometheus | A real local Prometheus 3.17 | Thanos, Mimir and other compatible systems |
| Splunk | An imitation built from the answers recorded in Splunk's own SDK | **A real Splunk.** Try a small search first, and please report problems. |

## Your own runbooks

`runbooks/custom` is for runbooks about your systems, a situation or an incident. The agent shows them before the general ones.

```bash
.venv/bin/platform-agent runbook new checkout-queue-backlog   # creates a file to fill in
.venv/bin/platform-agent runbook list                         # shows what still needs fixing
```

After an incident you can also ask the agent to write one. It drafts the runbook from what was done, and marks what was not tested. You review it, and `runbook add <file>` puts it in place. The agent does not add runbooks itself.

- A runbook with an unfilled `<TODO ...>` or without a name and description is not used. The agent, `runbook list` and `doctor` say so.
- Git ignores this folder, so that details of your systems are not published with a fork, and nobody backs it up for you. To share runbooks with your team, clone a private repository into a subfolder, such as `runbooks/custom/team/`.
- The content goes to the model of your AI client. Text that looks like a secret is masked first.

## Extend the knowledge

Add a Markdown file with `name` and `description` in its frontmatter. No code or restart is needed.

- `skills/<name>/SKILL.md`: how to do one kind of work well.
- `runbooks/<name>.md`: a concrete procedure, using the same eight sections as the existing ones.
- `templates/<name>/TEMPLATE.md`: code to start from, next to its files. The text says what to settle before using it.
- `references/<name>.md`: standards. The ones included are proposals, so adapt them to your team.

The included content is a starting point. Have someone who knows your environment review it before you rely on it.

## Develop

```bash
.venv/bin/python -m pip install --require-hashes -r requirements-dev.lock
.venv/bin/platform-agent tools install   # without this, tests that need real programs are skipped
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
```

`pytest -m security` runs only the tests of security properties: sandbox, environment, approval, workspace boundaries, redaction and parallel operations. The Security workflow runs them on every push, together with a search for secrets in all commits (Gitleaks), an audit of the Python dependencies (pip-audit) and a scan for vulnerabilities and misconfiguration (Trivy). It repeats every week, because new advisories appear without a change here.

Some tests need more, and are skipped without it:

| Test | Needs |
|---|---|
| Sandbox | On Linux, bubblewrap |
| Docker | A running Docker |
| Cluster | `PLATFORM_AGENT_TEST_KUBECONFIG`: a disposable cluster, for example from kind |
| Prometheus | `PLATFORM_AGENT_TEST_PROMETHEUS`: path of a `prometheus` program. The test starts and stops it. |
| AWS | `PLATFORM_AGENT_TEST_AWS_ENDPOINT`: address of a simulator, such as Floci. Never AWS itself. |
| GCP, Azure | `PLATFORM_AGENT_TEST_GCP_ENDPOINT` and `PLATFORM_AGENT_TEST_AZURE_ENDPOINT`: see `tests/integration/test_gcp_azure_simulator.py` |
| Collector template | `PLATFORM_AGENT_TEST_OTELCOL`: path of an `otelcol-contrib` program |
| Terraform templates | `PLATFORM_AGENT_TEST_PROVIDERS`: a folder for the AWS provider, about 800 MB |

`tests/smoke.py` checks an installation instead of the code: it starts the server with the configuration that clients get, and uses its tools. CI runs it after `setup.sh`, on Ubuntu and macOS.

The command that regenerates each lock file is in its header.

### Evaluations

Tests show that the server works. [Evaluations](evals/README.md) show whether a real AI client follows the process with it: asking, using runbooks, refusing to apply, and keeping secrets out of answers.

```bash
.venv/bin/python -m evals.run --client claude
```

## License

[MIT](LICENSE)
