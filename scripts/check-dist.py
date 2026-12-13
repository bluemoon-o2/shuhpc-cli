"""Reject release artifacts with missing Rust sources or incorrectly tagged helpers."""

import stat
import sys
import tarfile
import zipfile
from pathlib import Path


def main(dist: Path) -> None:
    (wheel,) = dist.glob("*.whl")
    (sdist,) = dist.glob("*.tar.gz")
    if not wheel.name.endswith("-py3-none-linux_x86_64.whl"):
        raise SystemExit(f"Unexpected release wheel tag: {wheel.name}")

    with zipfile.ZipFile(wheel) as archive:
        (metadata,) = [name for name in archive.namelist() if name.endswith(".dist-info/WHEEL")]
        contents = archive.read(metadata).decode().splitlines()
        if "Root-Is-Purelib: false" not in contents or "Tag: py3-none-linux_x86_64" not in contents:
            raise SystemExit("Incorrect platform metadata in release wheel")
        for helper in ("shuhpc-fuse", "shuhpc-tui"):
            path = f"shuhpc/bin/{helper}"
            locations = [
                name
                for name in archive.namelist()
                if name == path or name.endswith(f".data/purelib/{path}")
            ]
            if len(locations) != 1:
                raise SystemExit(f"Release wheel must contain exactly one {path}")
            info = archive.getinfo(locations[0])
            with archive.open(info) as binary:
                header = binary.read(20)
            # ELF64, little endian, EM_X86_64, and executable permission bits.
            if (
                header[:6] != b"\x7fELF\x02\x01"
                or header[18:20] != b"\x3e\x00"
                or not (info.external_attr >> 16) & stat.S_IXUSR
            ):
                raise SystemExit(f"Release wheel has an invalid Linux x86_64 helper: {path}")

    with tarfile.open(sdist) as archive:
        paths = {name.partition("/")[2] for name in archive.getnames()}
    required = {"mount/Cargo.toml", "mount/Cargo.lock", "mount/src/main.rs", "mount/src/tui_main.rs"}
    if missing := required - paths:
        raise SystemExit(f"Missing Rust sources in sdist: {', '.join(sorted(missing))}")
    if any(path.startswith(("mount/target/", "src/shuhpc/bin/")) for path in paths):
        raise SystemExit("Source distribution contains compiled helpers")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
