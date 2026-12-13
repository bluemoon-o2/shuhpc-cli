"""FUSE mounting and container terminal: invokes the shuhpc-fuse binary.

Native wheels bundle the binary; source-only wheels build it in the user cache on Linux.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from shuhpc._native import rust_paths
from shuhpc.client import ShuhpcClient
from shuhpc.config import CACHE_DIR
from shuhpc.errors import APIError

BIN_NAME = "shuhpc-fuse"
PKG_DIR = Path(__file__).resolve().parent
BUNDLED_BIN = PKG_DIR / "bin" / BIN_NAME
MOUNT_DIR, TARGET_DIR = rust_paths(PKG_DIR)
CARGO_OUT = TARGET_DIR / "release" / BIN_NAME

# A cold first build compiles all Rust dependencies and can take several minutes; cap it
# so a broken toolchain cannot hang the CLI forever, but leave enough room for the build.
BUILD_WALL_TIMEOUT = 600.0


def install_bundled(source: Path) -> Path:
    """Copy the build artifact into the package's bin/ so pip installs and uninstalls it.

    Write to a temporary file then rename: overwriting a running (mounted) binary directly
    causes ETXTBSY.
    """
    BUNDLED_BIN.parent.mkdir(parents=True, exist_ok=True)
    tmp = BUNDLED_BIN.with_suffix(".new")
    shutil.copy2(source, tmp)
    tmp.chmod(0o755)
    tmp.replace(BUNDLED_BIN)
    return BUNDLED_BIN


def build_binary() -> Path:
    """Build the binary from checkout or packaged sources and return its path."""
    if sys.platform != "linux":
        raise APIError(f"{BIN_NAME} can only be built on Linux")
    cargo = shutil.which("cargo")
    if cargo is None:
        raise APIError(
            f"{BIN_NAME} not found and cargo is not installed.\n"
            f"Install Rust, then run: {build_hint()}"
        )
    print(f"Building {BIN_NAME} (first use takes a few minutes)...", flush=True, file=sys.stderr)
    try:
        proc = subprocess.run(
            [
                cargo,
                "build",
                "--release",
                "--locked",
                "--manifest-path",
                str(MOUNT_DIR / "Cargo.toml"),
                "--target-dir",
                str(TARGET_DIR),
            ],
            check=False,
            timeout=BUILD_WALL_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise APIError(
            f"building {BIN_NAME} took longer than {int(BUILD_WALL_TIMEOUT)}s; "
            f"build it manually instead: {build_hint()}"
        ) from exc
    if proc.returncode != 0 or not CARGO_OUT.is_file():
        raise APIError(f"failed to build {BIN_NAME} (cargo exit code {proc.returncode})")
    if MOUNT_DIR == PKG_DIR / "_rust":
        return CARGO_OUT
    return install_bundled(CARGO_OUT)


def fuse_bin(build: bool = True) -> str:
    """Locate shuhpc-fuse: env var -> packaged binary -> automatic build."""
    override = os.environ.get("SHUHPC_FUSE_BIN")
    if override:
        return override
    if BUNDLED_BIN.is_file() and os.access(BUNDLED_BIN, os.X_OK):
        return str(BUNDLED_BIN)
    if (
        sys.platform == "linux"
        and MOUNT_DIR == PKG_DIR / "_rust"
        and CARGO_OUT.is_file()
        and os.access(CARGO_OUT, os.X_OK)
    ):
        return str(CARGO_OUT)
    if build:
        return str(build_binary())
    raise APIError(f"{BIN_NAME} not found; build it first: {build_hint()}")


def build_hint() -> str:
    return f"cargo build --release --manifest-path {MOUNT_DIR / 'Cargo.toml'}"


def mount_volume(
    client: ShuhpcClient,
    volume_id: int,
    mountpoint: str,
    *,
    debug: bool = False,
) -> int:
    """Invoke the Rust binary to mount a data volume to a local directory.

    This blocks in the foreground for the lifetime of the mount by design (FUSE must
    keep serving requests); it is *not* given a wall-clock timeout. Agents must run
    ``volume mount`` in the background / a long-lived session (e.g. ``&``, ``nohup``,
    a tmux pane or an async tool call), otherwise the call never returns.
    """
    binary = fuse_bin()
    mountpoint = os.path.abspath(os.path.expanduser(mountpoint))
    if not os.path.isdir(mountpoint):
        raise APIError(f"mount point does not exist or is not a directory: {mountpoint}")

    volume = client.find_volume(volume_id)
    if volume is None:
        raise APIError(f"volume ID {volume_id} not found")
    if not volume.pods:
        raise APIError(f"volume {volume_id} is not mounted to any container; cannot mount")

    pod = volume.pods[0]
    containers = client.get_containers(volume.namespace, pod)
    if not containers:
        raise APIError("could not retrieve container list")
    container = containers[0]
    home = container.WorkingDir or "/home/jovyan"

    cache_dir = CACHE_DIR / "mount" / str(volume_id)
    cache_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        binary,
        "mount",
        "--base",
        client.base,
        "--volume",
        str(volume_id),
        "--volume-name",
        volume.name,
        "--namespace",
        volume.namespace,
        "--pod-name",
        pod,
        "--container-name",
        container.Name,
        "--home",
        home,
        "--cache",
        str(cache_dir),
        mountpoint,
    ]
    if debug:
        cmd.append("--debug")

    from shuhpc import logs

    logs.audit(
        "volume.mount",
        target=str(volume_id),
        detail={"mountpoint": mountpoint, "pod": pod, "namespace": volume.namespace},
    )
    logs.log(f"mounting volume={volume_id} -> {mountpoint}")
    try:
        proc = subprocess.run(cmd, check=False, env=child_env(client.token))
    except KeyboardInterrupt:
        logs.audit("volume.mount", target=str(volume_id), status="interrupted")
        return 0
    logs.audit(
        "volume.mount", target=str(volume_id), status="ok" if proc.returncode == 0 else "error"
    )
    return proc.returncode


def child_env(token: str | None = None) -> dict[str, str]:
    """Child process environment: inject token and RUST_LOG.

    The token deliberately goes through an env var rather than a command-line argument:
    argv shows up in `ps` output, letting other users on the same machine read the JWT
    and impersonate the identity.
    """
    from shuhpc import logs

    env = dict(os.environ)
    if logs.debug_enabled():
        env.setdefault("RUST_LOG", "debug")
    if token:
        env["SHUHPC_TOKEN"] = token
    return env


def unmount(mountpoint: str) -> None:
    """Unmount a mount point."""
    from shuhpc import logs

    logs.audit("volume.umount", target=mountpoint)
    mountpoint = os.path.abspath(os.path.expanduser(mountpoint))
    for cmd in (["fusermount3", "-u", mountpoint], ["fusermount", "-u", mountpoint]):
        try:
            subprocess.run(cmd, check=True, capture_output=True)
            return
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
    raise APIError(f"failed to unmount: {mountpoint} (possibly not mounted)")


def is_available() -> bool:
    """Check whether the binary is ready (without triggering a build)."""
    if os.environ.get("SHUHPC_FUSE_BIN"):
        return True
    return BUNDLED_BIN.is_file() and os.access(BUNDLED_BIN, os.X_OK)
