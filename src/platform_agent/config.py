"""Local configuration, stored outside the repository.

The config file is the source of truth. Two environment variables take priority over it:
PLATFORM_AGENT_DATA_DIR (where everything lives) and PLATFORM_AGENT_LOG_LEVEL.
"""

import ipaddress
import os
import re
import tempfile
import tomllib
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

import tomlkit
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

DEFAULT_DATA_DIR = Path("~/.platform-engineering-agent")

_CONTROLS_PROGRAMS = re.compile(r"PATH$|LD_|DYLD_|TF_CLI_ARGS|TF_LOG|TF_DATA_DIR|TF_REATTACH_PROVIDERS")


class ConfigError(Exception):
    """The configuration file cannot be used."""


class Source(BaseModel):
    """A system to read telemetry from. Its credential is kept elsewhere, never in this model."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["prometheus", "splunk"]
    url: str
    auth: Literal["none", "bearer", "basic"] = "none"
    token_env: str | None = None
    """Read the credential from this environment variable instead of the private file."""
    ca_file: Path | None = None

    @field_validator("url")
    @classmethod
    def _plain_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("the address must look like https://host:port")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("the address must not contain credentials, a query or a fragment")
        return value.rstrip("/")

    @model_validator(mode="after")
    def _credentials_need_encryption(self) -> Self:
        parts = urlsplit(self.url)
        if self.auth != "none" and parts.scheme == "http" and not _is_loopback(parts.hostname or ""):
            raise ValueError("credentials are sent only over https, or to this machine")
        return self


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_dir: Path
    workspaces: list[Path] = []
    sources: dict[str, Source] = {}
    memory_retention_days: int | None = Field(default=None, ge=1)
    """Operations unused for longer are deleted when the server starts. Without it, history is kept."""
    terraform_env: list[str] = []
    """Variables that terraform_plan may see besides the usual credentials. Code in the project can read them."""
    sandbox: bool = True
    """Isolate programs that run code of the project. Off only when the user accepts what that code could do."""
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @field_validator("log_level", mode="before")
    @classmethod
    def _uppercase(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("sources")
    @classmethod
    def _plain_names(cls, value: dict[str, Source]) -> dict[str, Source]:
        # A name is also the name of the credential file.
        for name in value:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name):
                raise ValueError(f"{name!r} is not a valid source name: use a-z, 0-9 and dashes")
        return value

    @field_validator("terraform_env")
    @classmethod
    def _plain_variables(cls, value: list[str]) -> list[str]:
        for name in value:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                raise ValueError(f"{name!r} is not the name of one variable. Patterns are not supported")
            if _CONTROLS_PROGRAMS.match(name):
                raise ValueError(f"{name} changes which code runs, so it cannot be passed on")
        return value

    def credential_path(self, source: str) -> Path:
        return self.data_dir / "config" / "credentials" / source

    @property
    def path(self) -> Path:
        return self.data_dir / "config" / "config.toml"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "memory" / "operations.db"

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "memory" / "artifacts"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def tools_dir(self) -> Path:
        return self.data_dir / "tools"

    @property
    def log_path(self) -> Path:
        return self.data_dir / "logs" / "server.jsonl"


def data_dir() -> Path:
    return Path(os.environ.get("PLATFORM_AGENT_DATA_DIR") or DEFAULT_DATA_DIR).expanduser().absolute()


def load_config(root: Path | None = None) -> Config:
    root = root or data_dir()
    path = root / "config" / "config.toml"
    try:
        values = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if level := os.environ.get("PLATFORM_AGENT_LOG_LEVEL"):
            values["log_level"] = level
        return Config(data_dir=root, **values)
    except (ValidationError, tomllib.TOMLDecodeError, UnicodeDecodeError, TypeError) as error:
        raise ConfigError(f"Invalid configuration in {path}: {error}") from error


def ensure_data_dir(config: Config) -> None:
    """Create the data directories, readable only by the current user."""
    for name in ("", "config", "config/credentials", "memory", "memory/artifacts", "logs", "cache", "tools"):
        directory = config.data_dir / name
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)


def save_config(config: Config) -> None:
    ensure_data_dir(config)
    document = tomlkit.document()
    document.add(tomlkit.comment("Managed by `platform-agent`. Keep secrets out of this file."))
    document["log_level"] = config.log_level
    document["workspaces"] = [str(workspace) for workspace in config.workspaces]
    if config.memory_retention_days is not None:
        document["memory_retention_days"] = config.memory_retention_days
    if config.terraform_env:
        document["terraform_env"] = config.terraform_env
    if not config.sandbox:
        document["sandbox"] = False
    if config.sources:
        document["sources"] = {
            name: source.model_dump(mode="json", exclude_defaults=True) for name, source in config.sources.items()
        }
    write_private(config.path, tomlkit.dumps(document))


def write_private(path: Path, content: str) -> None:
    """Replace a file atomically with mode 0600, so a crash cannot leave it half written."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
