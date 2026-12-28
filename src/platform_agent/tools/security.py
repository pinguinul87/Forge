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

from platform_agent.snapshot import git, list_files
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
_GITLEAKS = ("--redact=100", "--report-format=json", "--report-path=-", "--no-banner", "--exit-code=0")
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
        lambda: _history(runner, directory),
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
    if git(directory, "rev-parse", "--is-shallow-repository") == "true":
        notes.append("This is a shallow clone, so its older commits were not checked for secrets.")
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
        run = runner.run("gitleaks", "dir", str(directory), *_GITLEAKS, cwd=Path(empty), timeout=180)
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


def _history(runner: Runner, directory: Path) -> Result:
    """Look for secrets in the changes of every commit, also those that were deleted later.

    Gitleaks starts git log -p, which can run programs named in the configuration of the repository, and leaves out
    the files its attributes mark as binary. So Git gets an empty repository, which borrows only the commits.
    """
    name = "gitleaks history"
    if runner.find("gitleaks") is None:
        return not_installed("gitleaks").model_copy(update={"name": name}), []
    objects = git(directory, "rev-parse", "--git-path", "objects")
    refs = git(directory, "for-each-ref", "--format=%(objectname)")
    if objects is None or refs is None:
        if any((folder / ".git").exists() for folder in (directory, *directory.parents)):
            return Check(name=name, status="error", detail="Git could not read the repository."), []
        return Check(name=name, status="skipped", detail="Not in a Git repository, so there is no history."), []
    # Every branch, tag and stash, and the current commit, which may be on none of them.
    commits = [*refs.split(), *(git(directory, "rev-parse", "--verify", "-q", "HEAD") or "").split()]
    if not commits:
        return Check(name=name, status="skipped", detail="The Git repository has no commits."), []
    shallow = directory / (git(directory, "rev-parse", "--git-path", "shallow") or "shallow")
    settings = [f"--gitleaks-ignore-path={directory}"]
    if (directory / ".gitleaks.toml").is_file():
        settings.append(f"--config={directory / '.gitleaks.toml'}")
    with TemporaryDirectory() as temporary:
        home, repository = Path(temporary, "home"), Path(temporary, "repository")
        home.mkdir()
        (repository / "refs").mkdir(parents=True)
        (repository / "HEAD").write_text("ref: refs/heads/none\n")
        extension = "[extensions]\n\tobjectFormat = sha256\n" if len(commits[0]) == 64 else ""
        (repository / "config").write_text(
            f"[core]\n\trepositoryformatversion = {1 if extension else 0}\n\tbare = true\n{extension}"
        )
        packed = [f"{commit} refs/scan/{number}\n" for number, commit in enumerate(dict.fromkeys(commits))]
        (repository / "packed-refs").write_text("".join(packed))
        if shallow.is_file():
            (repository / "shallow").write_bytes(shallow.read_bytes())
        run = runner.run(
            "gitleaks",
            "git",
            str(repository),
            *_GITLEAKS,
            *settings,
            # Its usual options, and the changes made while merging. A stash is a merge too.
            "--log-opts=--full-history --all --diff-filter=tuxdb --diff-merges=first-parent",
            "--log-level=error",
            cwd=home,
            timeout=540,
            env={"GIT_OBJECT_DIRECTORY": str(directory / objects), "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(home)},
        )
    output = parse_json(run)
    if not run.ok or output is None:
        return failure(name, run), []
    findings = _leaks_by_file(output, git(directory, "rev-parse", "--show-prefix") or "")
    # Gitleaks reports success, with no findings, when Git fails.
    if run.stderr.strip():
        return failure(name, run), findings
    return result_check(name, findings), findings


def _leaks_by_file(leaks: list[dict[str, Any]], prefix: str) -> list[Finding]:
    """One finding for each rule and file under the prefix, at the oldest commit. A key can be in hundreds."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for leak in leaks:
        if leak["File"].startswith(prefix):
            groups.setdefault((leak["RuleID"], leak["File"].removeprefix(prefix)), []).append(leak)
    findings = []
    for (rule, file), group in groups.items():
        oldest = min(group, key=lambda leak: leak["Date"])
        count = f"{len(group)} matches in the history of this file, and this is the oldest. " if len(group) > 1 else ""
        findings.append(
            Finding(
                source="gitleaks history",
                severity="critical",
                rule=rule,
                location=f"{file}:{oldest['StartLine']} in commit {oldest['Commit'][:12]}",
                message=f"Possible secret in the Git history. Its value is hidden. {count}If it is real, revoke it "
                "first: deleting it from the files does not remove it from older commits.",
            )
        )
    return findings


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
