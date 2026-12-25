"""The agent only works inside directories a human has approved."""

from pathlib import Path

import pytest

from platform_agent.security.workspace import WorkspaceError, check_approvable, resolve_workspace

pytestmark = pytest.mark.security


def test_approved_root_and_its_subdirectories_are_accepted(tmp_path: Path) -> None:
    project = tmp_path / "shop"
    (project / "infra").mkdir(parents=True)
    assert resolve_workspace(str(project), [project]) == project.resolve()
    assert resolve_workspace(str(project / "infra"), [project]) == (project / "infra").resolve()


def test_rejection_tells_the_human_how_to_approve(tmp_path: Path) -> None:
    (tmp_path / "other").mkdir()
    with pytest.raises(WorkspaceError, match=r"platform-agent'? workspace add"):
        resolve_workspace(str(tmp_path / "other"), [])


@pytest.mark.parametrize("escape", ["../secret", "infra/../../secret"])
def test_traversal_out_of_the_workspace_is_blocked(tmp_path: Path, escape: str) -> None:
    project = tmp_path / "shop"
    (project / "infra").mkdir(parents=True)
    (tmp_path / "secret").mkdir()
    with pytest.raises(WorkspaceError):
        resolve_workspace(f"{project}/{escape}", [project])


def test_symlink_out_of_the_workspace_is_blocked(tmp_path: Path) -> None:
    project = tmp_path / "shop"
    project.mkdir()
    (tmp_path / "secret").mkdir()
    (project / "link").symlink_to(tmp_path / "secret")
    with pytest.raises(WorkspaceError):
        resolve_workspace(str(project / "link"), [project])


def test_sibling_with_the_same_prefix_is_not_inside(tmp_path: Path) -> None:
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop-prod").mkdir()
    with pytest.raises(WorkspaceError):
        resolve_workspace(str(tmp_path / "shop-prod"), [tmp_path / "shop"])


@pytest.mark.parametrize("bad", ["relative/path", "", "/no/such/dir", "/tmp/\0x"])
def test_unusable_paths_are_rejected(bad: str) -> None:
    with pytest.raises(WorkspaceError):
        resolve_workspace(bad, [Path("/")])


def test_overly_broad_directories_cannot_be_approved(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    for too_broad in (Path("/"), Path.home(), Path.home().parent, data_dir, tmp_path):
        with pytest.raises(WorkspaceError):
            check_approvable(str(too_broad), data_dir)
