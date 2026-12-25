"""Image builds against a real Docker engine. Skipped when Docker is not running."""

import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

BASE = "public.ecr.aws/docker/library/busybox:1.37"


def docker(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)


pytestmark = [
    pytest.mark.anyio,
    pytest.mark.usefixtures("real_tools"),
    pytest.mark.skipif(
        shutil.which("docker") is None or docker("info").returncode != 0, reason="Docker is not running"
    ),
]


@pytest.fixture(autouse=True)
def remove_images(operation: str) -> Iterator[None]:
    yield
    images = docker("images", "--quiet", f"platform-agent/{operation}").stdout.split()
    if images:
        docker("image", "rm", "--force", *images)


async def test_good_image_passes(agent, workspace: Path, operation: str) -> None:
    (workspace / "Dockerfile").write_text(f'FROM {BASE}\nUSER 10001\nENTRYPOINT ["sleep", "1"]\n')
    report = await agent("docker_validate", directory=str(workspace), build=True)
    statuses = {check["name"]: check["status"] for check in report["checks"]}
    assert (statuses["build"], statuses["image"]) == ("passed", "passed")
    assert statuses["trivy image"] in ("passed", "failed"), "the scan ran; its result depends on current advisories"
    record = await agent("agent_get_operation", operation_id=operation)
    assert any(item.startswith("sha256:") for item in record["events"][-1]["resources"])


async def test_unsafe_image_is_reported(agent, workspace: Path) -> None:
    (workspace / "Dockerfile").write_text(f"FROM {BASE}\nENV API_TOKEN=abc\nCMD sleep 1\n")
    report = await agent("docker_validate", directory=str(workspace), build=True)
    rules = {finding["rule"] for finding in report["findings"]}
    assert {"runs-as-root", "shell-form-command", "secret-in-environment"} <= rules


async def test_failing_instruction_shows_its_error(agent, workspace: Path) -> None:
    (workspace / "Dockerfile").write_text(f"FROM {BASE}\nRUN echo reason-xyz >&2; exit 7\n")
    report = await agent("docker_validate", directory=str(workspace), build=True)
    build = next(check for check in report["checks"] if check["name"] == "build")
    assert build["status"] == "failed"
    assert "reason-xyz" in build["detail"]
