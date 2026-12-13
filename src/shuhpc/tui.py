"""Launcher for the interactive usage view.

Hands the terminal to the Rust front end ``shuhpc-tui``. **Interaction is not done
in Python**. Mouse reporting, escape-sequence parsing, raw mode and the alternate
screen all need byte-level precision. A hand-rolled Python version with termios +
select was tried once: arrow keys were swallowed by buffering, SGR mouse events
required computing rows/columns manually, and colors broke the width. So the whole
terminal layer is delegated to crossterm (``mount/src/tui``), and Python only fetches
data:

1. obtain a ``UsageReport``;
2. serialize it and feed it to ``shuhpc-tui`` via stdin;
3. when the ``r`` key needs fresh data, Rust runs the ``--refresh`` command we provide;
4. missing binary / failure to start / report parse failure -> fall back to static text
   rather than failing the command.

State such as tabs, ranges and machine types also lives on the Rust side
(``tui::App``); there is no second state machine in Python, otherwise the two sides
would drift apart.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from shuhpc._native import rust_paths
from shuhpc.usage import UsageReport

BIN_NAME = "shuhpc-tui"
PKG_DIR = Path(__file__).resolve().parent
BUNDLED_BIN = PKG_DIR / "bin" / BIN_NAME
MOUNT_DIR, TARGET_DIR = rust_paths(PKG_DIR)
CARGO_OUT = TARGET_DIR / "release" / BIN_NAME

#: Longest range used by the interactive view. The Rust front end fetches everything
#: at once; switching ranges is just slicing, no refetch.
MAX_DAYS = 365


class TuiUnavailable(RuntimeError):
    """Interactive front end unavailable (missing binary / cannot install / not a TTY)."""


def install_bundled(source: Path) -> Path:
    """Copy the build artifact into the package's bin/.

    Write to a temporary file then rename: overwriting a running binary directly causes ETXTBSY.
    """
    BUNDLED_BIN.parent.mkdir(parents=True, exist_ok=True)
    tmp = BUNDLED_BIN.with_suffix(".new")
    shutil.copy2(source, tmp)
    tmp.chmod(0o755)
    tmp.replace(BUNDLED_BIN)
    return BUNDLED_BIN


def build_binary() -> Path:
    """Build shuhpc-tui from checkout or packaged sources."""
    if sys.platform != "linux":
        raise TuiUnavailable(f"{BIN_NAME} can only be built on Linux")
    cargo = shutil.which("cargo")
    if cargo is None:
        raise TuiUnavailable(
            f"{BIN_NAME} not found and cargo is not installed.\n"
            "Install Rust, then run: cargo build --release --manifest-path "
            f"{MOUNT_DIR / 'Cargo.toml'}"
        )
    print(f"Building {BIN_NAME} (first use takes a few minutes)...", flush=True, file=sys.stderr)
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
            "--bin",
            BIN_NAME,
        ],
        check=False,
    )
    if proc.returncode != 0 or not CARGO_OUT.is_file():
        raise TuiUnavailable(f"failed to build {BIN_NAME} (cargo exit code {proc.returncode})")
    if MOUNT_DIR == PKG_DIR / "_rust":
        return CARGO_OUT
    return install_bundled(CARGO_OUT)


def tui_bin(build: bool = True) -> str:
    """Locate shuhpc-tui: env var -> packaged binary -> automatic build."""
    override = os.environ.get("SHUHPC_TUI_BIN")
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
    raise TuiUnavailable(f"{BIN_NAME} not found; build it first.")


def refresh_argv() -> list[str]:
    """Data-fetch command to run when the ``r`` key is pressed.

    Rust receives an argv array rather than a shell string: bypassing the shell avoids
    quoting/injection issues.
    """
    return [sys.executable, "-m", "shuhpc", "usage", "--json", "--days", str(MAX_DAYS)]


def is_interactive_available() -> bool:
    """Whether the interactive view is available: front end present and stdout is a TTY."""
    try:
        tui_bin(build=False)
    except TuiUnavailable:
        return False
    return sys.stdout.isatty()


def serve(report: UsageReport, json_payload: dict[str, Any] | None = None) -> int:
    """Hand the terminal to ``shuhpc-tui`` and wait for it to exit.

    ``json_payload`` defaults to ``report.to_dict()``. Returns Rust's exit code.
    """
    binary = tui_bin()
    payload = json.dumps(json_payload or report.to_dict(), ensure_ascii=False)
    proc = subprocess.run(
        [
            binary,
            "--refresh",
            json.dumps(refresh_argv(), ensure_ascii=False),
        ],
        input=payload.encode(),
        check=False,
    )
    if proc.returncode == 4:
        raise TuiUnavailable(
            "terminal initialization failed (current environment does not support "
            "raw mode / mouse reporting)"
        )
    return proc.returncode
