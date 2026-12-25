"""What code a Terraform plan would run, besides the providers of the large clouds.

A plan has the user's cloud credentials and the network, which the sandbox cannot take away. So a person decides
first when a project does more than describe infrastructure. This recognises the documented ways to do that. It
reads text, and is no proof that a project is harmless: that takes credentials that can only read.
"""

import hashlib
import json
import os
import re
from pathlib import Path

from pydantic import BaseModel

# They talk to their own cloud, or to nothing.
_QUIET = {
    "hashicorp/aws", "hashicorp/awscc", "hashicorp/google", "hashicorp/google-beta", "hashicorp/azurerm",
    "hashicorp/azuread", "azure/azapi", "hashicorp/archive", "hashicorp/assert", "hashicorp/cloudinit",
    "hashicorp/local", "hashicorp/null", "hashicorp/random", "hashicorp/time", "hashicorp/tls",
}  # fmt: skip
_REGISTRIES = ("registry.terraform.io/", "registry.opentofu.org/")
_STARTS_PROGRAMS = {
    "hashicorp/external": "runs the programs that the code names",
    "hashicorp/kubernetes": "can start the sign-in program named in the code or in a kubeconfig",
    "hashicorp/helm": "can start the sign-in program named in the code or in a kubeconfig, and post-renderers",
}
_PATTERNS = (
    (re.compile(r"\blocal_command\b"), "local_command runs a program"),
    (re.compile(r"\baws_lambda_invocation\b"), "aws_lambda_invocation can call a function while planning"),
)
# These also work in the settings of a backend, which init signs in to.
_SIGN_IN_PATTERNS = (
    (re.compile(r"\bcredential_process\b"), "credential_process runs a program"),
    (
        re.compile(r"\bshared_(config|credentials)_files?\b"),
        "an AWS configuration chosen by the code can run a program",
    ),
)
_SUFFIXES = (".tf", ".tofu", ".tf.json", ".tofu.json")


class PlanCode(BaseModel):
    programs: list[str] = []
    """Ways in which files of the project decide what runs. Any of its files can matter then."""
    providers: list[str] = []
    """Other providers. Their code is fixed by the lock file."""
    during_init: bool = False
    """Init can already run one of the programs."""
    fingerprint: str = ""
    """Changes with the providers and their checksums."""

    def __bool__(self) -> bool:
        return bool(self.programs or self.providers)


def inspect(directory: Path) -> PlanCode:
    """Read the configuration and its modules. Complete only after init, which selects providers and gets modules."""
    programs: list[str] = []
    sign_in: list[str] = []
    providers: list[str] = []
    if (directory / "terraform.d" / "plugins").exists():
        programs.append("terraform.d/plugins holds providers that come with the project")
    for folder in _modules(directory):
        for file in sorted(folder.iterdir()):
            if file.name.endswith(_SUFFIXES) and file.is_file():
                programs += _matches(file, directory, _PATTERNS)
                sign_in += _matches(file, directory, _SIGN_IN_PATTERNS)
    lock = directory / ".terraform.lock.hcl"
    text = lock.read_text(encoding="utf-8", errors="replace") if lock.is_file() else ""
    for source, body in re.findall(r'(?ms)^provider\s+"([^"]+)"\s*\{(.*?)^\}', text):
        name = next((source.removeprefix(host) for host in _REGISTRIES if source.startswith(host)), source)
        version = re.search(r'\bversion\s*=\s*"([^"]+)"', body)
        label = f"{name} {version[1] if version else ''}".strip()
        if reason := _STARTS_PROGRAMS.get(name):
            programs.append(f"provider {label} {reason}")
        elif name not in _QUIET:
            providers.append(label)
    return PlanCode(
        programs=sign_in + programs,
        providers=providers,
        during_init=bool(sign_in),
        fingerprint=hashlib.sha256(text.encode()).hexdigest(),
    )


def _modules(directory: Path) -> list[Path]:
    """The directory itself, and those of all modules it uses, as init recorded them."""
    folders = {directory}
    manifest = directory / ".terraform" / "modules" / "modules.json"
    if manifest.is_file():
        modules = json.loads(manifest.read_text(encoding="utf-8")).get("Modules", [])
        folders |= {directory / module["Dir"] for module in modules}
    return sorted(folder.resolve() for folder in folders if folder.is_dir())


def _matches(file: Path, directory: Path, patterns: tuple[tuple[re.Pattern[str], str], ...]) -> list[str]:
    name = os.path.relpath(file, directory.resolve())
    return [
        f"{name}:{number}: {reason}"
        for number, line in enumerate(file.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
        for pattern, reason in patterns
        if pattern.search(line) and not line.lstrip().startswith(("#", "//"))
    ]
