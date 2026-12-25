"""Isolation of programs that run code of the project, enforced by the operating system.

Checking a project can mean running it: Terraform starts providers, Ansible evaluates lookups and loads plugins. In
the sandbox such code cannot write outside the places a tool names, read private files, look into other processes, or
reach programs that would act for it. Without a stated need it has no network either.

macOS has the sandbox built in. Linux needs bubblewrap. Without either, nothing runs, until the user turns this off.
"""

import os
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from platform_agent import COMMAND

_SEATBELT = "/usr/bin/sandbox-exec"

# Relative to the home directory. Nothing that checks a project needs these.
_PRIVATE = (
    ".claude", ".claude.json", ".codex", ".copilot", ".gemini", ".gnupg", ".password-store", ".npmrc", ".pypirc",
    ".mozilla", ".config/google-chrome", ".config/chromium", ".config/op", ".local/share/keyrings",
    "Library/Keychains", "Library/Cookies", "Library/Application Support/Google/Chrome",
    "Library/Application Support/Firefox", "Library/Application Support/1Password", "Library/Messages", "Library/Mail",
)  # fmt: skip
_CREDENTIALS = (".aws", ".azure", ".config/gcloud", ".kube", ".docker")
# Settings and tokens of Terraform itself are not here: without them it silently behaves differently.
_SOURCES = (".ssh", ".netrc", ".git-credentials", ".config/git/credentials", ".config/gh")
# Tools update these while they sign in. Extensions of the Azure CLI are code, so they stay read-only.
_SIGN_IN_CACHES = (".aws/sso/cache", ".aws/cli/cache", ".azure", ".config/gcloud", ".kube/cache")
_READ_ONLY_IN_HOME = (".azure/cliextensions",)
# Read later by programs that run outside the sandbox, which would then do what the project says.
_READ_ONLY_IN_PROJECT = (".git", ".claude", ".codex", ".copilot", ".vscode", ".cursor", ".mcp.json", ".envrc")

# Services of macOS that name lookup and TLS need. Others can start programs or read the keychain.
_MACH = (
    "com.apple.system.opendirectoryd.libinfo", "com.apple.system.opendirectoryd.membership",
    "com.apple.system.logger", "com.apple.system.notification_center", "com.apple.logd",
    "com.apple.trustd", "com.apple.trustd.agent",
    "com.apple.SystemConfiguration.configd", "com.apple.SystemConfiguration.DNSConfiguration",
)  # fmt: skip
# All but the one that returns the variables of other processes.
_SYSCTL = (
    "hw.", "machdep.", "vm.", "net.", "sysctl.", "security.", "user.", "kern.os", "kern.version", "kern.hostname",
    "kern.max", "kern.argmax", "kern.ngroups", "kern.secure", "kern.usrstack", "kern.boot", "kern.iossupportversion",
    "kern.willshutdown", "kern.clockrate", "kern.num", "kern.ipc", "kern.uuid",
)  # fmt: skip


# Ubuntu has a profile that allows bubblewrap to do its work. Version 24.04 does not turn it on, 26.04 does.
_PROFILE = Path("/etc/apparmor.d/bwrap-userns-restrict")
_INSTALL_PROFILE = (
    "sudo apt install apparmor-profiles && "
    "sudo cp /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/ && "
)

_WORKING: set[tuple[str, ...]] = set()


class SandboxError(Exception):
    """The program was not started, because it could not be isolated. Safe to show to the model."""


@dataclass(frozen=True)
class Access:
    """What one program needs. Everything else is refused."""

    project: Path
    """Always readable, wherever it is."""
    write: tuple[Path, ...] = ()
    network: bool = False
    credentials: bool = False
    """The user's sign-ins to clouds, clusters and registries."""
    sources: bool = False
    """What downloading private modules needs: SSH keys and tokens for Git."""


def sign_in_caches() -> tuple[Path, ...]:
    """Where cloud tools keep short-lived tokens. A sign-in can fail when these cannot be updated."""
    custom = [Path(value) for name in ("AZURE_CONFIG_DIR", "CLOUDSDK_CONFIG") if (value := os.environ.get(name))]
    return tuple(path for path in [*_in_home(_SIGN_IN_CACHES), *custom] if path.is_dir())


def problem() -> str | None:
    """Why programs cannot be isolated here, or None."""
    if sys.platform not in ("darwin", "linux"):
        return f"there is no support for {sys.platform}"
    if sys.platform == "linux" and _bubblewrap() is None:
        return "bubblewrap is not installed. On Debian and Ubuntu: sudo apt install bubblewrap"
    failed = _works(tuple(sandbox_command(["/usr/bin/true"], Access(project=Path("/usr")), Path("/usr"), ())))
    if failed and _restricted_by_ubuntu():
        fix = f"{'' if _PROFILE.exists() else _INSTALL_PROFILE}sudo apparmor_parser -r {_PROFILE}"
        return f"{failed}. Ubuntu blocks bubblewrap until its own profile for it is turned on: {fix}"
    return failed


def require() -> None:
    if reason := problem():
        raise SandboxError(
            f"This runs code of the project, which cannot be isolated on this machine: {reason}. The user can fix "
            f"that, or accept that such code can do what they can do, in their own terminal: {COMMAND} sandbox off"
        )


