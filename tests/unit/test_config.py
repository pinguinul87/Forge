from pathlib import Path

import pytest

from platform_agent.config import Config, ConfigError, load_config, save_config


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "data"
    monkeypatch.setenv("PLATFORM_AGENT_DATA_DIR", str(path))
    monkeypatch.delenv("PLATFORM_AGENT_LOG_LEVEL", raising=False)
    return path


def test_defaults_without_a_file(data_dir: Path) -> None:
    config = load_config()
    assert config.workspaces == []
    assert config.db_path == data_dir / "memory" / "operations.db"


def test_saved_config_is_private_and_loads_back(data_dir: Path, tmp_path: Path) -> None:
    save_config(Config(data_dir=data_dir, workspaces=[tmp_path / 'we"ird']))
    assert load_config().workspaces == [tmp_path / 'we"ird']
    assert (data_dir / "config/config.toml").stat().st_mode & 0o777 == 0o600
    for directory in (data_dir, data_dir / "config", data_dir / "memory", data_dir / "logs"):
        assert directory.stat().st_mode & 0o777 == 0o700


def test_retention_is_kept_when_something_else_is_saved(data_dir: Path) -> None:
    save_config(Config(data_dir=data_dir, memory_retention_days=90))
    save_config(load_config())
    assert load_config().memory_retention_days == 90


def test_allowed_variables_are_kept_when_something_else_is_saved(data_dir: Path) -> None:
    save_config(Config(data_dir=data_dir, terraform_env=["CLOUDFLARE_API_TOKEN"]))
    save_config(load_config())
    assert load_config().terraform_env == ["CLOUDFLARE_API_TOKEN"]


@pytest.mark.security
@pytest.mark.parametrize(
    "name",
    ["", "*", "AWS_*", "A B", "A=1", "PATH", "LD_PRELOAD", "DYLD_X", "TF_CLI_ARGS_plan", "TF_LOG"],
)
def test_variable_that_is_a_pattern_or_changes_what_runs_is_refused(data_dir: Path, name: str) -> None:
    with pytest.raises(ValueError, match="terraform_env"):
        Config(data_dir=data_dir, terraform_env=[name])


def test_environment_overrides_log_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLATFORM_AGENT_LOG_LEVEL", "debug")
    assert load_config().log_level == "DEBUG"


@pytest.mark.parametrize(
    "content",
    ["workspaces = 'not a list'", "log_level = 'LOUD'", "typo_key = 1", "not toml [", "memory_retention_days = 0"],
)
def test_invalid_config_is_a_clear_error(data_dir: Path, content: str) -> None:
    (data_dir / "config").mkdir(parents=True)
    (data_dir / "config/config.toml").write_text(content)
    with pytest.raises(ConfigError, match=r"config\.toml"):
        load_config()
