"""Check the first-use path for a source-only installed wheel."""

import sys
import sysconfig
from pathlib import Path
from types import SimpleNamespace

import pytest

from shuhpc import _native, mount, tui


def test_installed_rust_uses_versioned_cache(tmp_path, monkeypatch):
    pkg = tmp_path / "site-packages" / "shuhpc"
    rust = pkg / "_rust"
    rust.mkdir(parents=True)
    (rust / "Cargo.toml").touch()
    cache = tmp_path / "user-cache"
    monkeypatch.setattr(_native, "CACHE_DIR", cache)
    monkeypatch.setattr(_native, "version", lambda _: "0.2.1")
    assert _native.rust_paths(pkg) == (rust, cache / "rust" / "0.2.1" / sysconfig.get_platform())


@pytest.mark.skipif(sys.platform != "linux", reason="Linux Rust helpers")
@pytest.mark.parametrize(("module", "find_binary"), [(mount, mount.fuse_bin), (tui, tui.tui_bin)])
def test_installed_helper_builds_once_without_writing_to_package(
    tmp_path, monkeypatch, module, find_binary
):
    pkg = tmp_path / "site-packages" / "shuhpc"
    rust = pkg / "_rust"
    rust.mkdir(parents=True)
    target = tmp_path / "user-cache"
    output = target / "release" / module.BIN_NAME
    flags = []
    monkeypatch.setattr(module, "PKG_DIR", pkg)
    monkeypatch.setattr(module, "MOUNT_DIR", rust)
    monkeypatch.setattr(module, "TARGET_DIR", target)
    monkeypatch.setattr(module, "CARGO_OUT", output)
    monkeypatch.setattr(module, "BUNDLED_BIN", pkg / "bin" / module.BIN_NAME)
    monkeypatch.setattr(module.shutil, "which", lambda _: "/usr/bin/cargo")

    def build(argv: list[str], *, check: bool, **kwargs):
        assert not check
        if module is mount:
            assert kwargs.get("timeout") == mount.BUILD_WALL_TIMEOUT
        flags.extend(argv)
        output.parent.mkdir(parents=True)
        output.touch(mode=0o755)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", build)
    assert Path(find_binary()) == output
    assert Path(find_binary(build=False)) == output
    assert flags.count("build") == 1
    assert flags[flags.index("--manifest-path") + 1] == str(rust / "Cargo.toml")
    assert flags[flags.index("--target-dir") + 1] == str(target)
    assert not (pkg / "bin").exists()
