"""setup.sh on a machine where Python cannot make a complete virtual environment, as on a new Debian or Ubuntu."""

import shutil
import subprocess
import sys
from pathlib import Path

REPOSITORY = Path(__file__).parents[2]


def _run(folder: Path, python: str) -> subprocess.CompletedProcess[str]:
    programs = folder / "bin"
    programs.mkdir(exist_ok=True)
    (programs / "python3").write_text(python)
    (programs / "python3").chmod(0o755)
    path = f"{programs}:/usr/bin:/bin"
    return subprocess.run([folder / "setup.sh"], env={"PATH": path}, capture_output=True, text=True, timeout=60)


def test_a_half_made_environment_is_explained_and_then_replaced(tmp_path: Path) -> None:
    shutil.copy(REPOSITORY / "setup.sh", tmp_path)
    real = f'exec "{sys.executable}" "$@"\n'
    # What Debian does without python3-venv: it leaves an environment without pip, and fails.
    half = f'#!/bin/sh\nif [ "$2" = venv ]; then "{sys.executable}" -m venv --without-pip .venv; exit 1; fi\n{real}'
    first = _run(tmp_path, half)
    assert first.returncode == 1
    assert "sudo apt install python3-venv" in first.stderr
    assert (tmp_path / ".venv/bin/python").exists()

    second = _run(tmp_path, f"#!/bin/sh\n{real}")
    assert "Creating .venv" in second.stdout
    pip = [tmp_path / ".venv/bin/python", "-m", "pip", "--version"]
    assert subprocess.run(pip, capture_output=True).returncode == 0
    # The copy has no requirements.lock, so this is as far as it can get, without downloads.
    assert "requirements.lock" in second.stderr
