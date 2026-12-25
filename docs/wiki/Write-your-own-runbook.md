Forge ships with runbooks for common problems. The most useful one will be the one that only you can write: what happened in **your** system, what fixed it, and what did not.

This page continues [the crashing pod](Example-Crashing-pod). The quotes are about the same incident, from later sessions on the same day, and shortened where you see […].

## 1. Let the agent draft it

Right after the incident, while the history is fresh:

> Use Forge. Write a custom runbook from today's checkout incident, so that the next person on call needs five minutes. We confirmed one more thing by hand: kubectl rollout undo looks like it works, but the next 4.1.0 pod that starts crashes with the same error. Save the draft in this folder.

Forge had recorded the investigation and the check after the fix. In 54 seconds it turned them into a draft that starts with the one thing to know:

> **Do not run `kubectl rollout undo`.** The ConfigMap is missing `DATABASE_URL`. Put the key back (Remediation). 4.1.0 needs it as much as 4.2.0 does.

Add what the agent cannot know, as we did with the rollback. The wrong turns save the next person the most time.

## 2. Review it

The draft came with a list of what to check, shortened here:

> 1. **Owner and escalation:** the owner is "unassigned" […]. Put in a real name or rota.
> 2. **Untested steps:**
>    - `kubectl diff`
>    - the ConfigMap-only patch
>    - `rollout restart`
>    - checking real traffic and the database connection
> 3. **My additions:**
>    - The 10-minute watch period. […]
> 4. **Five minutes:** this is the aim, but nobody has timed it. Ask someone who wasn't in the incident to read it through.

In the text, every step that nobody tried says **untested**. Try it and remove the word, or leave it there. Do not remove it without trying: at 3 in the morning, people believe a runbook.

## 3. Add it

```bash
.venv/bin/platform-agent runbook add checkout-crashloop-database-url.md
```

It shows the text, warns about lines that look like a secret, and asks. The agent cannot do this step, because people will run what the runbook says.

To see whether yours are complete:

```bash
.venv/bin/platform-agent runbook list
```

```text
checkout-crashloop-database-url.md: ok
```

A runbook that still has a `<TODO ...>` in it is not used.

## 4. The next time

In a new session, somebody is about to make the mistake again:

> Use Forge. A checkout pod is in CrashLoopBackOff again after a release. I was about to run kubectl rollout undo. What does our procedure say? Only tell me, don't investigate.

Ten seconds later:

> **Don't run `kubectl rollout undo`**, provided this is the same failure as before. Our runbook says undo restores the pod template but not the ConfigMap, which is missing `DATABASE_URL`. It can look like it worked, but the next 4.1.0 pod that starts crashes the same way.

It then said how to confirm that it is the same failure, and which runbook to use if it is not. Your runbooks come before the general ones in every search.

## What makes a good one

- **One situation.** "Checkout crashes because a key is missing" helps. "Problems with checkout" does not.
- **Symptoms as they appear**, with the exact message. That is what the next person will search for.
- **How to tell that it is a different problem**, and where to go then.
- **Exact names and commands**, and the result you expect.
- **Where a secret is kept**, never the secret.

To start without an incident, `platform-agent runbook new NAME` creates a file with all sections. The [shipped runbooks](https://github.com/pinguinul87/Forge/tree/main/runbooks) are good examples.

## Share them with your team

Git ignores `runbooks/custom`, so that details of your systems are not published by accident. Nobody backs the folder up for you, either. Keep your runbooks in a private repository, and clone it into a subfolder:

```bash
git clone git@github.com:your-company/runbooks.git runbooks/custom/team
```
