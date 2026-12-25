"""Docker: lint a Dockerfile, and optionally build, inspect and scan the image."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from platform_agent.security.workspace import resolve_inside
from platform_agent.tools.base_images import base_images, pin_options, resolve, unexpected
from platform_agent.tools.report import (
    Check,
    Finding,
    Report,
    ToolError,
    build_report,
    failure,
    not_installed,
    tail,
)
from platform_agent.tools.runner import Runner
from platform_agent.tools.security import lint_dockerfiles, scan_image

_PLATFORM = re.compile(r"[a-z0-9]+/[a-z0-9]+(/v\d)?")
_BUILD_TIMEOUT = 540


def validate(
    runner: Runner,
    cache: Path,
    directory: Path,
    dockerfile: str,
    build: bool,
    platform: str | None,
    tag: str,
    permit: Callable[[str, dict[str, str]], str | None],
) -> tuple[Report, str | None]:
    """Return the report and the ID of the image, if one was built.

    permit gets the Docker context and the digest of each base image. It returns None when the user approved the build
    with these, else what is missing.
    """
    file = resolve_inside(directory, dockerfile)
    lint, findings = lint_dockerfiles(runner, directory, [str(file.relative_to(directory.resolve()))])
    checks = [lint]
    if not build:
        detail = "Not requested. A build runs the commands in the Dockerfile."
        checks.append(Check(name="build", status="skipped", detail=detail))
        return build_report(checks, findings), None

    if platform and not _PLATFORM.fullmatch(platform):
        raise ToolError(f"{platform!r} is not a platform. Example: linux/amd64")
    docker_env = ("DOCKER_",)
    context = runner.run("docker", "context", "show", pass_env=docker_env).stdout.strip() or "unknown"
    notes = [f"Docker context: {context}"]
    images, syntax = base_images(file)
    digests = resolve(runner, [*images, *([syntax] if syntax and syntax not in images else [])])
    notes += [f"Base image: {name} is {digest}" for name, digest in digests.items()]
    if missing := permit(context, digests):
        checks.append(Check(name="build", status="skipped", detail=missing))
        return build_report(checks, findings, notes), None
    with TemporaryDirectory() as folder:
        metadata = Path(folder) / "metadata.json"
        run = runner.run(
            "docker",
            "build",
            "--progress=plain",
            "--pull",
            f"--file={file}",
            f"--tag={tag}",
            f"--metadata-file={metadata}",
            *pin_options(digests, syntax),
            *([f"--platform={platform}"] if platform else []),
            str(directory),
            cwd=directory,
            timeout=_BUILD_TIMEOUT,
            pass_env=docker_env,
            env={"DOCKER_BUILDKIT": "1", "BUILDX_METADATA_PROVENANCE": "min"},
        )
        others = unexpected(json.loads(metadata.read_text(encoding="utf-8")) if metadata.exists() else None, digests)
    if not run.ok:
        # A failing instruction is a problem in the project. Docker not running is not.
        broken = run.timed_out or "Cannot connect to the Docker daemon" in run.stderr or "docker API" in run.stderr
        checks.append(failure("build", run) if broken else Check(name="build", status="failed", detail=tail(run, 40)))
        return build_report(checks, findings, notes), None
    if others:
        detail = f"Built {tag} with images that were not approved: {', '.join(others)}. Do not use it."
        checks.append(Check(name="build", status="failed", detail=detail))
        return build_report(checks, findings, notes), None
    if others is None:
        notes.append("Docker did not report which base images it used, so they were requested by digest only.")
    checks.append(Check(name="build", status="passed", detail=f"Built {tag}"))
    notes.append(f"The image stays in the local Docker engine. To remove it: docker image rm {tag}")

    inspected = runner.run("docker", "image", "inspect", tag, pass_env=docker_env)
    if not inspected.ok:
        checks.append(failure("image", inspected))
        return build_report(checks, findings, notes), None
    image = json.loads(inspected.stdout)[0]
    problems = _image_problems(image, tag)
    findings += problems
    megabytes = image["Size"] / 1_000_000
    checks.append(
        Check(
            name="image",
            status="failed" if problems else "passed",
            detail=f"{megabytes:.0f} MB, {image['Os']}/{image['Architecture']}, "
            f"user {image['Config'].get('User') or 'root'}",
        )
    )
    if runner.find("trivy") is None:
        checks.append(not_installed("trivy"))
    else:
        scan, vulnerabilities = scan_image(runner, cache, tag)
        checks.append(scan)
        findings += vulnerabilities
    return build_report(checks, findings, notes), str(image["Id"])


def _image_problems(image: dict[str, Any], tag: str) -> list[Finding]:
    config = image["Config"]
    problems = []
    user = (config.get("User") or "").split(":")[0]
    if user in ("", "0", "root"):
        problems.append(("high", "runs-as-root", "The image runs as root. Set a numeric USER."))
    elif not user.isdigit():
        message = f"USER {user} is a name. Kubernetes runAsNonRoot needs a number."
        problems.append(("low", "non-numeric-user", message))
    entry = config.get("Entrypoint") or config.get("Cmd") or []
    if entry[:2] == ["/bin/sh", "-c"]:
        message = "The command runs in a shell, which does not pass on SIGTERM. Use the exec form."
        problems.append(("medium", "shell-form-command", message))
    names = [item.partition("=")[0] for item in config.get("Env") or []]
    if hidden := [name for name in names if re.search(r"password|secret|token|api_?key", name, re.IGNORECASE)]:
        message = f"Readable by anyone with the image: {', '.join(hidden)}"
        problems.append(("critical", "secret-in-environment", message))
    return [
        Finding(source="image", severity=severity, rule=rule, location=tag, message=message)
        for severity, rule, message in problems
    ]
