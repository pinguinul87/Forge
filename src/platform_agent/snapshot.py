"""Detect which files changed in a workspace during an operation.

The AI client edits files directly, not through this server, so changes are found by comparing
content fingerprints taken at the start and at the end. Contents are never stored.
"""

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

MAX_FILES = 5_000
_HASH_LIMIT = 5 * 1024 * 1024
_SKIPPED_DIRS = {".git", ".terraform", ".venv", "venv", "node_modules", "__pycache__", ".tox", ".cache"}

Snapshot = dict[str, str]


class FileChange(BaseModel):
    path: str
    change: Literal["created", "modified", "deleted"]


class GitInfo(BaseModel):
    repository: str | None = None
    branch: str | None = None
    commit: str | None = None


def take_snapshot(workspace: Path) -> Snapshot | None:
    """Map each file to a fingerprint, or return None when the workspace cannot be tracked."""
    paths = list_files(workspace)
    if paths is None:
        return None
    return {path: mark for path in paths if (mark := _fingerprint(workspace / path)) is not None}


def list_files(workspace: Path) -> list[str] | None:
    """List files that belong to the project, or return None when there are too many."""
    paths = _git_files(workspace)
    if paths is None:
        paths = _walk(workspace)
    return paths if paths is not None and len(paths) <= MAX_FILES else None


def compare(workspace: Path, before: Snapshot, after: Snapshot) -> list[FileChange]:
    changes = []
    for path in sorted(before.keys() | after.keys()):
        if path not in before:
            changes.append(FileChange(path=path, change="created"))
        elif path not in after:
            # A file can leave the listing because it became ignored. Only report real deletions.
            if not os.path.lexists(workspace / path):
                changes.append(FileChange(path=path, change="deleted"))
        elif before[path] != after[path]:
            changes.append(FileChange(path=path, change="modified"))
    return changes


def git_info(workspace: Path) -> GitInfo:
    return GitInfo(
        repository=git(workspace, "config", "--get", "remote.origin.url") or None,
        branch=git(workspace, "symbolic-ref", "--short", "-q", "HEAD") or None,
        commit=git(workspace, "rev-parse", "--verify", "-q", "HEAD") or None,
    )


def git(workspace: Path, *args: str) -> str | None:
    """Ask Git about a repository. Returns None when it fails.

    The repository is untrusted, and its own configuration must not be able to start programs. That holds for
    commands that only list things. Commands that show changes, such as log -p, can start many more.
    """
    command = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", *args]
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        result = subprocess.run(
            command,
            cwd=workspace,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return os.fsdecode(result.stdout).strip("\n")


def _git_files(workspace: Path) -> list[str] | None:
    if git(workspace, "rev-parse", "--is-inside-work-tree") != "true":
        return None
    listing = git(workspace, "ls-files", "-z", "--cached", "--others", "--exclude-standard") or ""
    return list(dict.fromkeys(path for path in listing.split("\0") if path))


def _walk(workspace: Path) -> list[str] | None:
    paths: list[str] = []
    for folder, directories, files in os.walk(workspace):
        directories[:] = [name for name in directories if name not in _SKIPPED_DIRS]
        paths += [(Path(folder) / name).relative_to(workspace).as_posix() for name in files]
        if len(paths) > MAX_FILES:
            return None
    return paths


def _fingerprint(path: Path) -> str | None:
    try:
        if path.is_symlink():
            return f"link:{path.readlink()}"
        if not path.is_file():
            return None
        stat = path.stat()
        if stat.st_size > _HASH_LIMIT:
            return f"stat:{stat.st_size}:{stat.st_mtime_ns}"
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "unreadable"
