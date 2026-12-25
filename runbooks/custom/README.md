# Custom runbooks

Put runbooks here that are specific to your systems, a situation or an incident. The agent finds them like the others, and shows them **before** the general ones.

```bash
.venv/bin/platform-agent runbook new checkout-queue-backlog   # creates a file here to fill in
.venv/bin/platform-agent runbook add draft.md                 # reviews a finished draft, then copies it here
.venv/bin/platform-agent runbook list                         # shows what is here and what needs fixing
```

- A runbook is used when every `<TODO ...>` is replaced. Changes work at once, without a restart.
- Name the place where a secret is kept, never the secret. What is written here goes to the model of your AI client.
- **Git ignores this folder**, except for this file, so that details of your systems are not published by accident. It also means that nobody backs it up for you. To share runbooks with your team, clone a private repository into a subfolder, such as `runbooks/custom/team/`.
