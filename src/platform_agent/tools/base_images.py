"""Which images a Dockerfile starts from, and exactly which version of them.

A tag such as python:3.13 can name another image an hour later. The user approves the digests behind the tags, and the
build gets those digests, without a change to the Dockerfile.
"""

import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from platform_agent.tools.report import ToolError, tail
from platform_agent.tools.runner import Runner

_DIRECTIVE = re.compile(r"#\s*(\w+)\s*=\s*(\S+)\s*$")
_HEREDOC = re.compile(r"<<-?\s*([\"']?)(\w+)\1")
_VARIABLE = re.compile(r"\$(?:\{(\w+)(?::?-([^{}$]*))?\}|(\w+))")
_REFERENCE = re.compile(r"[\w][\w.:/@-]*")


def base_images(dockerfile: Path) -> tuple[list[str], str | None]:
    """The images as the Dockerfile writes them, and the image that interprets it, if it names one."""
    text = dockerfile.read_text(encoding="utf-8", errors="replace")
    syntax, escape = _directives(text)
    arguments: dict[str, str] = {}
    stages: set[str] = set()
    images: dict[str, None] = {}

    def add(name: str) -> None:
        if name.lower() not in stages and not name.isdigit() and name != "scratch":
            images[name] = None

    for instruction, rest in _instructions(text, escape):
        if instruction == "ARG" and not stages:
            for name, value in re.findall(r"(\w+)=(\"[^\"]*\"|'[^']*'|\S*)", rest):
                arguments[name] = _expand(value.strip("\"'"), arguments)
        elif instruction == "FROM":
            words = [word for word in rest.split() if not word.startswith("--")]
            if not words:
                raise ToolError("The Dockerfile has a FROM without an image.")
            add(_expand(words[0], arguments))
            stages.add(words[2].lower() if len(words) == 3 else f"stage {len(stages)}")
        elif instruction in ("COPY", "ADD", "RUN"):
            for name in re.findall(r"--from=(\S+)|--mount=\S*\bfrom=([^,\s]+)", rest):
                add(_expand(name[0] or name[1], {}))
    return list(images), syntax


def resolve(runner: Runner, images: list[str]) -> dict[str, str]:
    """Ask the registries which digest each name has now."""

    def digest(name: str) -> str:
        if "@" in name:
            return name.partition("@")[2]
        run = runner.run(
            "docker", "buildx", "imagetools", "inspect", "--format={{.Manifest.Digest}}", name, pass_env=("DOCKER_",)
        )
        found = run.stdout.strip()
        if not run.ok or not re.fullmatch(r"sha256:[0-9a-f]{64}", found):
            raise ToolError(
                f"The registry did not say which image {name} is now, so it cannot be fixed. {tail(run, 5)}"
            )
        return found

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(zip(images, pool.map(digest, images), strict=True))


def pin_options(digests: dict[str, str], syntax: str | None) -> list[str]:
    """Options that make a build use these digests wherever it names the images."""
    options = []
    for name, digest in digests.items():
        pinned = f"{name.partition('@')[0]}@{digest}"
        if name == syntax:
            options.append(f"--build-arg=BUILDKIT_SYNTAX={pinned}")
        if "@" not in name:
            options.append(f"--build-context={name}=docker-image://{pinned}")
    return options


def unexpected(metadata: object, digests: dict[str, str]) -> list[str] | None:
    """Images that the build used although they were not approved. None when Docker does not report what it used."""
    provenance = metadata.get("buildx.build.provenance") if isinstance(metadata, dict) else None
    if not isinstance(provenance, dict):
        return None
    used = [item for item in provenance.get("materials", []) if item["uri"].startswith("pkg:docker/")]
    return [item["uri"] for item in used if f"sha256:{item['digest']['sha256']}" not in digests.values()]


def _directives(text: str) -> tuple[str | None, str]:
    """Comments at the very start of the file that change how it is read."""
    found = {}
    for line in text.splitlines():
        if not (match := _DIRECTIVE.match(line.strip())):
            break
        found[match[1].lower()] = match[2]
    return found.get("syntax"), found.get("escape", "\\")


def _instructions(text: str, escape: str) -> Iterator[tuple[str, str]]:
    lines = iter(text.splitlines())
    for line in lines:
        whole = line.strip()
        if not whole or whole.startswith("#"):
            continue
        while whole.endswith(escape):
            following = next(lines, "").strip()
            if not following.startswith("#"):
                whole = f"{whole[:-1]} {following}"
        instruction, _, rest = whole.partition(" ")
        instruction = instruction.upper()
        if instruction == "ONBUILD":
            continue  # runs in builds that start from this image
        if instruction in ("RUN", "COPY", "ADD"):
            for _, end in _HEREDOC.findall(rest):
                while (body := next(lines, None)) is not None and body.strip() != end:
                    pass
        yield instruction, rest.strip()


def _expand(name: str, arguments: dict[str, str]) -> str:
    def value(match: re.Match[str]) -> str:
        found = arguments.get(match[1] or match[3]) or match[2]
        return match[0] if found is None else found

    expanded = _VARIABLE.sub(value, name)
    if expanded and not _REFERENCE.fullmatch(expanded):
        raise ToolError(
            f"The Dockerfile takes an image from {name!r}, and which one that is cannot be told before the build. "
            "Give each ARG in it a default value, or write the image out."
        )
    return expanded
