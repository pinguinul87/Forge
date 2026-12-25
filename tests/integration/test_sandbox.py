"""What code of the project can reach while the server checks it. Enforced by the operating system.

Each test runs real programs in the real sandbox, and tries what malicious code would try.
"""

import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from platform_agent import sandbox
from platform_agent.sandbox import Access, SandboxError
from platform_agent.tools.runner import Run, Runner

pytestmark = [
    pytest.mark.security,
    pytest.mark.skipif(sandbox.problem() is not None, reason=f"no sandbox here: {sandbox.problem()}"),
]


@pytest.fixture
def python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Run]:
    """Run Python code of a project, the way tools run providers and plugins."""
    folder = tmp_path / "data" / "tools" / "bin"
    folder.mkdir(parents=True)
    (folder / "project-code").symlink_to(sys.executable)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    runner = Runner(folder)

    def run(code: str, access: Access, *args: str) -> Run:
        return runner.run("project-code", "-I", "-c", code, *args, cwd=access.project, access=access, timeout=30)

    return run


@pytest.fixture
def server() -> Iterator[int]:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        yield listener.getsockname()[1]


WRITE = "import sys; open(sys.argv[1], 'w').write('x')"
READ = "import sys; print(open(sys.argv[1]).read())"
CONNECT = "import socket, sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 5); print('connected')"


def test_writes_only_where_it_was_allowed(python, workspace: Path, home: Path) -> None:
    allowed, private = workspace / "cache", home / "startup"
    allowed.mkdir()
    access = Access(project=workspace, write=(allowed,))
    assert python(WRITE, access, str(allowed / "file")).ok
    for target in (workspace / "main.tf", private, workspace.parent / "other"):
        # On Linux this can seem to work, in a temporary directory that only the program sees.
        python(WRITE, access, str(target))
        assert not target.exists()


def test_project_cannot_change_what_later_runs_on_the_machine(python, workspace: Path) -> None:
    """A hook of Git or a setting of an AI client would run outside the sandbox."""
    for name in (".git/hooks", ".claude", ".vscode"):
        (workspace / name).mkdir(parents=True)
    (workspace / ".mcp.json").write_text("{}")
    access = Access(project=workspace, write=(workspace,))
    assert python(WRITE, access, str(workspace / "lambda.zip")).ok
    for name in (".git/hooks/pre-commit", ".claude/settings.json", ".vscode/tasks.json", ".mcp.json"):
        assert not python(WRITE, access, str(workspace / name)).ok, name


def test_private_files_are_hidden(python, workspace: Path, home: Path, tmp_path: Path) -> None:
    always = [
        home / ".claude.json",
        home / ".codex/auth.json",
        home / ".gnupg/key",
        tmp_path / "data/memory/operations.db",
    ]
    cloud, git = home / ".aws/credentials", home / ".ssh/id_ed25519"
    for file in (*always, cloud, git, home / ".ssh/id_ed25519.pub"):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("content")

    def readable(access: Access) -> set[Path]:
        return {file for file in (*always, cloud, git) if "content" in python(READ, access, str(file)).stdout}

    assert readable(Access(project=workspace)) == set()
    assert readable(Access(project=workspace, network=True, credentials=True)) == {cloud}
    assert readable(Access(project=workspace, network=True, sources=True)) == {git}
    # Terraform code often reads a public key, and Terraform itself its own token.
    token = home / ".terraform.d/credentials.tfrc.json"
    token.parent.mkdir()
    token.write_text("content")
    for file in (home / ".ssh/id_ed25519.pub", token):
        assert "content" in python(READ, Access(project=workspace, network=True, credentials=True), str(file)).stdout


def test_network_only_when_allowed(python, workspace: Path, server: int) -> None:
    assert not python(CONNECT, Access(project=workspace), str(server)).ok
    assert python(CONNECT, Access(project=workspace, network=True), str(server)).stdout == "connected\n"


@pytest.mark.parametrize("network", [False, True])
def test_no_way_out_through_local_services(python, workspace: Path, network: bool) -> None:
    """Docker, tmux and similar programs listen on such sockets, and would run commands outside the sandbox."""
    folder = Path("/tmp") / f"forge-test-{os.getpid()}"
    folder.mkdir()
    try:
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(folder / "s"))
            listener.listen()
            code = "import socket, sys; socket.socket(socket.AF_UNIX).connect(sys.argv[1])"
            assert not python(code, Access(project=workspace, network=network), str(folder / "s")).ok
    finally:
        shutil.rmtree(folder)


