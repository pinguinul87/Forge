"""Workspace boundaries: the agent only works in directories a human has approved."""

import shlex
from collections.abc import Iterable
from pathlib import Path

from platform_agent import COMMAND

_CREDENTIAL_DIRS = (".ssh", ".aws", ".azure", ".kube", ".gnupg", ".docker", ".config/gcloud")


class WorkspaceError(Exception):
    """The path is not usable as a workspace. The message is safe to show to the model."""


def _real_directory(path: str) -> Path:
    if not path or "\0" in path:
        raise WorkspaceError("A workspace path is required.")
    candidate = Path(path)
    if not candidate.is_absolute():
        raise WorkspaceError(f"Workspace must be an absolute path, got {path!r}.")
    resolved = candidate.resolve()
    if not resolved.is_dir():
        raise WorkspaceError(f"Workspace is not an existing directory: {path}")
    return resolved


def resolve_workspace(path: str, approved: Iterable[Path]) -> Path:
    """Return the real path if it lies inside an approved workspace, following symlinks first."""
    resolved = _real_directory(path)
    if any(resolved.is_relative_to(root.resolve()) for root in approved):
        return resolved
    raise WorkspaceError(
        f"{resolved} is not an approved workspace. Ask the user to approve it by running this in their "
        f"own terminal: {COMMAND} workspace add {shlex.quote(str(resolved))}"
    )


def resolve_inside(directory: Path, relative: str) -> Path:
    """Return an existing path below an already approved directory."""
    if not relative or "\0" in relative:
        raise WorkspaceError("A path is required.")
    resolved = (directory / relative).resolve()
    if not resolved.is_relative_to(directory.resolve()):
        raise WorkspaceError(f"{relative} is outside {directory}.")
    if not resolved.exists():
        raise WorkspaceError(f"{relative} does not exist in {directory}.")
    return resolved


def check_approvable(path: str, data_dir: Path) -> Path:
    """Validate a directory a human wants to approve, refusing ones that would remove the boundary."""
    resolved = _real_directory(path)
    home = Path.home().resolve()
    if home.is_relative_to(resolved):
        raise WorkspaceError(f"{resolved} is too broad. Approve a specific project directory instead.")
    data = data_dir.resolve()
    if resolved.is_relative_to(data) or data.is_relative_to(resolved):
        raise WorkspaceError(f"{resolved} overlaps the agent's own data directory ({data}).")
    for name in _CREDENTIAL_DIRS:
        if resolved.is_relative_to(home / name):
            raise WorkspaceError(f"{resolved} holds credentials and cannot be a workspace.")
    return resolved
