"""Run external tools: argument lists only, bounded time and output, minimal environment."""

import contextlib
import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO

from platform_agent import COMMAND, sandbox
from platform_agent.tools.install import installer_of

MAX_OUTPUT = 50 * 1024 * 1024
_GRACE_SECONDS = 15

# Desktop clients start MCP servers with a short PATH, without the usual installation directories.
EXTRA_DIRS = (Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("~/.local/bin").expanduser())

_BASE_ENV = {
    "HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
}  # fmt: skip
# This project reports nothing about its use, so neither do the programs it starts. Even asking for a version counts.
_NO_TELEMETRY = {
    "AZURE_CORE_COLLECT_TELEMETRY": "false",
    "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING": "true",
    "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true",
}

# Too large, or too tied to the user's own system and sign-in, for this package to install.
_INSTALL_GUIDES = {
    "docker": "https://docs.docker.com/get-started/get-docker/",
    "tofu": "https://opentofu.org/docs/intro/install/",
    "gcloud": "https://cloud.google.com/sdk/docs/install",
    "az": "https://learn.microsoft.com/cli/azure/install-azure-cli",
}


class ToolMissing(Exception):
    """A required program is not installed. Safe to show to the model."""


@dataclass(frozen=True)
class Run:
    exit_code: int | None
    """None when the program was stopped because it ran too long."""
    stdout: str
    stderr: str
    duration_ms: int
    truncated: bool = False
    isolated: bool = False

    @property
    def timed_out(self) -> bool:
        return self.exit_code is None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


class Runner:
    def __init__(self, managed_bin: Path, isolate: Callable[[], bool] = lambda: True) -> None:
        """isolate tells whether the user wants programs with an access to run in the sandbox."""
        self._managed_bin = managed_bin
        self._isolate = isolate

    def find(self, name: str) -> str | None:
        return shutil.which(name, path=self._path())

    def run(
        self,
        name: str,
        *args: str,
        cwd: Path | None = None,
        timeout: float = 60,
        pass_env: tuple[str, ...] = (),
        env: dict[str, str] | None = None,
        access: sandbox.Access | None = None,
    ) -> Run:
        """Run a program. It sees the basic variables, and those that start with an entry of pass_env.

        Give an access when the program can run code of the project. It then runs in the sandbox, with nothing more.
        """
        if "" in pass_env:
            raise ValueError("An empty prefix would pass every variable of this process, with its secrets.")
        program = self.find(name)
        if program is None:
            if installer := installer_of(name):
                raise ToolMissing(f"{name} is not installed. The user can run: {COMMAND} tools install {installer}")
            guide = _INSTALL_GUIDES.get(name)
            raise ToolMissing(f"{name} is not installed." + (f" The user can follow {guide}" if guide else ""))
        environment = {
            key: value for key, value in os.environ.items() if key in _BASE_ENV or key.startswith(("LC_", *pass_env))
        }
        environment |= {**_NO_TELEMETRY, "PATH": self._path(), **(env or {})}
        if access is not None and self._isolate():
            sandbox.require()
            data = self._managed_bin.parent.parent
            private = [data / name for name in ("config", "memory", "logs")]
            with tempfile.TemporaryDirectory(prefix="forge-", ignore_cleanup_errors=True) as temporary:
                command = sandbox.sandbox_command([program, *args], access, Path(temporary), private)
                run = _execute(command, cwd, {**environment, "TMPDIR": temporary}, timeout)
            return replace(run, isolated=True)
        return _execute([program, *args], cwd, environment, timeout)

    def _path(self) -> str:
        current = [entry for entry in os.environ.get("PATH", "").split(os.pathsep) if entry]
        return os.pathsep.join(dict.fromkeys([*current, *map(str, EXTRA_DIRS), str(self._managed_bin)]))


def _execute(command: list[str], cwd: Path | None, environment: dict[str, str], timeout: float) -> Run:
    started = time.monotonic()
    # Temporary files instead of pipes: no deadlock on large output, and nothing remains on disk.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        exit_code: int | None
        try:
            exit_code = process.wait(timeout)
        except subprocess.TimeoutExpired:
            exit_code = None
        finally:
            _stop_group(process)
        stdout, cut_out = _read(out)
        stderr, cut_err = _read(err)
    duration = round((time.monotonic() - started) * 1000)
    return Run(exit_code, stdout, stderr, duration, truncated=cut_out or cut_err)


def _stop_group(process: subprocess.Popen[bytes]) -> None:
    """Stop the program and its children. Ask first, so Terraform can release its state lock."""
    if process.poll() is None:
        _signal(process, signal.SIGTERM)
        deadline = time.monotonic() + _GRACE_SECONDS
        # The sandbox can end before the program in it does.
        while time.monotonic() < deadline and (process.poll() is None or _group_exists(process)):
            time.sleep(0.05)
    _signal(process, signal.SIGKILL)
    process.wait()


def _group_exists(process: subprocess.Popen[bytes]) -> bool:
    try:
        os.killpg(process.pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _signal(process: subprocess.Popen[bytes], number: signal.Signals) -> None:
    # The group may already be gone.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, number)


def _read(stream: IO[bytes]) -> tuple[str, bool]:
    size = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    return stream.read(MAX_OUTPUT).decode("utf-8", errors="replace"), size > MAX_OUTPUT
