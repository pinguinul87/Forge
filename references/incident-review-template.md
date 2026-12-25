---
name: incident-review-template
description: Template for an incident report, postmortem or root cause analysis, with impact, timeline, evidence, causes and follow-up actions.
---

# Incident review template

Fill it from recorded evidence: `agent_get_operation` returns the events and decisions of the investigation. Leave a field as **unknown** when there is no evidence for it. Describe systems and conditions, not people.

```markdown
# <service>: <what users experienced>

Status: draft | reviewed by <name>
Period: <start> to <end> UTC. Detected <time>, by <alert or person>.

## Impact
Who, how many, what they could not do. Error budget consumed: <result of error_budget, or unknown>.

## Timeline (UTC)
| Time | What happened | Evidence |
|---|---|---|
| | | query and period, commit, or event |

## Cause
Confirmed | Hypothesis: <one paragraph>
- Explains: <each symptom>
- Does not explain: <what remains>
- Ruled out: <hypothesis, and the check that excluded it>

## What contributed
Why the change was possible, why it was not caught, what delayed detection or recovery.

## What worked

## Actions
| Action | Prevents, detects or recovers faster | Owner | Date |
|---|---|---|---|
```

An action without an owner and a date is a wish. Prefer two that will be done to ten that will not.
