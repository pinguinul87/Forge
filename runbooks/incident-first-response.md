---
name: incident-first-response
description: First response to a production incident or outage, covering impact, severity, mitigation, communication and evidence.
---

# Incident first response

## Symptoms

- Users are affected, or an alert says they soon will be: outage, high error rate, high latency, data loss, or suspected intrusion.

## Prerequisites

- One person leads and decides. The agent gathers evidence and proposes actions.
- The team's own severity levels and escalation contacts. Ask if they are not documented.

## Read-only checks

1. **Impact**: who is affected, since when, how badly, and whether it is getting worse.
2. **Changes**: deployments, configuration, feature flags, infrastructure and certificates in the hours before the start.
3. **Scope**: one endpoint, version, zone or customer, or everything.
4. **Dependencies**: database, DNS, identity provider, cloud status page.
5. **Saturation**: CPU, memory, connections, disk and queues.

Write down times in UTC and the query behind each observation. To find the cause step by step, continue with `runbooks/incident-investigation.md`.

## Diagnosis

Keep a short list of hypotheses. For each, state the evidence for, the evidence against, and the quickest check that would rule it out. Correlation with a deployment is a strong hint but not proof.

## Remediation

Restore service first. In order of preference, each with approval:

1. Roll back the recent change or turn off the feature flag.
2. Move traffic away from the failing zone or version.
3. Add capacity or shed load.
4. Restart, after saving logs and memory state.

Make one change at a time and wait for its effect. For a suspected intrusion, isolate the system without deleting it, preserve evidence, and escalate to security before anything else.

## Risks

- Several simultaneous changes hide which one worked, or what made it worse.
- Restarting destroys evidence.
- Failing over a database can lose recent writes.

## Rollback

For every mitigation, note how to undo it before doing it. Temporary measures get an owner and an end date.

## Verification

- User-facing indicators are normal for a period agreed with the lead, not only a cleared alert.
- The user is told what is confirmed, what is still a hypothesis, and what was changed.
- A follow-up review is planned, following the root cause section of `skills/sre/SKILL.md`.