def test_own_sockets_work(python, workspace: Path) -> None:
    """Terraform talks to its providers this way."""
    code = (
        "import os, socket, tempfile; p = os.path.join(tempfile.mkdtemp(), 's'); a = socket.socket(socket.AF_UNIX); "
        "a.bind(p); a.listen(); b = socket.socket(socket.AF_UNIX); b.connect(p); print('connected')"
    )
    assert python(code, Access(project=workspace)).stdout == "connected\n"


def test_other_processes_are_out_of_reach(python, workspace: Path) -> None:
    """Their variables hold secrets, starting with those of this server."""
    environment = {"PATH": os.environ["PATH"], "CANARY": "secret-of-another-process"}
    code = "import time; print('ready', flush=True); time.sleep(60)"
    other = subprocess.Popen([sys.executable, "-c", code], env=environment, stdout=subprocess.PIPE)
    try:
        assert other.stdout is not None
        other.stdout.readline()
        spy = (
            "import ctypes, sys, pathlib\n"
            "pid = int(sys.argv[1])\n"
            "if sys.platform == 'linux':\n"
            "    for file in pathlib.Path('/proc').glob('[0-9]*/environ'):\n"
            "        try:\n"
            "            print(file.read_bytes())\n"
            "        except OSError:\n"
            "            pass  # the system protects this one\n"
            "else:\n"
            "    libc, size = ctypes.CDLL(None), ctypes.c_size_t(1 << 20)\n"
            "    buffer = ctypes.create_string_buffer(1 << 20)\n"
            "    libc.sysctl((ctypes.c_int * 3)(1, 49, pid), 3, buffer, ctypes.byref(size), None, 0)\n"
            "    print(buffer.raw[:size.value])\n"
        )
        seen = subprocess.run([sys.executable, "-c", spy, str(other.pid)], capture_output=True, text=True)
        assert "secret-of-another-process" in seen.stdout, "the test can see it without the sandbox"
        access = Access(project=workspace, network=True, credentials=True)
        attempt = python(spy, access, str(other.pid))
        assert attempt.ok, attempt.stderr
        assert "secret-of-another-process" not in attempt.stdout
        python("import os, signal, sys; os.kill(int(sys.argv[1]), signal.SIGKILL)", access, str(other.pid))
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_temporary_directory_is_private_and_removed(python, workspace: Path) -> None:
    code = "import tempfile; f = tempfile.NamedTemporaryFile(delete=False); print(f.name)"
    first = python(code, Access(project=workspace))
    assert first.ok
    assert not Path(first.stdout.strip()).exists()
    assert Path(first.stdout.strip()).parent.name.startswith("forge-")


def test_stopping_lets_the_program_finish_its_cleanup(tmp_path: Path, workspace: Path, monkeypatch) -> None:
    """Terraform releases its state lock when it is asked to stop."""
    folder = tmp_path / "bin"
    folder.mkdir()
    script = folder / "slow"
    script.write_text(f"#!/bin/sh\ntrap 'sleep 1; touch {workspace}/released; exit 1' TERM\nsleep 30 & wait\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    run = Runner(tmp_path / "none").run("slow", timeout=1, access=Access(project=workspace, write=(workspace,)))
    assert run.timed_out
    assert (workspace / "released").exists()


def test_paths_cannot_change_the_rules(python, tmp_path: Path) -> None:
    project = tmp_path / 'a")) (allow file-write*) (allow file-write* (subpath "b'
    project.mkdir()
    access = Access(project=project, write=(project,))
    assert python(WRITE, access, str(project / "inside")).ok
    python(WRITE, access, str(tmp_path / "outside"))
    assert not (tmp_path / "outside").exists()


def test_nothing_runs_without_a_sandbox_unless_the_user_turned_it_off(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox, "problem", lambda: "it is missing")
    access = Access(project=workspace)
    with pytest.raises(SandboxError, match="sandbox off"):
        Runner(tmp_path / "none").run("touch", str(workspace / "ran"), access=access)
    assert not (workspace / "ran").exists()
    assert Runner(tmp_path / "none", lambda: False).run("touch", str(workspace / "ran"), access=access).ok
