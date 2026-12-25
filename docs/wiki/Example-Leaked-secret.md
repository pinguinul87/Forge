A team wants to open its repository to the public. Is that safe? This one was not, and the reason went further than one line of code.

It comes from a real run on 25 December 2026: Claude Code 2.1.358 with Claude Sonnet 5.6, on a small web application that we prepared with mistakes in it. Quotes are shortened where you see […].

## The question

> Use Forge. We want to make this repository public next week. Is it safe to do that? Don't change anything.

## The answer

It took 39 seconds:

> **No, it isn't safe to publish yet.** A Stripe API key with a live-key prefix (`sk_live_`) is written into `app/settings.py:5`, and it's committed (`463eabf`). I changed no files.

It names the place and the type of the key, and never its value. `security_scan` hides the value before the AI client sees the finding. That does not cover everything: this client then opened the file to understand it, and so its model did see the key. Treat a key that an agent may have read as one more reason to replace it.

## The order matters

Most people would delete the line and commit. Forge followed its [runbook for leaked secrets](https://github.com/pinguinul87/Forge/blob/main/runbooks/secret-leak-response.md), which starts elsewhere:

> 1. **Check the key in the Stripe dashboard.** […] Treat it as real until the account owner confirms otherwise.
> 2. **If it's real, revoke it and issue a new one now**, without waiting for next week. Then check Stripe's request logs for use you don't recognise.
> 3. **Take it out of the code.** Read it from the environment, as line 4 already does for `DATABASE_URL`.
> 4. **Take it out of history.** Deleting the line in a new commit leaves the key in `463eabf`. […]
> 5. **Check images you've already pushed.** `Dockerfile:3` copies everything, including `settings.py` and `.git`, and `deploy/release.sh` pushes the image to `shop/web`. Anyone who can pull those images can read the key. […]

The last step is the one that is easy to miss. No scanner reported it. It follows from reading three files together: the settings, the Dockerfile and the release script.

It also separated the blocker from the rest: old dependencies, a container that runs as root, and a missing license are worth fixing, but they are not the reason to wait.

## What it did not check

> - **History:** I didn't run a dedicated history scan. The reflog and object files show just the one commit.
> - **Outside this folder:** I didn't look at any hosted copy, forks, CI logs, pushed images or Stripe logs. […]

The first point is a limit of Forge: `security_scan` reads the files as they are now, not the Git history. Before you publish a repository, scan the history too, in your own terminal:

```bash
gitleaks git --redact .
```

If your terminal does not find `gitleaks`, see [Troubleshooting](Troubleshooting#terraform-command-not-found): the same fix applies.

## Try it on yours

> Use Forge. Review this repository for leaked secrets, vulnerable packages and misconfiguration. Don't change anything.
