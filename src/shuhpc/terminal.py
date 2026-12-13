"""Container terminal: delegates to the native Rust shuhpc-fuse exec binary.

It shares the same implementation as mount write operations. The platform's Web
terminal is a WebSocket + anonymous TTY protocol, no longer reimplemented in Python:
- non-interactive (--command): Rust handles handshake, command dispatch, __SHUHPC_RC_*
  exit-code parsing and output cleaning;
- interactive: Rust handles raw mode, byte-by-byte stdin forwarding, SIGWINCH resize
  and stdout echo.

Interactive mode uses os.execv to replace the current process with the Rust binary
(stdio passes through, exit code is preserved naturally); do not forward pipes via
subprocess, since Python's close_fds breaks the stdin pipe.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

import typer

from shuhpc import logs
from shuhpc.client import ShuhpcClient
from shuhpc.errors import APIError, NotFoundError
from shuhpc.mount import fuse_bin


def resolve_target(
    client: ShuhpcClient,
    notebook_id: int | None = None,
    pod_name: str | None = None,
    container_name: str | None = None,
) -> tuple[str, str, str, str]:
    """Resolve namespace/pod/container from --id.

    Return (namespace, pod, container, description).
    """
    if notebook_id is None:
        raise NotFoundError("specify a container with --id (see shuhpc gpu list)")
    return client.resolve_container(notebook_id, pod_name=pod_name, container_name=container_name)


def exec_cmd(
    client: ShuhpcClient,
    notebook_id: int,
    *,
    command: str | None = None,
    timeout: float = 10.0,
    pod_name: str | None = None,
    container_name: str | None = None,
) -> tuple[list[str], str]:
    """Build shuhpc-fuse exec arguments; return (argv, container description)."""
    namespace, pod, container, desc = resolve_target(
        client, notebook_id, pod_name=pod_name, container_name=container_name
    )
    argv = [
        fuse_bin(),
        "exec",
        "--base",
        client.base,
        "--namespace",
        namespace,
        "--pod-name",
        pod,
        "--container-name",
        container,
        "--timeout",
        str(max(1, int(timeout))),
    ]
    if command is not None:
        argv += ["--command", command]
    return argv, desc


_JOB_NOTICE_RE = re.compile(r"^\s*\[\d+\]([+-]?)\s+(.*)$")
_JOB_STATES = {"Done", "Running", "Stopped", "Terminated", "Killed", "Suspended"}


def _is_job_notice(line: str) -> bool:
    """Recognize shell background-job notifications (e.g. `[1] 15632`, `[1]+ Done`)."""
    m = _JOB_NOTICE_RE.match(line)
    if not m:
        return False
    body = m.group(2).strip()
    if body.isdigit():
        return True
    return body.split(" ", 1)[0] in _JOB_STATES


def trim_shell_noise(text: str) -> str:
    """Strip leading/trailing blank lines and background-job notices from shell startup.

    Rust's clean_term_output does the same; this is a second layer so that a bundled
    old binary that was not rebuilt is still clean (blank lines/job numbers echoed into
    JSON are a pure waste of tokens).
    """
    lines = [line for line in text.splitlines() if not _is_job_notice(line)]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def child_env(token: str | None = None) -> dict[str, str]:
    """Child process environment: inject token and RUST_LOG.

    The token deliberately goes through an env var rather than a command-line argument:
    argv shows up in `ps` output, letting other users on the same machine read the JWT
    and impersonate the identity.
    """
    env = dict(os.environ)
    if logs.debug_enabled():
        env.setdefault("RUST_LOG", "debug")
    if token:
        env["SHUHPC_TOKEN"] = token
    return env


# Native children must not be able to hang the CLI forever: the Rust-side ``--timeout``
# bounds the remote command, but the handshake/transport can still stall. Keep a generous
# wall-clock cap, always at least the requested command timeout plus some headroom so a
# legitimately long command is not killed early.
CHILD_WALL_TIMEOUT = 300.0
CHILD_WALL_GRACE = 30.0


def _wall_timeout(command_timeout: float) -> float:
    """Wall-clock cap for the child, never shorter than the Rust-side command timeout."""
    return max(CHILD_WALL_TIMEOUT, float(command_timeout) + CHILD_WALL_GRACE)


def _run_child(
    argv: list[str], env: dict[str, str], command_timeout: float, label: str
) -> subprocess.CompletedProcess[str]:
    """Run a native child with a hard wall-clock timeout.

    Convert ``subprocess.TimeoutExpired`` into ``APIError`` so callers emit a proper
    error envelope and documented exit code instead of hanging indefinitely.
    """
    wall = _wall_timeout(command_timeout)
    try:
        return subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            close_fds=False,
            env=env,
            timeout=wall,
        )
    except subprocess.TimeoutExpired as exc:
        raise APIError(
            f"{label} timed out after {int(wall)}s (wall-clock limit); "
            "the native helper did not finish. Check container/network connectivity "
            "or raise the command --timeout."
        ) from exc


def run_command(
    client: ShuhpcClient,
    notebook_id: int,
    command: str,
    timeout: float = 10.0,
) -> tuple[int, str]:
    """Non-interactive: run one command and capture output; return (exit code, output text)."""
    argv, _desc = exec_cmd(client, notebook_id, command=command, timeout=timeout)
    logs.log(f"exec {notebook_id}: {command}")
    proc = _run_child(argv, child_env(client.token), timeout, f"exec {notebook_id}")
    if proc.stderr:
        # --json / ssh.prepare capture stdout, so the child's stderr must never be
        # printed there. Under --debug RUST_LOG=debug makes the child chatty on stderr.
        print(logs.redact(proc.stderr), end="", file=sys.stderr, flush=True)
        logs.debug(f"exec {notebook_id} stderr: {proc.stderr.strip()}")
    logs.debug(f"exec {notebook_id} rc={proc.returncode} stdout={proc.stdout.strip()}")
    return proc.returncode, proc.stdout.rstrip("\n")


def run_capture(
    client: ShuhpcClient,
    notebook_id: int,
    command: str,
    *,
    timeout: float = 10.0,
    pod_name: str | None = None,
    container_name: str | None = None,
) -> tuple[int, str, str]:
    """Run a single command non-interactively; return (exit code, stdout, stderr).

    Does not print or raise typer.Exit: callers (the CLI's --json mode and tests) need
    the raw output and exit code to handle themselves.
    """
    argv, desc = exec_cmd(
        client,
        notebook_id,
        command=command,
        timeout=timeout,
        pod_name=pod_name,
        container_name=container_name,
    )
    logs.audit("exec.run", target=str(notebook_id), detail={"command": command})
    logs.log(f"exec {notebook_id} ({desc}): {command}")
    proc = _run_child(argv, child_env(client.token), timeout, f"exec {notebook_id}")
    logs.log(f"exec {notebook_id} rc={proc.returncode}")
    logs.debug(f"stdout: {proc.stdout.strip()}")
    if proc.stderr.strip():
        logs.debug(f"stderr: {proc.stderr.strip()}")
    return (
        proc.returncode,
        trim_shell_noise(proc.stdout),
        # This value lands in the JSON envelope callers emit on stdout; redact it so
        # --debug child diagnostics cannot leak tokens/secrets there.
        logs.redact(trim_shell_noise(proc.stderr)),
    )


def interactive(
    client: ShuhpcClient,
    notebook_id: int,
    *,
    command: str | None = None,
    timeout: float = 10.0,
    pod_name: str | None = None,
    container_name: str | None = None,
) -> int:
    """Run a single command or enter the interactive terminal; return the exit code."""
    if command is not None:
        rc, stdout, stderr = run_capture(
            client,
            notebook_id,
            command,
            timeout=timeout,
            pod_name=pod_name,
            container_name=container_name,
        )
        if stdout:
            print(stdout, end="" if stdout.endswith("\n") else "\n", flush=True)
        if stderr:
            print(stderr, end="" if stderr.endswith("\n") else "\n", file=sys.stderr)
        raise typer.Exit(rc)

    argv, desc = exec_cmd(
        client,
        notebook_id,
        command=None,
        timeout=timeout,
        pod_name=pod_name,
        container_name=container_name,
    )
    logs.audit("exec.interactive", target=str(notebook_id))

    print(f"===== shuhpc container terminal: {desc} =====", file=sys.stderr, flush=True)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(argv[0], argv, child_env(client.token))
    raise AssertionError("unreachable")  # execve never returns on success
