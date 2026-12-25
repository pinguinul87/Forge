"""Image builds against a real Docker engine. Skipped when Docker is not running."""

import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

BASE = "mirror.gcr.io/library/busybox:1.37"
OLDER = "mirror.gcr.io/library/busybox:1.36"


def docker(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)


def docker_answers() -> bool:
    """Docker Desktop can be open while its engine does not answer; that must not stop the whole test run."""
    if shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode == 0
    except subprocess.TimeoutExpired:
        return False


pytestmark = [
    pytest.mark.anyio,
    pytest.mark.usefixtures("real_tools"),
    pytest.mark.skipif(not docker_answers(), reason="Docker is not running"),
]


@pytest.fixture(autouse=True)
def remove_images(operation: str) -> Iterator[None]:
    yield
    images = docker("images", "--quiet", f"platform-agent/{operation}").stdout.split()
    if images:
        docker("image", "rm", "--force", *images)


async def build(agent, workspace: Path, approve) -> dict:
    waiting = await agent("docker_validate", directory=str(workspace), build=True)
    assert {check["name"]: check["status"] for check in waiting["checks"]}["build"] == "skipped"
    approve()
    return await agent("docker_validate", directory=str(workspace), build=True)


async def test_good_image_passes(agent, workspace: Path, operation: str, approve) -> None:
    (workspace / "Dockerfile").write_text(f'FROM {BASE}\nUSER 10001\nENTRYPOINT ["sleep", "1"]\n')
    report = await build(agent, workspace, approve)
    statuses = {check["name"]: check["status"] for check in report["checks"]}
    assert (statuses["build"], statuses["image"]) == ("passed", "passed")
    assert statuses["trivy image"] in ("passed", "failed"), "the scan ran; its result depends on current advisories"
    record = await agent("agent_get_operation", operation_id=operation)
    assert any(item.startswith("sha256:") for item in record["events"][-1]["resources"])


async def test_unsafe_image_is_reported(agent, workspace: Path, approve) -> None:
    (workspace / "Dockerfile").write_text(f"FROM {BASE}\nENV API_TOKEN=abc\nCMD sleep 1\n")
    report = await build(agent, workspace, approve)
    rules = {finding["rule"] for finding in report["findings"]}
    assert {"runs-as-root", "shell-form-command", "secret-in-environment"} <= rules


async def test_failing_instruction_shows_its_error(agent, workspace: Path, approve) -> None:
    (workspace / "Dockerfile").write_text(f"FROM {BASE}\nRUN echo reason-xyz >&2; exit 7\n")
    report = await build(agent, workspace, approve)
    failed = next(check for check in report["checks"] if check["name"] == "build")
    assert failed["status"] == "failed"
    assert "reason-xyz" in failed["detail"]


@pytest.mark.security
async def test_build_uses_the_approved_image_even_if_the_tag_moved(
    agent, workspace: Path, approve, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registry is made to answer with an older image, and the build must use that one."""
    older = docker("buildx", "imagetools", "inspect", "--format={{.Manifest.Digest}}", OLDER).stdout.strip()
    monkeypatch.setattr("platform_agent.tools.docker.resolve", lambda runner, images: dict.fromkeys(images, older))
    (workspace / "Dockerfile").write_text(f"ARG V=1.37\nFROM {BASE.replace('1.37', '${V}')}\nRUN busybox | grep 1.36\n")
    report = await build(agent, workspace, approve)
    assert {check["name"]: check["status"] for check in report["checks"]}["build"] == "passed"
    assert f"Base image: {BASE} is {older}" in report["notes"]


@pytest.mark.security
async def test_an_image_that_was_not_approved_fails_the_build(
    agent, workspace: Path, approve, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If reading the Dockerfile ever misses an image, Docker's own account of the build shows it."""
    monkeypatch.setattr("platform_agent.tools.docker.base_images", lambda file: ([], None))
    (workspace / "Dockerfile").write_text(f"FROM {BASE}\nUSER 10001\n")
    report = await build(agent, workspace, approve)
    check = next(check for check in report["checks"] if check["name"] == "build")
    assert (check["status"], "not approved" in check["detail"]) == ("failed", True)
