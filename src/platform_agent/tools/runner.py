"""Run external tools: argument lists only, bounded time and output, minimal environment."""

import contextlib
import os
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from platform_agent import COMMAND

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

# Too large, and too tied to the user's own sign-in, for this package to install.
_INSTALL_GUIDES = {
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

    @property
    def timed_out(self) -> bool:
        return self.exit_code is None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


class Runner:
    def __init__(self, managed_bin: Path) -> None:
        self._managed_bin = managed_bin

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
    ) -> Run:
        """Run a program. It sees the basic variables, and those that start with an entry of pass_env."""
        if "" in pass_env:
            raise ValueError("An empty prefix would pass every variable of this process, with its secrets.")
        program = self.find(name)
        if program is None:
            guide = _INSTALL_GUIDES.get(name)
            how = f"follow {guide}" if guide else f"run: {COMMAND} tools install {name}"
            raise ToolMissing(f"{name} is not installed. The user can {how}")
        environment = {
            key: value for key, value in os.environ.items() if key in _BASE_ENV or key.startswith(("LC_", *pass_env))
        }
        environment |= {**_NO_TELEMETRY, "PATH": self._path(), **(env or {})}
        started = time.monotonic()
        # Temporary files instead of pipes: no deadlock on large output, and nothing remains on disk.
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            process = subprocess.Popen(
                [program, *args],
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

    def _path(self) -> str:
        current = [entry for entry in os.environ.get("PATH", "").split(os.pathsep) if entry]
        return os.pathsep.join(dict.fromkeys([*current, *map(str, EXTRA_DIRS), str(self._managed_bin)]))


def _stop_group(process: subprocess.Popen[bytes]) -> None:
    """Stop the program and its children. Ask first, so Terraform can release its state lock."""
    if process.poll() is None:
        _signal(process, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(_GRACE_SECONDS)
    _signal(process, signal.SIGKILL)
    process.wait()


def _signal(process: subprocess.Popen[bytes], number: signal.Signals) -> None:
    # The group may already be gone.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, number)


def _read(stream: IO[bytes]) -> tuple[str, bool]:
    size = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    return stream.read(MAX_OUTPUT).decode("utf-8", errors="replace"), size > MAX_OUTPUT
