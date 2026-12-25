import hashlib
import io
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from platform_agent.tools import install
from platform_agent.tools.install import InstallError, install_tool

SCRIPT = b"#!/bin/sh\necho 1.0\n"


def tar_gz() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in (("demo-1.0/README", b"no"), ("demo-1.0/demo", SCRIPT)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def zipped() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("demo", SCRIPT)
    return buffer.getvalue()


def publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, data: bytes, digest: str = "") -> None:
    (tmp_path / name).write_bytes(data)
    release = {
        "url": (tmp_path / name).as_uri(),
        "sha256": digest or hashlib.sha256(data).hexdigest(),
    }
    manifest = {"demo": {"version": "1.0", "platforms": {install.platform_key(): release}}}
    monkeypatch.setattr(install, "load_manifest", lambda: manifest)


@pytest.mark.parametrize(("name", "data"), [("demo.tar.gz", tar_gz()), ("demo.zip", zipped()), ("demo-bin", SCRIPT)])
def test_verified_download_becomes_an_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, data: bytes
) -> None:
    publish(tmp_path, monkeypatch, name, data)
    assert install_tool("demo", tmp_path / "tools") == "installed 1.0"
    binary = tmp_path / "tools/bin/demo"
    assert binary.read_bytes() == SCRIPT
    assert binary.stat().st_mode & 0o777 == 0o700
    assert install_tool("demo", tmp_path / "tools") == "already installed 1.0"


def test_wrong_checksum_installs_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    publish(tmp_path, monkeypatch, "demo.zip", zipped(), digest="0" * 64)
    with pytest.raises(InstallError, match="checksum"):
        install_tool("demo", tmp_path / "tools")
    assert not (tmp_path / "tools/bin/demo").exists()


def test_program_with_files_next_to_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("demo/dist/demo", b'#!/bin/sh\ncat "$(dirname "$(readlink "$0")")/lib/data"\n')
        archive.writestr("demo/dist/lib/data", b"from the library")
    publish(tmp_path, monkeypatch, "demo.zip", buffer.getvalue())
    manifest = install.load_manifest()
    manifest["demo"]["program"] = {"zip": "demo/dist"}
    root = tmp_path / "tools"
    for _ in range(2):  # the second time over an older version
        assert install_tool("demo", root) == "installed 1.0"
        assert subprocess.run([root / "bin/demo"], capture_output=True, check=True).stdout == b"from the library"
        (root / "demo.sha256").write_text("older")


def test_manifest_is_complete_and_pinned() -> None:
    for name, tool in install.load_manifest().items():
        assert set(tool["platforms"]) == {"darwin-arm64", "darwin-amd64", "linux-arm64", "linux-amd64"}, name
        for release in tool["platforms"].values():
            assert release["url"].startswith("https://")
            assert tool["version"] in release["url"]
            assert len(release["sha256"]) == 64
