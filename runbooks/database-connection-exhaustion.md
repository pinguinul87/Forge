---
name: database-connection-exhaustion
description: Diagnose a PostgreSQL or MySQL database that refuses connections, with too many connections or clients waiting for a connection pool.
---

# Database connections exhausted

## Symptoms

- `FATAL: sorry, too many clients already`, `remaining connection slots are reserved`, or `Too many connections`.
- The application times out while it waits for its pool, and the database itself is hardly busy.

## Prerequisites

- The database, its engine and version, and a read-only account for the statistics views.
- The number of application instances, and the maximum pool size of each.

## Read-only checks

1. Connections over time against the limit: `aws_inspect` with `cloudwatch get-metric-data` for `DatabaseConnections`, or the exporter through `prometheus_query`.
2. What changed at the start of the rise: a release, scaling, a slow query, a failover.
3. PostgreSQL: `SELECT usename, application_name, state, count(*), max(now() - state_change) FROM pg_stat_activity GROUP BY 1, 2, 3 ORDER BY 4 DESC;`
4. MySQL: `SELECT user, command, count(*), max(time) FROM information_schema.processlist GROUP BY 1, 2;`
5. Add up instances × pool size, and include jobs, migrations and other services.

## Diagnosis

| Finding | Cause |
|---|---|
| Instances × pool size is above the limit | Pools too large, usually after scaling out |
| Many `idle in transaction` | The code keeps a transaction open during other work |
| Many `active`, all slow | Slow queries or a lock. Connections are the symptom. |
| Steady growth, never released | Connection leak in one application |
| Many short connections | No pool, common with functions |

## Remediation

With approval, in this order: roll back the release that started it; reduce the pool size or the number of instances; end sessions that are `idle in transaction`, by process ID; put a pooler such as PgBouncer or RDS Proxy in front. Raise the limit last.

## Risks

- Ending a session rolls back its transaction. Know which application it belongs to.
- Every PostgreSQL connection costs memory. A higher limit can end in an out-of-memory restart.
- `max_connections` needs a restart, which means downtime.
- Transaction pooling breaks session features, such as advisory locks and some prepared statements.

## Rollback

Restore the pool size or parameter group. Remove the pooler by restoring the old address.

## Verification

- Connections at peak stay below 80% of the limit, with the largest number of instances that scaling allows.
- An alert exists for that threshold, and for transactions open longer than a minute.
