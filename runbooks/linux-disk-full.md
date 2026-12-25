---
name: linux-disk-full
description: Diagnose a Linux host, node or volume without free disk space or inodes, and free space without losing data.
---

# Disk full

## Symptoms

- `No space left on device`, services that stop writing, or a database in read-only mode.
- A Kubernetes node with `DiskPressure` and evicted pods.

## Prerequisites

- The host and mount point. What the host does, and who owns its data.

## Read-only checks

1. `df -h` and `df -i`. A disk can have space and no inodes.
2. Largest directories on that file system: `sudo du -xh --max-depth=2 <mount> | sort -h | tail -20`.
3. Deleted files that a process keeps open: `sudo lsof +L1`.
4. Growth over the last days, from metrics. Slow growth and a sudden jump have different causes.
5. Containers: `docker system df`, or `crictl images` on a node. Logs: `journalctl --disk-usage`.

## Diagnosis

| Finding | Cause |
|---|---|
| `du` finds far less than `df` | A deleted file still open, or data hidden under a mount point |
| Inodes at 100% | Millions of small files: sessions, mail or cache |
| Logs dominate | No rotation, or debug level |
| Database log files grow | Archiving fails, or a replication slot is abandoned |
| Images and layers dominate | No clean-up on the node, or a build machine |

## Remediation

With approval, from safest to riskiest:

1. Extend the volume and the file system. It works online on most clouds, and buys time.
2. Remove what can be made again: package cache, unused images, and journals with `journalctl --vacuum-size=<size>`.
3. For an open deleted file, restart or reload the process that holds it.
4. Move or compress old logs, after checking how long they must be kept.

Then remove the cause: rotation, limits, retention, or a larger disk.

## Risks

- Never delete a database's own log files, such as `pg_wal` or `binlog`. It destroys the database.
- `docker system prune --volumes` deletes data.
- Truncating a log during an incident destroys evidence. Copy it first.
- A cloud volume can be extended, never reduced.

## Rollback

Deleted files come back only from a backup. Confirm that one exists before step 4.

## Verification

- `df -h` and `df -i` show the free space agreed with the user, and the services write again.
- An alert exists on the forecast, such as `predict_linear` reaching zero within three days.