def sandbox_command(program: list[str], access: Access, temporary: Path, private: Iterable[Path]) -> list[str]:
    """The command that runs program with this access. private are further paths to hide."""
    hidden = [*private, *_in_home(_PRIVATE)]
    hidden += [] if access.credentials else _in_home(_CREDENTIALS)
    hidden += [] if access.sources else _in_home(_SOURCES)
    ssh = Path.home() / ".ssh"
    shown = [] if access.sources else [*ssh.glob("*.pub"), ssh / "known_hosts"]
    agent = os.environ.get("SSH_AUTH_SOCK") if access.sources else None
    write = [path.resolve() for path in access.write if path.exists()]
    read_only = [root / name for root in write for name in _READ_ONLY_IN_PROJECT] + _in_home(_READ_ONLY_IN_HOME)
    paths = _Paths(
        hidden=[path.resolve() for path in hidden if path.exists()],
        shown=[path.resolve() for path in shown if path.is_file()] + [access.project.resolve()],
        write=write,
        read_only=read_only,
        temporary=temporary.resolve(),
        agent=Path(agent).resolve() if agent and Path(agent).exists() else None,
    )
    build = _seatbelt if sys.platform == "darwin" else _bwrap
    return build(program, access.network, paths)


@dataclass(frozen=True)
class _Paths:
    hidden: list[Path]
    shown: list[Path]
    write: list[Path]
    read_only: list[Path]
    temporary: Path
    agent: Path | None


def _seatbelt(program: list[str], network: bool, paths: _Paths) -> list[str]:
    """The last rule that matches decides."""

    def under(items: Iterable[Path]) -> str:
        return " ".join(f"(subpath {_quote(str(path))})" for path in items)

    rules = [
        "(version 1)",
        "(allow default)",
        # Together these two hide the variables of other processes. Neither is enough alone.
        "(deny process-info* (target others))",
        "(deny sysctl-read)",
        f"(allow sysctl-read {' '.join(f'(sysctl-name-prefix {_quote(name)})' for name in _SYSCTL)})",
        "(deny signal) (allow signal (target same-sandbox))",
        f"(deny mach-lookup) (allow mach-lookup {' '.join(f'(global-name {_quote(name)})' for name in _MACH)})",
        "(deny network*)",
    ]
    sockets = [paths.temporary]
    if network:
        rules.append('(allow network-outbound (remote ip)) (allow network* (local ip "localhost:*"))')
        sockets += [Path("/private/var/run/mDNSResponder"), *([paths.agent] if paths.agent else [])]
    for path in sockets:
        where = f"(subpath {_quote(str(path))})"
        rules.append(f"(allow network* (local unix-socket {where}) (remote unix-socket {where}))")
    if paths.hidden:
        rules.append(f"(deny file-read-data {under(paths.hidden)})")
    rules.append(f"(allow file-read-data {under([*paths.shown, *paths.write, paths.temporary])})")
    rules.append('(deny file-write*) (allow file-write* (literal "/dev/null") (literal "/dev/dtracehelper"))')
    rules.append(f"(allow file-write* {under([*paths.write, paths.temporary])})")
    if paths.read_only:
        rules.append(f"(deny file-write* {under(paths.read_only)})")
    return [_SEATBELT, "-p", "\n".join(rules), *program]


def _bwrap(program: list[str], network: bool, paths: _Paths) -> list[str]:
    """Later mounts cover earlier ones."""
    command = [str(_bubblewrap()), "--unshare-pid", "--unshare-ipc", *([] if network else ["--unshare-net"])]
    command += ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    # Programs such as Docker, tmux and the desktop listen here.
    command += ["--tmpfs", "/tmp", "--tmpfs", "/run"]  # noqa: S108
    for name in ("systemd/resolve", "resolvconf", "NetworkManager") if network else ():
        command += ["--ro-bind-try", f"/run/{name}", f"/run/{name}"]
    for path in paths.hidden:
        command += ["--tmpfs", str(path)] if path.is_dir() else ["--ro-bind", "/dev/null", str(path)]
    program_directory = Path(program[0]).parent
    for path in [*paths.shown, program_directory, program_directory.resolve(), *([paths.agent] if paths.agent else [])]:
        command += ["--ro-bind", str(path), str(path)]
    for path in [*paths.write, paths.temporary]:
        command += ["--bind", str(path), str(path)]
    for path in paths.read_only:
        if path.exists():
            command += ["--ro-bind", str(path), str(path)]
    return [*command, "--", *program]


def _restricted_by_ubuntu() -> bool:
    setting = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
    return setting.exists() and setting.read_text().strip() == "1"


def _bubblewrap() -> Path | None:
    # Not from PATH, which could name a program that isolates nothing.
    return next(
        (path for path in map(Path, ("/usr/bin/bwrap", "/bin/bwrap", "/usr/local/bin/bwrap")) if path.exists()), None
    )


def _works(command: tuple[str, ...]) -> str | None:
    # Only success is remembered, so that a fix counts without restarting the AI client.
    if command in _WORKING:
        return None
    try:
        run = subprocess.run(command, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        return str(error)
    if run.returncode != 0:
        return run.stderr.strip()[-300:] or f"exit code {run.returncode}"
    _WORKING.add(command)
    return None


def _in_home(names: Iterable[str]) -> list[Path]:
    return [Path.home() / name for name in names]


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
