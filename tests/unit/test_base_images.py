"""Which images a Dockerfile uses. A missed one would be built without being approved."""

from pathlib import Path

import pytest

from platform_agent.tools.base_images import base_images, pin_options, unexpected
from platform_agent.tools.report import ToolError

A, B = "sha256:" + "a" * 64, "sha256:" + "b" * 64


@pytest.fixture
def read(tmp_path: Path):
    def run(text: str) -> tuple[list[str], str | None]:
        (tmp_path / "Dockerfile").write_text(text)
        return base_images(tmp_path / "Dockerfile")

    return run


@pytest.mark.parametrize(
    ("text", "images"),
    [
        ("FROM python:3.13\n", ["python:3.13"]),
        ("from --platform=$BUILDPLATFORM golang AS build\nFROM scratch\nCOPY --from=build /a /a\n", ["golang"]),
        (
            "FROM a AS one\nFROM ONE\nCOPY --from=0 /x /x\nCOPY --chown=1 --from=ghcr.io/x/y:1 /x /x\n",
            ["a", "ghcr.io/x/y:1"],
        ),
        ("ARG V=3.13\nARG IMAGE=python:${V}-slim\nFROM ${IMAGE}\n", ["python:3.13-slim"]),
        ("ARG V\nFROM python:${V:-3.12}\n", ["python:3.12"]),
        ('ARG A=1 V="3.13"\nFROM python:$V\n', ["python:3.13"]),
        ("FROM \\\n  # comment\n  python:3.13 \\\n  AS x\n", ["python:3.13"]),
        ("FROM a\nRUN --mount=type=bind,from=tools:1,target=/t cp /t/x /x\n", ["a", "tools:1"]),
        ("FROM a\nRUN <<EOF\nFROM not-an-image\nEOF\nCOPY --from=b /x /x\n", ["a", "b"]),
        (f"FROM python:3.13@{A}\n", [f"python:3.13@{A}"]),
        ("# escape=`\nFROM `\n  mcr.example/base:1\n", ["mcr.example/base:1"]),
    ],
)
def test_finds_every_image(read, text: str, images: list[str]) -> None:
    assert read(text)[0] == images


def test_finds_the_image_that_interprets_the_file(read) -> None:
    assert read("# syntax=docker/dockerfile:1\nFROM a\n") == (["a"], "docker/dockerfile:1")
    assert read("FROM a\n# syntax=other\n")[1] is None


@pytest.mark.parametrize("name", ["python:$V", "app-${TARGETARCH}", "${V#x}", "$(whoami)"])
def test_an_image_that_cannot_be_told_is_refused(read, name: str) -> None:
    with pytest.raises(ToolError, match="cannot be told"):
        read(f"FROM {name}\n")


def test_options_fix_each_image() -> None:
    options = pin_options({"python:3.13": A, f"alpine@{B}": B, "docker/dockerfile:1": B}, "docker/dockerfile:1")
    assert f"--build-context=python:3.13=docker-image://python:3.13@{A}" in options
    assert f"--build-arg=BUILDKIT_SYNTAX=docker/dockerfile:1@{B}" in options
    assert not any("alpine" in option for option in options), "it is fixed in the Dockerfile"


def test_an_image_that_was_not_approved_is_noticed() -> None:
    materials = [
        {"uri": "pkg:docker/python@3.13", "digest": {"sha256": "a" * 64}},
        {"uri": "pkg:docker/surprise@1", "digest": {"sha256": "b" * 64}},
        {"uri": "https://example.com/file", "digest": {"sha256": "c" * 64}},
    ]
    report = {"buildx.build.provenance": {"materials": materials}}
    assert unexpected(report, {"python:3.13": A}) == ["pkg:docker/surprise@1"]
    assert unexpected(report, {"python:3.13": A, "surprise:1": B}) == []
    assert unexpected({}, {"python:3.13": A}) is None
    assert unexpected(None, {}) is None
