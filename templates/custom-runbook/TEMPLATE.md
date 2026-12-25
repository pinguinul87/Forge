---
name: custom-runbook
description: Write a custom runbook for one situation or incident in the user's own systems, from what was done and confirmed. Post-incident procedure, lessons learned.
---

# Custom runbook

For a situation the shipped runbooks do not cover, or cover without the names, limits and commands of the user's own systems. A general procedure that fits everyone is not a custom runbook.

## Settle with the user

- Which situation it is for, and what it does not cover.
- Who owns it, and who must be called when it does not work.
- Which steps really happened and worked. Get them from `agent_get_operation` and from the user.

## Write

Fill in `runbook.md`, and replace every `<TODO ...>`. A runbook that still has one is not used.

- Someone who has never seen the system follows it at 3 in the morning: exact names, exact commands, expected results.
- Keep only steps that were tried. Mark anything else **untested**.
- Record the wrong turns as well. "Restarting does not help, because ..." saves the next person an hour.
- Name the place where a secret is kept, never the secret. Leave out customer data.
- Steps that change something still need approval each time. The runbook does not grant it.

## Hand over for review

Show the draft in full, or save it as a file in the workspace, named like the runbook. Then end the answer with two things:

1. What the user should check: every step marked untested, and everything you added yourself.
2. How to add it. The user saves the text as `<name>.md` and runs this in their own terminal, with the full path from `terminal_command` in `agent_get_guidance`:

   `platform-agent runbook add <name>.md`

It is found from the next search on, before the general runbooks. Leave the folder of custom runbooks to the user: a person decides what becomes a procedure.
