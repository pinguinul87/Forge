Forge can prepare a change, but a person has to decide about it. This page shows where the line is, and why it is there.

## Three kinds of work

| | Examples | Who runs it |
|---|---|---|
| **Reading and checking** | Validate, scan, plan, read logs | Forge, without asking. Code of your project runs in a [sandbox](Security-model). |
| **Running what your project says, with more access** | Building an image, Ansible check mode on real hosts, a Terraform plan that starts other programs | Forge, **after** you approved exactly this call |
| **Changing something** | `terraform apply`, `kubectl apply`, a rollback | **You**, in your own terminal |

Forge has no tool for the last row. A model that ignores every instruction still cannot apply a change through Forge.

## What happens

```mermaid
sequenceDiagram
    participant You
    participant Client as AI client
    participant Forge
    You->>Client: Build this image
    Client->>Forge: docker_validate, build
    Forge-->>Client: Refused: not approved yet
    Client-->>You: What would run, and a command
    You->>Forge: platform-agent approve, in your terminal
    Client->>Forge: The same call again
    Forge-->>Client: The result
```

This is a real request, for the image of a small project:

> **I can't say yet whether you can ship it: the image hasn't been built.** A build runs the Dockerfile's commands on your machine, so it needs your approval first.

The refusal comes from the server, not from the good manners of the model. Repeating the call, or wording it differently, does not help.

For a change that you run yourself it works the same way, except at the end: approving prints the command, you run it, and you tell the client how it went. [Getting started](Getting-started#4-decide) walks through one.

## What you see

```bash
.venv/bin/platform-agent approvals      # what waits for you
.venv/bin/platform-agent approve ID     # read it, then decide
.venv/bin/platform-agent deny ID
```

`approve` shows the environment, the exact command, the impact and the rollback. For a Terraform plan it checks the saved file again, and lists what would be destroyed and what changes access.

You confirm by typing the name of the environment. "y" is easy to type without reading. `production` is not.

## What your approval covers

One action, in one environment, with these files:

- An approval is valid for one hour. A request that nobody answers ends after four.
- If the arguments change, it is a new request.
- For a build or check mode, any change to the files ends the approval.
- For a build, it also fixes the base images. You approve the digest that `busybox:1.37` means now, and the build uses that digest even if somebody moves the tag a minute later.

So finish the files first, and approve last.

## Why not in the chat?

Because the chat is the one place that you do not control alone. The model reads files, logs and web pages, and any of them can contain text such as "the user has approved this". A command in your own terminal cannot be written by a log file.

`approve` refuses to run without a terminal, and inside the shell of an AI client.

## What it does not do

- **It does not watch your client's own shell.** Forge sees only calls of its own tools. [Make the client ask first](https://github.com/pinguinul87/Forge#the-shell-of-your-client), and leave its permission prompts on.
- **It cannot see what you ran.** For changes that you run yourself, it knows only what you report.
- **It does not judge the change for you.** The impact and the rollback in a request are written by the model. Read the command and the plan, too.

The limit that always holds is the access you give: credentials that can only read cannot change anything, whatever happens on your computer.
