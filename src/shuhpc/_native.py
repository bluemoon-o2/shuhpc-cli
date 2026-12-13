"""Find Rust sources and a writable Cargo target directory for first-use builds."""

import sysconfig
from importlib.metadata import version
from pathlib import Path

from shuhpc.config import CACHE_DIR


def rust_paths(package: Path) -> tuple[Path, Path]:
    installed = package / "_rust"
    if (installed / "Cargo.toml").is_file():
        return installed, CACHE_DIR / "rust" / version("shuhpc-cli") / sysconfig.get_platform()
    checkout = package.parent.parent / "mount"
    return checkout, checkout / "target"
