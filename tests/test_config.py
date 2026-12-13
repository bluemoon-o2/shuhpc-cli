"""Tests for config reading, writing, and permissions."""

from __future__ import annotations

import pytest

from shuhpc import config


@pytest.fixture
def tmp_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    return tmp_path


def test_save_and_load(tmp_config):
    config.save_config({"token": "abc", "auth_type": "shu_auth"})
    cfg = config.load_config()
    assert cfg["token"] == "abc"
    assert cfg["auth_type"] == "shu_auth"


def test_config_file_permissions(tmp_config):
    config.save_config({"token": "secret"})
    mode = config.CONFIG_FILE.stat().st_mode & 0o777
    assert mode == 0o600


def test_load_missing_returns_empty(tmp_config):
    assert config.load_config() == {}


def test_clear(tmp_config):
    config.save_config({"token": "abc"})
    config.clear_config()
    assert not config.CONFIG_FILE.exists()
    assert config.load_config() == {}


def test_corrupted_config_raises(tmp_config):
    config.CONFIG_FILE.write_text("{not json", encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load_config()


def test_describe(tmp_config):
    config.save_config({"token": "abc", "auth_type": "shu_auth"})
    info = config.describe()
    assert info["logged_in"] is True
    assert info["auth_type"] == "shu_auth"
    assert info["config_file"] == str(config.CONFIG_FILE)
    assert info["profile"] == "default"


def test_profile_isolation(tmp_config):
    config.set_profile_override(None)
    config.save_config({"token": "tok-a"}, "work")
    config.save_config({"token": "tok-b"}, "lab")
    assert config.get_token("work") == "tok-a"
    assert config.get_token("lab") == "tok-b"
    assert config.list_profiles() == ["default", "lab", "work"]


def test_use_profile_switches_active(tmp_config):
    config.set_profile_override(None)
    config.use_profile("lab")
    assert config.resolve_profile() == "lab"
    assert config.get_token() is None  # lab is an empty profile
    config.save_config({"token": "tok-lab"})
    assert config.get_token() == "tok-lab"


def test_precedence_flag_over_env_over_active(tmp_config, monkeypatch):
    config.set_profile_override(None)
    config.use_profile("active-one")
    monkeypatch.setenv(config.PROFILE_ENV, "env-one")
    assert config.resolve_profile() == "env-one"
    config.set_profile_override("flag-one")
    assert config.resolve_profile() == "flag-one"
    config.set_profile_override(None)


def test_clear_specific_profile(tmp_config):
    config.set_profile_override(None)
    config.save_config({"token": "a"}, "work")
    config.save_config({"token": "b"}, "lab")
    config.clear_config("work")
    assert config.get_token("work") is None
    assert config.get_token("lab") == "b"


# ---------------------------------------------------------------------- #
# Headless / CI token: SHUHPC_TOKEN env var (never printed, fake values only)
# ---------------------------------------------------------------------- #
def test_env_token_is_used_when_set(tmp_config, monkeypatch):
    config.set_profile_override(None)
    config.save_config({"token": "file-token"})
    monkeypatch.setenv("SHUHPC_TOKEN", "env-token")
    assert config.get_token() == "env-token"


def test_env_token_takes_precedence_over_profile_config(tmp_config, monkeypatch):
    config.set_profile_override(None)
    config.save_config({"token": "file-default"})
    config.save_config({"token": "file-work"}, "work")
    monkeypatch.setenv("SHUHPC_TOKEN", "env-token")
    # The env token is profile-independent: it wins for every profile.
    assert config.get_token() == "env-token"
    assert config.get_token("work") == "env-token"
    assert config.get_token("missing-profile") == "env-token"


def test_unset_env_falls_back_to_config(tmp_config, monkeypatch):
    config.set_profile_override(None)
    monkeypatch.delenv("SHUHPC_TOKEN", raising=False)
    config.save_config({"token": "file-token"})
    assert config.get_token() == "file-token"
    # Explicit profile override still selects the file-based token.
    config.save_config({"token": "file-work"}, "work")
    config.set_profile_override("work")
    assert config.get_token() == "file-work"
    config.set_profile_override(None)


def test_blank_env_token_falls_back_to_config(tmp_config, monkeypatch):
    config.set_profile_override(None)
    config.save_config({"token": "file-token"})
    monkeypatch.setenv("SHUHPC_TOKEN", "   ")
    assert config.get_token() == "file-token"
