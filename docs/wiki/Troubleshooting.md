Start with this, from the `Forge` folder:

```bash
.venv/bin/platform-agent doctor
```

It starts the server the way your client does, checks each part, and prints the command that fixes what it finds. The sections below are for what remains.

## Installing

### "Python could not create a virtual environment"

Debian and Ubuntu keep a part of Python in a separate package. Install it and run setup again, which replaces the incomplete environment:

```bash
sudo apt install python3-venv
./setup.sh
```

### "Terraform and Ansible checks will not run, because …"

On Linux, Forge isolates the code of your projects with bubblewrap. Either it is not installed, or Ubuntu 24.04 blocks it. The message contains the commands for your case, and [Install](https://github.com/pinguinul87/Forge#install) explains them.

`platform-agent sandbox off` makes the message go away too, but then code of a project can do anything that you can do. Use it only for projects you trust.

## Your client does not see Forge

**Restart it first.** A client reads its configuration when it starts. Look for a server called `platform-agent`, not Forge.

If it is not there, look at the client's line in `doctor`:

| `doctor` says | Do this |
|---|---|
| `Not configured` | `.venv/bin/platform-agent client add claude`, or `codex`, or `copilot` |
| `Points to a different installation` | You moved or cloned the folder again. Repeat the command with `--replace`. |
| `Long-running tools will be cut off` | Run the command it shows. Codex otherwise stops waiting too early. |

For another client, `client show` prints the configuration to paste.

## While you work

### "… is not an approved workspace"

Forge works only in folders that you approved. Run the command from the message, with the folder of your **project**:

```bash
.venv/bin/platform-agent workspace add ~/code/shop
```

Your home folder and folders with credentials are refused on purpose.

### "… is not installed", or a check that was `skipped`

The program behind that check is missing. A skipped check did not run, and Forge never counts it as passed. To install one program, or all of them:

```bash
.venv/bin/platform-agent tools install trivy
.venv/bin/platform-agent tools install
```

Docker, `gcloud` and `az` are not included. Install those yourself.

### terraform: command not found

You approved a plan, and your terminal does not know `terraform`. Forge downloaded it into its own folder, which is not on your `PATH`. For this terminal:

```bash
export PATH="$PATH:$HOME/.platform-engineering-agent/tools/bin"
```

The same goes for `kubectl` and the other programs that Forge installed.

### "Name one of the configured contexts: none are configured"

Forge found no Kubernetes configuration. If `kubectl config get-contexts` works in your terminal, you probably set `KUBECONFIG` there, and the client was started without it. Start the client from that terminal, or add `KUBECONFIG` to the environment of the server in the client's configuration.

### Terraform does not find credentials

A plan sees the variables of AWS, GCP and Azure, and those that start with `TF_VAR_`. Allow another one by its exact name:

```bash
.venv/bin/platform-agent terraform-env add CLOUDFLARE_API_TOKEN
```

Codex passes few variables on, so list yours under `env_vars` in its configuration, or use profiles.

### An approval no longer counts

A request waits for four hours, and an approval is valid for one. For what Forge runs itself, such as an image build, any change to the files ends it as well. Ask the agent to request approval again.

### The first security scan is slow

Trivy downloads its vulnerability database, which takes about 2 GB on disk. Later scans reuse it.

## Still stuck

[Open an issue](https://github.com/pinguinul87/Forge/issues/new) with:

- your system, for example Ubuntu 24.04, and your AI client with its version,
- the output of `platform-agent --version` and `platform-agent doctor`,
- the exact message.

`doctor` prints folder names, which can include your user name, and the names of your sources. Read it before you post it. For a crash, `~/.platform-engineering-agent/logs/server.jsonl` shows which tool failed and when, without arguments or results.
