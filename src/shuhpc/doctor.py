"""One-shot health check: environment, login state, channel, mounts, credential leaks.

Read-only; does not modify any state.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

from shuhpc import __version__, config, logs
from shuhpc.errors import ShuhpcError

PASS = "pass"
WARN = "warn"
INFO = "info"


@dataclass
class Check:
    level: str
    title: str
    detail: str = ""


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, level: str, title: str, detail: str = "") -> None:
        self.checks.append(Check(level, title, detail))

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c.level == WARN)

    def render(self) -> str:
        # Use text tags instead of ✓/✗ icons: scripts and agents read text,
        # icons add no information here, just noise from three multibyte characters.
        tag = {PASS: "PASS", WARN: "FAIL", INFO: "INFO"}
        lines = []
        for c in self.checks:
            line = f"{tag.get(c.level, '????')}  {c.title}"
            if c.detail:
                line += f"  {c.detail}"
            lines.append(line)
        lines.append(f"Passed {len(self.checks) - self.failed} checks, {self.failed} issues.")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "version": __version__,
            "ok": self.failed == 0,
            "failed": self.failed,
            "checks": [
                {"level": c.level, "title": c.title, "detail": c.detail} for c in self.checks
            ],
        }


def _fuse_pids() -> list[int]:
    """Match shuhpc-fuse exactly by process name.

    Also covers leftover hpc5000-fuse processes from before an upgrade. Do not use
    `pgrep -f shuhpc-fuse`: the pattern string appears in the shell command line that
    executes it, so the match also catches its own parent process.
    """
    pids: list[int] = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            comm = (proc / "comm").read_text().strip()
        except OSError:
            continue
        if comm in ("shuhpc-fuse", "hpc5000-fuse"):
            pids.append(int(proc.name))
    return sorted(pids)


def _cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace")


def run() -> Report:
    r = Report()

    # ---- Environment ----
    r.add(PASS, "CLI available", f"shuhpc {__version__}")
    if os.name == "posix":
        fusermount = shutil.which("fusermount3") or shutil.which("fusermount")
        if fusermount:
            r.add(PASS, "FUSE unmount tool", fusermount)
        else:
            r.add(WARN, "FUSE unmount tool missing", "install fuse3 for volume umount to work")

    from shuhpc import mount

    if mount.is_available():
        r.add(PASS, "Rust binary ready", str(mount.BUNDLED_BIN))
    else:
        r.add(
            WARN,
            "Rust binary missing",
            "first exec/mount builds it automatically; otherwise run "
            "cargo build --release --manifest-path mount/Cargo.toml",
        )

    # ---- Login state ----
    token = config.get_token()
    if token:
        r.add(PASS, "logged in", config.describe().get("base_url", ""))
    else:
        r.add(WARN, "not logged in", "shuhpc login")

    # ---- Credential exposure ----
    leaked = [pid for pid in _fuse_pids() if "eyJhbGciOi" in _cmdline(pid)]
    if leaked:
        r.add(
            WARN,
            "JWT in command line",
            f"PID {', '.join(map(str, leaked))} (credential leak risk)",
        )
    else:
        r.add(PASS, "no credentials in mount process command line")

    cfg = Path(config.describe()["config_file"])
    if cfg.exists():
        mode = stat.S_IMODE(cfg.stat().st_mode)
        if mode & 0o077:
            r.add(
                WARN,
                "config.json permissions too open",
                f"{oct(mode)}, should be 600: chmod 600 {cfg}",
            )
        else:
            r.add(PASS, "config.json permissions safe", oct(mode))
    else:
        r.add(INFO, "no config file yet", str(cfg))

    # ---- Mount status ----
    pids = _fuse_pids()
    if pids:
        r.add(INFO, "active mounts", "PID " + ", ".join(map(str, pids)))
    else:
        r.add(INFO, "no active mounts")

    # ---- Channel connectivity ----
    notebook_id = _probe_notebook_id()
    if notebook_id is None:
        r.add(INFO, "skipping channel test", "no container available")
    else:
        try:
            from shuhpc.terminal import run_capture

            rc, stdout, _ = run_capture(
                _client_for_probe(), notebook_id, "echo shuhpc-doctor", timeout=20.0
            )
            if rc == 0 and "shuhpc-doctor" in stdout:
                r.add(PASS, "container terminal channel OK", f"container {notebook_id}")
            else:
                r.add(
                    WARN,
                    "container terminal channel abnormal",
                    f"container {notebook_id} rc={rc}",
                )
        except (ShuhpcError, OSError) as exc:
            r.add(WARN, "container terminal channel failed", str(exc))

    # ---- Logs ----
    if logs.RUN_LOG.exists():
        r.add(INFO, "run log", f"{logs.RUN_LOG} (view with shuhpc log -n 20)")
    else:
        r.add(INFO, "no run log yet")

    return r


def _client_for_probe():
    from shuhpc.client import ShuhpcClient

    return ShuhpcClient(token=config.get_token())


def _probe_notebook_id() -> int | None:
    """Find an available container for the channel probe."""
    try:
        client = _client_for_probe()
        if not config.get_token():
            return None
        for nb in client.list_notebooks(size=20):
            if str(nb.status).lower() in {"running", "succeeded", ""}:
                return nb.id
    except (ShuhpcError, OSError, ValueError):
        return None
    return None


def main() -> int:
    report = run()
    if "--json" in sys.argv[1:]:
        import json

        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(report.render())
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
