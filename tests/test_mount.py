import os
import subprocess

import pytest

from shuhpc import mount, terminal
from shuhpc.errors import APIError


class FakeClient:
    base = "https://hpc5000.shu.edu.cn"
    token = "t"

    def resolve_container(self, notebook_id, pod_name=None, container_name=None):
        return (
            "shu-ai",
            pod_name or "pod-0",
            container_name or "ctr-0",
            f"container {notebook_id}",
        )


@pytest.fixture
def fake_release(monkeypatch, tmp_path):
    """Point the bundled binary path at a temporary directory."""
    bin_path = tmp_path / mount.BIN_NAME
    monkeypatch.setattr(mount, "BUNDLED_BIN", bin_path)
    return bin_path


def make_bin(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def test_env_override_wins(monkeypatch, fake_release):
    monkeypatch.setenv("SHUHPC_FUSE_BIN", "/opt/custom-fuse")
    assert mount.fuse_bin() == "/opt/custom-fuse"


def test_fuse_bin_uses_release_build(monkeypatch, fake_release):
    monkeypatch.delenv("SHUHPC_FUSE_BIN", raising=False)
    make_bin(fake_release)
    assert mount.fuse_bin() == str(fake_release)


def test_fuse_bin_builds_when_missing(monkeypatch, fake_release):
    monkeypatch.delenv("SHUHPC_FUSE_BIN", raising=False)
    calls = {}

    def fake_build():
        calls["built"] = True
        make_bin(fake_release)
        return fake_release

    monkeypatch.setattr(mount, "build_binary", fake_build)
    assert mount.fuse_bin() == str(fake_release)
    assert calls["built"] is True


def test_fuse_bin_without_build_raises(monkeypatch, fake_release):
    monkeypatch.delenv("SHUHPC_FUSE_BIN", raising=False)
    with pytest.raises(APIError, match="cargo build"):
        mount.fuse_bin(build=False)


def test_build_binary_requires_cargo(monkeypatch, fake_release):
    monkeypatch.setattr(mount.shutil, "which", lambda _name: None)
    with pytest.raises(APIError, match="cargo"):
        mount.build_binary()


def test_build_binary_installs_into_package(monkeypatch, tmp_path):
    cargo_out = make_bin(tmp_path / "cargo-out" / mount.BIN_NAME)
    bundled = tmp_path / "pkg" / "bin" / mount.BIN_NAME
    monkeypatch.setattr(mount.shutil, "which", lambda _n: "/usr/bin/cargo")
    monkeypatch.setattr(mount.subprocess, "run", lambda *a, **k: _Proc(0))
    monkeypatch.setattr(mount, "CARGO_OUT", cargo_out)
    monkeypatch.setattr(mount, "BUNDLED_BIN", bundled)
    assert mount.build_binary() == bundled
    assert bundled.is_file()
    assert os.access(bundled, os.X_OK)


def test_build_binary_reports_failure(monkeypatch, fake_release):
    monkeypatch.setattr(mount.shutil, "which", lambda _name: "/usr/bin/cargo")
    monkeypatch.setattr(mount.subprocess, "run", lambda *a, **k: _Proc(101))
    with pytest.raises(APIError, match="101"):
        mount.build_binary()


class _Proc:
    def __init__(self, returncode):
        self.returncode = returncode


def test_build_binary_passes_wall_timeout(monkeypatch, tmp_path):
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return _Proc(0)

    monkeypatch.setattr(mount.shutil, "which", lambda _n: "/usr/bin/cargo")
    monkeypatch.setattr(mount.subprocess, "run", fake_run)
    monkeypatch.setattr(mount, "CARGO_OUT", make_bin(tmp_path / "out" / mount.BIN_NAME))
    monkeypatch.setattr(mount, "BUNDLED_BIN", tmp_path / "pkg" / "bin" / mount.BIN_NAME)
    mount.build_binary()
    assert seen["timeout"] == mount.BUILD_WALL_TIMEOUT


def test_build_binary_timeout_raises_api_error(monkeypatch):
    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(mount.shutil, "which", lambda _n: "/usr/bin/cargo")
    monkeypatch.setattr(mount.subprocess, "run", fake_run)
    with pytest.raises(APIError, match="took longer"):
        mount.build_binary()


def test_mount_volume_documents_background_requirement():
    doc = mount.mount_volume.__doc__ or ""
    assert "background" in doc


def test_build_hint_points_to_manifest():
    hint = mount.build_hint()
    assert "Cargo.toml" in hint
    assert "mount" in hint


def test_is_available_does_not_build(monkeypatch, fake_release):
    monkeypatch.delenv("SHUHPC_FUSE_BIN", raising=False)
    assert mount.is_available() is False
    monkeypatch.setenv("SHUHPC_FUSE_BIN", "/opt/custom-fuse")
    assert mount.is_available() is True


def test_is_available_true_when_built(monkeypatch, fake_release):
    monkeypatch.delenv("SHUHPC_FUSE_BIN", raising=False)
    make_bin(fake_release)
    assert mount.is_available() is True


def test_exec_cmd_uses_release_binary(monkeypatch, fake_release):
    monkeypatch.delenv("SHUHPC_FUSE_BIN", raising=False)
    make_bin(fake_release)
    argv, desc = terminal.exec_cmd(FakeClient(), 42502, command="ls")
    assert argv[0] == str(fake_release)
    assert "--command" in argv
    assert "42502" in desc


def test_mount_dir_points_at_repo_mount():
    assert mount.MOUNT_DIR.name == "mount"
    assert (mount.MOUNT_DIR / "Cargo.toml").is_file()
    assert os.access(mount.MOUNT_DIR / "Cargo.toml", os.R_OK)
