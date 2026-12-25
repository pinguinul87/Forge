"""Security scanners, with one result format.

Scanners run outside the scanned directory and ignore configuration files for them found there where
possible, because the repository being scanned should not decide what is reported. Checkov is not
used: it runs Python code named in a .checkov.yaml file of the scanned repository.
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from platform_agent.snapshot import list_files
from platform_agent.tools.report import (
    Check,
    Finding,
    Report,
    ToolError,
    build_report,
    failure,
    not_installed,
    parse_json,
    result_check,
)
from platform_agent.tools.runner import Runner

Result = tuple[Check, list[Finding]]
_LINT_SEVERITY = {"error": "error", "warning": "warning", "info": "info", "style": "info"}


def scan_directory(runner: Runner, cache: Path, directory: Path) -> Report:
    files = list_files(directory)
    notes = []
    if files is None:
        files = []
        notes.append("Too many files to list, so Dockerfiles and shell scripts were not linted.")
    dockerfiles = [name for name in files if is_dockerfile(name)]
    scripts = [name for name in files if name.endswith((".sh", ".bash"))]
    jobs: list[Callable[[], Result]] = [
        lambda: _secrets(runner, directory),
        lambda: _trivy(runner, cache, "trivy", ["fs", "--scanners=vuln,misconfig", str(directory)], directory),
    ]
    if dockerfiles:
        jobs.append(lambda: lint_dockerfiles(runner, directory, dockerfiles))
    if scripts:
        jobs.append(lambda: _shellcheck(runner, directory, scripts))
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(lambda job: job(), jobs))
    for name in (".gitleaks.toml", ".gitleaksignore"):
        if (directory / name).exists():
            notes.append(f"The repository's {name} can hide leaked secrets. Review what it allows.")
    return build_report([check for check, _ in results], [finding for _, found in results for finding in found], notes)


def scan_image(runner: Runner, cache: Path, image: str) -> Result:
    """Scan an image from the local Docker engine."""
    if image.startswith("-") or not image.strip():
        raise ToolError(f"{image!r} is not an image name.")
    endpoint = runner.run("docker", "context", "inspect", "--format={{.Endpoints.docker.Host}}", pass_env=("DOCKER_",))
    env = {"DOCKER_HOST": endpoint.stdout.strip()} if endpoint.ok and endpoint.stdout.strip() else {}
    args = ["image", "--image-src=docker", "--scanners=vuln", image]
    return _trivy(runner, cache, "trivy image", args, None, env)


def lint_dockerfiles(runner: Runner, directory: Path, names: list[str]) -> Result:
    if runner.find("hadolint") is None:
        return not_installed("hadolint"), []
    with TemporaryDirectory() as empty:
        paths = [str(directory / name) for name in names]
        run = runner.run("hadolint", "--format=json", *paths, cwd=Path(empty))
    return _lint_result("hadolint", run, directory, prefix="")


def is_dockerfile(name: str) -> bool:
    file = name.rsplit("/", 1)[-1]
    return file == "Dockerfile" or file.startswith("Dockerfile.") or file.endswith(".Dockerfile")


def _secrets(runner: Runner, directory: Path) -> Result:
    if runner.find("gitleaks") is None:
        return not_installed("gitleaks"), []
    with TemporaryDirectory() as empty:
        args = ["--redact=100", "--report-format=json", "--report-path=-", "--no-banner", "--exit-code=0"]
        run = runner.run("gitleaks", "dir", str(directory), *args, cwd=Path(empty), timeout=180)
    output = parse_json(run)
    if not run.ok or output is None:
        return failure("gitleaks", run), []
    findings = [
        Finding(
            source="gitleaks",
            severity="critical",
            rule=item["RuleID"],
            location=f"{_relative(item['File'], directory)}:{item['StartLine']}",
            message="Possible secret. Its value is hidden. If it is real, revoke it first.",
        )
        for item in output
    ]
    return result_check("gitleaks", findings), findings


def _trivy(
    runner: Runner,
    cache: Path,
    name: str,
    args: list[str],
    directory: Path | None,
    env: dict[str, str] | None = None,
) -> Result:
    if runner.find("trivy") is None:
        return not_installed("trivy"), []
    with TemporaryDirectory() as empty:
        run = runner.run(
            "trivy",
            *args[:-1],
            "--quiet",
            "--format=json",
            "--config=",
            "--ignorefile=",
            "--no-progress",
            f"--cache-dir={cache / 'trivy'}",
            args[-1],
            cwd=Path(empty),
            timeout=540,
            # An empty Docker configuration: the public databases need no registry credentials.
            env={"DOCKER_CONFIG": empty, **(env or {})},
        )
    output = parse_json(run)
    if not run.ok or output is None:
        return failure(name, run), []
    findings = []
    for result in output.get("Results") or []:
        target = _relative(result["Target"], directory) if directory else result["Target"]
        for item in result.get("Vulnerabilities") or []:
            fixed = item.get("FixedVersion")
            findings.append(
                Finding(
                    source=name,
                    severity=item["Severity"].lower(),
                    rule=item["VulnerabilityID"],
                    location=target,
                    message=f"{item['PkgName']} {item['InstalledVersion']}: {item.get('Title', '')} "
                    f"({f'fixed in {fixed}' if fixed else 'no fix available'})",
                )
            )
        for item in result.get("Misconfigurations") or []:
            line = item.get("CauseMetadata", {}).get("StartLine")
            findings.append(
                Finding(
                    source=name,
                    severity=item["Severity"].lower(),
                    rule=item["ID"],
                    location=f"{target}:{line}" if line else target,
                    message=f"{item['Title']}. {item.get('Resolution', '')}",
                )
            )
    return result_check(name, findings), findings


def _shellcheck(runner: Runner, directory: Path, names: list[str]) -> Result:
    if runner.find("shellcheck") is None:
        return not_installed("shellcheck"), []
    with TemporaryDirectory() as empty:
        paths = [str(directory / name) for name in names]
        run = runner.run("shellcheck", "--norc", "--format=json", *paths, cwd=Path(empty))
    return _lint_result("shellcheck", run, directory, prefix="SC")


def _lint_result(name: str, run: Any, directory: Path, prefix: str) -> Result:
    output = parse_json(run)
    if output is None:
        return failure(name, run), []
    findings = [
        Finding(
            source=name,
            severity=_LINT_SEVERITY.get(item["level"], item["level"]),
            rule=f"{prefix}{item['code']}",
            location=f"{_relative(item['file'], directory)}:{item['line']}",
            message=item["message"],
        )
        for item in output
    ]
    return result_check(name, findings), findings


def _relative(path: str, directory: Path) -> str:
    return path.removeprefix(f"{directory}/")
