"""Configuration management: multiple profiles, layered overrides and token persistence.

The directory is ``~/.shuhpc/`` (overridable with ``SHUHPC_HOME``). Configuration
precedence (high to low):

1. command-line ``--profile``;
2. environment variable ``SHUHPC_PROFILE``;
3. ``active`` in the config file;
4. ``default``.

The config file uses a single structure: ``{"profiles": {"default": {...}}, "active": "default"}``,
with permissions 0600. The old flat single-profile file is no longer compatible and
must be migrated manually.

Token precedence (high to low):

1. environment variable ``SHUHPC_TOKEN`` (headless / CI / agent path);
2. ``token`` in the resolved profile's config file (browser-session path).

``SHUHPC_TOKEN`` is profile-independent: when set, it is returned for every profile and
the config file is not consulted. It is intentionally read from the environment rather
than a CLI argument so the credential never appears in argv / shell history / process
listings, and it is redacted from logs by shuhpc.logs. When the variable is unset,
token lookup behaves exactly as before (file-based, honouring the profile override).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from shuhpc.errors import ConfigError

HOME_DIR = Path(os.environ.get("SHUHPC_HOME", Path.home() / ".shuhpc"))
CONFIG_DIR = HOME_DIR
CONFIG_FILE = HOME_DIR / "config.json"
CACHE_DIR = HOME_DIR / "cache"

DEFAULT_BASE = os.environ.get("SHUHPC_BASE", "https://hpc5000.shu.edu.cn")
DEFAULT_PROFILE = "default"
PROFILE_ENV = "SHUHPC_PROFILE"
TOKEN_ENV = "SHUHPC_TOKEN"

# Injected by the CLI's --profile; stays None outside the CLI, falling back to env/active/default.
_profile_override: str | None = None


def set_profile_override(profile: str | None) -> None:
    """Inject command-line profile precedence (called on each CLI entry, no cross-call leakage)."""
    global _profile_override
    _profile_override = profile or None


def resolve_profile(explicit: str | None = None) -> str:
    """Resolve the current profile via --profile > SHUHPC_PROFILE > file active > default."""
    for candidate in (explicit, _profile_override, os.environ.get(PROFILE_ENV)):
        if candidate:
            return candidate
    raw = _read_raw()
    active = raw.get("active")
    return active if isinstance(active, str) and active else DEFAULT_PROFILE


def ensure_dirs() -> None:
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _read_raw() -> dict[str, Any]:
    if not CONFIG_FILE.exists():
        return {}
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ConfigError(f"config file corrupted: {CONFIG_FILE} ({exc})") from exc
    if not isinstance(data, dict):
        raise ConfigError(
            f"invalid config file format: {CONFIG_FILE} (top level must be an object)"
        )
    return data


def _write_raw(raw: dict[str, Any]) -> None:
    try:
        ensure_dirs()
        CONFIG_FILE.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(CONFIG_FILE, 0o600)
    except OSError as exc:
        raise ConfigError(f"failed to write config: {CONFIG_FILE} ({exc})") from exc


def _profiles(raw: dict[str, Any]) -> dict[str, Any]:
    profiles = raw.get("profiles")
    return dict(profiles) if isinstance(profiles, dict) else {}


def load_config(profile: str | None = None) -> dict[str, Any]:
    """Read the config for a profile; return an empty dict if absent."""
    return dict(_profiles(_read_raw()).get(profile or resolve_profile(), {}))


def save_config(cfg: dict[str, Any], profile: str | None = None) -> None:
    """Write a profile with permissions 0600."""
    name = profile or resolve_profile()
    raw = _read_raw()
    profiles = _profiles(raw)
    profiles[name] = dict(cfg)
    raw["profiles"] = profiles
    raw.setdefault("active", name)
    _write_raw(raw)


def list_profiles() -> list[str]:
    """List saved profiles (always includes default)."""
    names = set(_profiles(_read_raw()))
    names.add(DEFAULT_PROFILE)
    return sorted(names)


def use_profile(profile: str) -> None:
    """Switch the active profile (create an empty one if absent)."""
    raw = _read_raw()
    profiles = _profiles(raw)
    profiles.setdefault(profile, {})
    raw["profiles"] = profiles
    raw["active"] = profile
    _write_raw(raw)


def get_token(profile: str | None = None) -> str | None:
    """Resolve the platform token: ``SHUHPC_TOKEN`` env > profile config file.

    The environment variable is the documented headless/CI/agent path: it is
    profile-independent, never passed as a CLI argument (so it stays out of argv),
    and is redacted from logs by ``shuhpc.logs``. It takes precedence over any
    file-based token; when it is unset (or blank), fall back to the resolved
    profile's config file exactly as before, so the explicit profile override
    still selects the file-based credential.
    """
    env_token = os.environ.get(TOKEN_ENV)
    if env_token and env_token.strip():
        return env_token
    return load_config(profile).get("token")


def get_auth_type(profile: str | None = None) -> str | None:
    return load_config(profile).get("auth_type")


def clear_config(profile: str | None = None) -> None:
    """Clear a profile; with none specified, clear the entire config file (old logout semantics)."""
    if profile is None:
        CONFIG_FILE.unlink(missing_ok=True)
        return
    raw = _read_raw()
    profiles = _profiles(raw)
    profiles.pop(profile, None)
    raw["profiles"] = profiles
    if raw.get("active") == profile:
        raw["active"] = DEFAULT_PROFILE
    if profiles:
        _write_raw(raw)
    else:
        CONFIG_FILE.unlink(missing_ok=True)


def describe(profile: str | None = None) -> dict[str, Any]:
    name = profile or resolve_profile()
    cfg = load_config(name)
    return {
        "home_dir": str(HOME_DIR),
        "config_file": str(CONFIG_FILE),
        "cache_dir": str(CACHE_DIR),
        "profile": name,
        "active_profile": resolve_profile(),
        "profiles": list_profiles(),
        "base_url": DEFAULT_BASE,
        "logged_in": bool(cfg.get("token")),
        "auth_type": cfg.get("auth_type"),
        "username": cfg.get("username"),
        "source": cfg.get("source"),
    }
