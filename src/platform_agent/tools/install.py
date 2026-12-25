"""Install optional tools into the agent's own directory, from official releases.

Versions and checksums are pinned in manifest.json, and in a lock file for Ansible.
"""

import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, BinaryIO, cast

_HERE = Path(__file__).parent
# Installed from a lock file into a virtual environment each, with the commands to expose.
_PYTHON_TOOLS = {"ansible": ("ansible", "ansible-playbook", "ansible-inventory", "ansible-lint")}


class InstallError(Exception):
    """A tool could not be installed. Nothing was changed."""


def load_manifest() -> dict[str, Any]:
    manifest: dict[str, Any] = json.loads((_HERE / "manifest.json").read_text(encoding="utf-8"))
    return manifest


def available() -> list[str]:
    return sorted([*load_manifest(), *_PYTHON_TOOLS])


def installer_of(program: str) -> str | None:
    """The name to install to get this program, if this package can install it."""
    owner = next((name for name, commands in _PYTHON_TOOLS.items() if program in commands), program)
    return owner if owner in available() else None


def platform_key() -> str:
    machine = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
    return f"{sys.platform}-{machine}"


def install_tool(name: str, root: Path) -> str:
    """Install one tool below root and return what happened."""
    for directory in (root, root / "bin"):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if name in _PYTHON_TOOLS:
        return _install_python(name, root)
    tool = load_manifest().get(name)
    if tool is None:
        raise InstallError(f"Unknown tool {name!r}. Available: {', '.join(available())}.")
    release = tool["platforms"].get(platform_key())
    if release is None:
        raise InstallError(f"There is no {name} build for {platform_key()}.")
    version, target = tool["version"], root / "bin" / name
    marker = root / f"{name}.sha256"
    if target.exists() and marker.exists() and marker.read_text() == release["sha256"]:
        return f"already installed {version}"
    with tempfile.TemporaryDirectory(dir=root) as folder:
        download = Path(folder) / "download"
        _download(release["url"], download)
        actual = hashlib.sha256(download.read_bytes()).hexdigest()
        if actual != release["sha256"]:
            raise InstallError(f"The checksum of {name} does not match, so it was not installed.")
        if "program" in tool:
            _install_directory(download, release["url"], tool["program"], name, root)
            marker.write_text(release["sha256"])
            return f"installed {version}"
        binary = Path(folder) / name
        _extract(download, release["url"], name, binary)
        binary.chmod(0o700)
        binary.replace(target)
    marker.write_text(release["sha256"])
    return f"installed {version}"


def _download(url: str, target: Path) -> None:
    try:
        # URLs come only from the manifest in this repository.
        with urllib.request.urlopen(url, timeout=60) as response, target.open("wb") as file:  # noqa: S310
            shutil.copyfileobj(response, file)
    except OSError as error:
        raise InstallError(f"Could not download {url}: {error}") from error


def _extract(download: Path, url: str, name: str, target: Path) -> None:
    """Copy out only the program itself, so archive paths cannot write elsewhere."""
    if url.endswith(".zip"):
        with zipfile.ZipFile(download) as archive, target.open("wb") as file:
            member = next(item for item in archive.namelist() if item.rsplit("/", 1)[-1] == name)
            with archive.open(member) as source:
                shutil.copyfileobj(source, file)
    elif url.endswith(".tar.gz"):
        with tarfile.open(download) as archive, target.open("wb") as file:
            info = next(item for item in archive if item.isfile() and item.name.rsplit("/", 1)[-1] == name)
            shutil.copyfileobj(cast(BinaryIO, archive.extractfile(info)), file)
    else:
        shutil.copyfile(download, target)


def _install_directory(download: Path, url: str, program: dict[str, str], name: str, root: Path) -> None:
    """Install a program that needs the files next to it, without running its own installer."""
    unpacked = download.with_name("unpacked")
    if url.endswith(".pkg"):
        try:
            subprocess.run(["pkgutil", "--expand-full", str(download), str(unpacked)], check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError) as error:
            raise InstallError(f"Could not unpack {name}: {error}") from error
        source = unpacked / program["pkg"]
    else:
        with zipfile.ZipFile(download) as archive:
            archive.extractall(unpacked)  # noqa: S202  # the checksum was verified
        source = unpacked / program["zip"]
    (source / name).chmod(0o700)  # zipfile does not keep permissions
    target, link = root / name, root / "bin" / name
    shutil.rmtree(target, ignore_errors=True)
    source.rename(target)
    link.unlink(missing_ok=True)
    link.symlink_to(target / name)


def _install_python(name: str, root: Path) -> str:
    lock = _HERE / f"{name}.lock"
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    environment, marker = root / name, root / f"{name}.sha256"
    commands = _PYTHON_TOOLS[name]
    if marker.exists() and marker.read_text() == digest and (environment / "bin" / commands[0]).exists():
        return "already installed"
    marker.unlink(missing_ok=True)
    pip = [str(environment / "bin/python"), "-m", "pip", "--disable-pip-version-check", "--quiet", "install"]
    try:
        subprocess.run([sys.executable, "-m", "venv", "--clear", str(environment)], check=True)
        subprocess.run([*pip, "--require-hashes", "--requirement", str(lock)], check=True)
    except subprocess.CalledProcessError as error:
        raise InstallError(f"Could not install {name}. See the messages above.") from error
    for command in commands:
        link = root / "bin" / command
        link.unlink(missing_ok=True)
        link.symlink_to(environment / "bin" / command)
    marker.write_text(digest)
    return "installed"
