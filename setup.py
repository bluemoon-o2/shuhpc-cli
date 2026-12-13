"""Build and package the optional Linux Rust helpers."""

import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

from setuptools import setup
from setuptools.command.bdist_wheel import bdist_wheel
from setuptools.command.build_py import build_py
from setuptools.command.editable_wheel import editable_wheel

ROOT = Path(__file__).parent.resolve()
MOUNT_DIR = ROOT / "mount"
BINARIES = ("shuhpc-fuse", "shuhpc-tui")
BUNDLE_DIR = ROOT / "src" / "shuhpc" / "bin"


def native_enabled() -> bool:
    return (
        sys.platform == "linux"
        and not os.environ.get("SHUHPC_SKIP_RUST_BUILD")
        and shutil.which("cargo") is not None
    )


def build_rust(destination: Path) -> None:
    target_dir = MOUNT_DIR / "target"
    subprocess.run(
        [
            "cargo",
            "build",
            "--release",
            "--locked",
            "--manifest-path",
            str(MOUNT_DIR / "Cargo.toml"),
            "--target-dir",
            str(target_dir),
        ],
        check=True,
    )
    binaries = [target_dir / "release" / name for name in BINARIES]
    # Check that both outputs exist and can run before replacing either helper.
    for binary in binaries:
        subprocess.run([str(binary), "--version"], check=True, stdout=subprocess.DEVNULL)
    destination.mkdir(parents=True, exist_ok=True)
    for binary in binaries:
        bundled = destination / binary.name
        tmp = bundled.with_suffix(".new")
        shutil.copy2(binary, tmp)
        tmp.replace(bundled)


class BuildPy(build_py):
    def run(self) -> None:
        super().run()
        if self.dry_run or self.editable_mode:
            return

        package = Path(self.build_lib) / "shuhpc"
        # build/ can be reused across native and source-only wheel builds.
        for directory in ("bin", "_rust"):
            previous = package / directory
            if previous.exists():
                shutil.rmtree(previous)
        if native_enabled():
            build_rust(package / "bin")
        else:
            # First-use Cargo builds need the manifest, lockfile, and complete crate source.
            rust = package / "_rust"
            shutil.copytree(MOUNT_DIR / "src", rust / "src")
            for name in ("Cargo.toml", "Cargo.lock"):
                shutil.copy2(MOUNT_DIR / name, rust / name)


class EditableWheel(editable_wheel):
    def run(self) -> None:
        if native_enabled():
            build_rust(BUNDLE_DIR)
        super().run()


class PlatformWheel(bdist_wheel):
    def finalize_options(self) -> None:
        super().finalize_options()
        self.root_is_pure = not native_enabled()

    def get_tag(self) -> tuple[str, str, str]:
        if not self.root_is_pure:
            # Standalone Rust executables are platform-specific, not Python-ABI-specific.
            platform = sysconfig.get_platform().replace("-", "_").replace(".", "_")
            return "py3", "none", platform
        return "py3", "none", "any"


setup(cmdclass={"build_py": BuildPy, "editable_wheel": EditableWheel, "bdist_wheel": PlatformWheel})
