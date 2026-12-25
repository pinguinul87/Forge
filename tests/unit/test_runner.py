"""Commands run without a shell, with limits, and without unrelated credentials."""

import os
import sys
import time
from pathlib import Path

import pytest

from platform_agent.tools.runner import Runner, ToolMissing

pytestmark = pytest.mark.security


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Runner:
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/python").symlink_to(sys.executable)
    return Runner(tmp_path / "bin")


def run(runner: Runner, code: str, **options):
    return runner.run("python", "-c", code, **options)


def test_arguments_are_never_interpreted_by_a_shell(runner: Runner, tmp_path: Path) -> None:
    nasty = f"$(touch {tmp_path}/pwned); `id` && echo *"
    result = runner.run("python", "-c", "import sys; print(sys.argv[1])", nasty)
    assert result.stdout.strip() == nasty
    assert not (tmp_path / "pwned").exists()


def test_exit_code_and_streams_are_kept_apart(runner: Runner) -> None:
    result = run(runner, "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)")
    assert (result.exit_code, result.stdout, result.stderr) == (3, "out\n", "err\n")


def test_everything_can_never_be_passed_on(runner: Runner) -> None:
    with pytest.raises(ValueError, match="every variable"):
        run(runner, "", pass_env=("AWS_", ""))


def test_only_declared_environment_reaches_the_tool(runner: Runner, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_PROFILE", "dev")
    monkeypatch.setenv("UNRELATED_TOKEN", "x")
    code = "import os; print(sorted(k for k in os.environ if k in ('AWS_PROFILE', 'UNRELATED_TOKEN')))"
    assert run(runner, code).stdout.strip() == "[]"
    assert run(runner, code, pass_env=("AWS_",)).stdout.strip() == "['AWS_PROFILE']"


def test_timeout_stops_the_whole_process_group(runner: Runner, tmp_path: Path) -> None:
    child = "import sys, time; time.sleep(2); open(sys.argv[1], 'w')"
    code = (
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', {child!r}, {str(tmp_path / 'late')!r}])\n"
        "print('started', flush=True); time.sleep(30)"
    )
    started = time.monotonic()
    result = run(runner, code, timeout=0.7)
    assert result.timed_out
    assert result.exit_code is None
    assert "started" in result.stdout
    assert time.monotonic() - started < 10
    time.sleep(2)
    assert not (tmp_path / "late").exists()


def test_huge_output_is_cut_and_marked(runner: Runner, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("platform_agent.tools.runner.MAX_OUTPUT", 1000)
    result = run(runner, "print('x' * 100_000)")
    assert result.truncated
    assert len(result.stdout) == 1000


def test_missing_tool_says_how_to_install_it(runner: Runner, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ToolMissing, match=r"platform-agent'? tools install trivy"):
        monkeypatch.setenv("PATH", "")
        monkeypatch.setattr("platform_agent.tools.runner.EXTRA_DIRS", ())
        runner.run("trivy")


def test_tools_are_found_when_a_desktop_client_passes_a_minimal_path(
    runner: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "homebrew").mkdir()
    tool = tmp_path / "homebrew/sometool"
    tool.write_text("#!/bin/sh\necho hi\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr("platform_agent.tools.runner.EXTRA_DIRS", (tmp_path / "homebrew",))
    assert runner.run("sometool").stdout == "hi\n"
    # The users' own installation wins over the copy managed by the agent.
    managed = tmp_path / "bin/sometool"
    managed.write_text("#!/bin/sh\necho managed\n")
    managed.chmod(0o755)
    assert runner.run("sometool").stdout == "hi\n"


def test_stdin_is_closed_so_prompts_cannot_hang(runner: Runner) -> None:
    assert run(runner, "import sys; print(repr(sys.stdin.read()))").stdout.strip() == "''"
    assert os.environ  # the parent environment is untouched


def test_programs_are_told_not_to_report_their_use(runner: Runner) -> None:
    result = run(runner, "import os; print(os.environ['AZURE_CORE_COLLECT_TELEMETRY'])")
    assert result.stdout.strip() == "false"


@pytest.mark.parametrize(
    ("program", "advice"),
    [
        ("ansible-playbook", "tools install ansible"),
        ("terraform", "tools install terraform"),
        ("docker", "https://docs.docker.com"),
        ("tofu", "https://opentofu.org"),
        ("gcloud", "https://cloud.google.com"),
    ],
)
def test_advice_for_a_missing_program_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str, advice: str
) -> None:
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr("platform_agent.tools.runner.EXTRA_DIRS", ())
    with pytest.raises(ToolMissing, match=rf"{advice}\S*$"):
        Runner(tmp_path / "none").run(program)
