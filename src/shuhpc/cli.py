"""shuhpc CLI entry point: command definitions, global options, and error handling."""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from functools import wraps
from typing import Any

import click
import typer

from shuhpc import __version__, auth, config, logs, output, plugins, terminal
from shuhpc.client import NodePort, ShuhpcClient
from shuhpc.errors import (
    APIError,
    AuthError,
    ConfirmationRefusedError,
    LoginError,
    NotFoundError,
    ShuhpcError,
    UserCancelledError,
)

# By default, Click/Typer also exits 2 for usage errors (unknown options, missing
# arguments), which collides with AuthError=not logged in.
# This is fatal for scripts that distinguish "argument errors" from "authentication
# errors" by exit code, so use sysexits EX_USAGE=64 instead.
# Typer bundles its own copy of _click; both must be changed.
click.exceptions.UsageError.exit_code = 64
typer._click.exceptions.UsageError.exit_code = 64


def _install_usage_error_hook() -> None:
    """Turn parsing errors into structured envelopes on stderr.

    Usage errors are raised before the global callback sets up output. Typer's
    custom ``_main`` formats every ``ClickException`` through
    ``rich_format_error`` instead of calling ``UsageError.show``, so patch both
    hooks: the rich formatter for the Typer path and ``show`` for plain click.
    """
    from typer import rich_utils

    original_format_error = rich_utils.rich_format_error

    def format_error(exc: Any) -> None:
        usage_types = (click.exceptions.UsageError, typer._click.exceptions.UsageError)
        if type(exc).__name__ != "NoArgsIsHelpError" and isinstance(exc, usage_types):
            output.render_usage_error(exc, exc.format_message(), exc.exit_code)
            return
        original_format_error(exc)

    rich_utils.rich_format_error = format_error  # type: ignore[assignment]

    def show(self: click.exceptions.UsageError, file: Any = None) -> None:
        output.render_usage_error(self, self.format_message(), self.exit_code)

    for module in (click, typer._click):
        module.exceptions.UsageError.show = show


_install_usage_error_hook()

app = typer.Typer(
    name="shuhpc",
    help="shuhpc — CLI for the Shanghai University Ziqiang 5000 (HPC5000) supercomputing platform",
    no_args_is_help=True,
    rich_markup_mode="rich",
    context_settings={"help_option_names": ["-h", "--help"]},
)


# ---------------------------------------------------------------------- #
# Helper functions
# ---------------------------------------------------------------------- #
def handle_errors(func: Callable[..., Any]) -> Callable[..., Any]:
    """Turn any exception into a friendly error message plus an exit code."""

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except typer.Exit:
            raise
        except Exception as exc:
            code = output.render_error(exc)
            raise typer.Exit(code) from exc

    return wrapper


def _client(require_login: bool = True) -> ShuhpcClient:
    token = config.get_token()
    if require_login and not token:
        raise AuthError("Not logged in. Please run shuhpc login first")
    return ShuhpcClient(token=token)


def result_format(local_json: bool = False) -> str:
    """A command-local ``--json`` overrides the global ``--output``."""
    return "json" if local_json else output.current_format()


def is_dry_run(ctx: typer.Context) -> bool:
    return bool((getattr(ctx, "obj", None) or {}).get("dry_run"))


def dry_run_exit(ctx: typer.Context, action: str, target: str, **detail: Any) -> None:
    """``--dry-run``: print the action to be taken, exit immediately with 0,
    and never produce side effects."""
    if not is_dry_run(ctx):
        return
    plan = {"dry_run": True, "action": action, "target": target, **detail}
    if output.is_json_mode():
        output.emit(plan)
    else:
        tail = " ".join(f"{k}={v}" for k, v in detail.items())
        output.console.print(
            f"[yellow]dry-run (not executed)[/yellow]: {action} {target}"
            + (f" {tail}" if tail else "")
        )
    raise typer.Exit(0)


def ack(ctx: typer.Context, human: str, data: dict[str, Any]) -> None:
    """Command-completion acknowledgement: a structured result in machine mode,
    a short sentence in human-readable mode."""
    if output.is_json_mode():
        output.emit(data)
    else:
        output.console.print(human)


def confirm_or_exit(action: str, target: str, assume_yes: bool) -> None:
    """Gate for destructive operations.

    - With ``--yes`` already present: execute directly (for scripts and agents).
    - Interactive TTY: prompt once; anything other than Enter cancels.
    - Non-interactive (pipes, CI, agent calls): refuse outright and explain why.
      Never execute silently, and never block waiting for input that will not arrive.
    """
    if assume_yes:
        logs.audit(f"confirm.skip:{action}", target=target)
        return
    if not sys.stdin.isatty():
        output.info(
            f"[red]Refusing to run a destructive operation[/red]: {action} {target}\n"
            "This is not an interactive terminal, so confirmation is impossible. "
            "Pass [bold]--yes[/bold] explicitly to confirm you really want to proceed."
        )
        raise ConfirmationRefusedError(f"Refusing to run {action} {target} without confirmation")
    if not typer.confirm(
        f"Confirm {action}: {target}? This operation cannot be undone", default=False
    ):
        logs.audit(f"confirm.decline:{action}", target=target)
        output.info("[yellow]Cancelled[/yellow]")
        raise UserCancelledError(f"Cancelled {action} {target}")


# ---------------------------------------------------------------------- #
# Global options
# ---------------------------------------------------------------------- #
@app.callback(invoke_without_command=True)
@handle_errors
def main(
    ctx: typer.Context,
    version: bool = typer.Option(
        False, "--version", "-V", is_eager=True, help="Show the version number"
    ),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON (the default behavior)"),
    no_json: bool = typer.Option(
        False, "--no-json", help="Human-readable table (equivalent to --output table)"
    ),
    query: str | None = typer.Option(
        None,
        "--query",
        help="JMESPath projection to output only the fields you need, "
        "e.g. --query 'id' or --query '[].id'",
    ),
    compact: bool | None = typer.Option(
        None,
        "--compact/--pretty",
        help="JSON single-line/indented; single-line by default for machine formats "
        "(saves tokens), indented with --pretty or --output table",
    ),
    debug: bool = typer.Option(False, "--debug", help="Enable debug logging"),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Only print the actions that would be taken, without calling the "
        "platform or producing side effects (can be combined with --json for agents)",
    ),
    output_format: str | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Output format json/table/text/yaml (defaults to json, regardless "
        "of TTY; change the default with SHUHPC_OUTPUT or config set output)",
    ),
    profile: str | None = typer.Option(
        None,
        "--profile",
        help="Use the specified profile (takes precedence over SHUHPC_PROFILE "
        "and the config file's active profile)",
    ),
) -> None:
    if version:
        typer.echo(f"shuhpc {__version__}")
        raise typer.Exit()
    logs.install(debug)
    logs.log(f"shuhpc {__version__} argv={list(ctx.args)} debug={debug} json={json_output}")
    config.set_profile_override(profile)
    ctx.obj = {
        "json": json_output,
        "no_json": no_json,
        "debug": debug,
        "query": query,
        "compact": compact,
        "dry_run": dry_run,
        "output": output_format,
        "profile": profile,
    }
    # JSON is the default regardless of TTY; human-readable output requires an
    # explicit switch.
    # Precedence: --output > --no-json > SHUHPC_OUTPUT > config default > json.
    fmt = (
        output_format
        or ("table" if no_json else None)
        or ("json" if json_output else None)
        or os.environ.get("SHUHPC_OUTPUT")
        or config.load_config().get("output")
        or "json"
    )
    output.configure(
        query=query,
        compact=compact if compact is not None else fmt != "table",
        json_mode=fmt in ("json", "yaml"),
        output_format=fmt,
    )


# ---------------------------------------------------------------------- #
# Authentication
# ---------------------------------------------------------------------- #
def _valid_user_info(token: str) -> Any | None:
    """Validate a token via a read-only endpoint; network or auth failures are
    treated as unusable."""
    try:
        return ShuhpcClient(token=token).get_user_info()
    except Exception:  # noqa: BLE001 - unusable; try the browser session next
        return None


def _describe_identity(prefix: str, info: Any) -> None:
    # Login is a "message" rather than a parseable result, so it goes to stderr
    # to keep the stdout contract consistent.
    output.info(f"[bold green]{prefix}[/bold green]")
    output.info(f"  User: {info.name} ({info.userId})  Roles: [cyan]{','.join(info.roles)}[/cyan]")


@app.command()
@handle_errors
def login(
    no_browser: bool = typer.Option(
        False,
        "--no-browser",
        help="Do not open a browser; only reuse an existing browser session "
        "(use when there is no desktop environment)",
    ),
    timeout: int = typer.Option(
        180, "--timeout", help="Number of seconds to wait for browser login to complete"
    ),
) -> None:
    """Log in to the platform: reuse existing credentials/a browser session if
    possible; otherwise open a browser and wait for login to complete.

    Mirrors `aws sso login`: the CLI takes no username or password; credentials
    come only from the browser session. To force a fresh login (switch accounts),
    run `shuhpc logout` then `shuhpc login`, just like `aws sso logout`.
    """
    # 1) Reuse local credentials directly if they are still valid
    saved = config.get_token()
    if saved:
        info = _valid_user_info(saved)
        if info is not None:
            _describe_identity("Already logged in (local credentials are valid)", info)
            return

    # 2) Automatically read the browser session (formerly the --from-firefox
    # behavior; no flag needed now)
    browser_cred = auth.try_import_browser_token()
    info = _valid_user_info(browser_cred["token"]) if browser_cred else None
    if browser_cred and info is not None:
        config.save_config(browser_cred)
        _describe_identity("Imported credentials from the browser session", info)
        return

    if no_browser:
        raise LoginError(
            "No reusable browser session found. Please log in to the platform in "
            "your local browser first, then retry without --no-browser."
        )

    # 3) Open a browser, wait for the user to finish logging in there, then
    # automatically read the new session
    url = config.DEFAULT_BASE
    opened = auth.open_login_page(url)
    if opened:
        output.error_console.print(
            f"Opened [bold]{url}[/bold] in your browser; please finish logging in there."
        )
    else:
        output.error_console.print(f"Please open a browser manually and visit: [bold]{url}[/bold]")
    output.error_console.print(
        f"Waiting for login to complete (up to {timeout} seconds; Ctrl-C to cancel)..."
    )

    baseline = (browser_cred or {}).get("token") or saved
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            found = auth.try_import_browser_token()
            if found and found["token"] != baseline:
                info = _valid_user_info(found["token"])
                if info is not None:
                    config.save_config(found)
                    _describe_identity("Login successful", info)
                    return
            time.sleep(2)
    except KeyboardInterrupt:
        output.error_console.print("\n[yellow]Login cancelled[/yellow]")
        raise typer.Exit(130) from None

    raise LoginError(
        f"No browser login detected within {timeout} seconds. Visit {url} to finish "
        "logging in, then run shuhpc login again; on a headless machine, use "
        "shuhpc login --no-browser to only reuse an existing session."
    )


@app.command()
@handle_errors
def logout(ctx: typer.Context) -> None:
    """Clear the local token; the next login will authenticate again (to force
    a fresh login, use logout + login)."""
    dry_run_exit(ctx, "logout", "local login state")
    config.clear_config()
    ack(ctx, "[green]Cleared local login state[/green]", {"ok": True, "action": "logout"})
    output.info("[dim]To switch accounts: run logout, then run shuhpc login to log in again[/dim]")


@app.command()
@handle_errors
def whoami(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    full: bool = typer.Option(
        False, "--full", help="Include extra fields such as department, student type, and email"
    ),
) -> None:
    """Show information about the currently logged-in user (by default only
    identity-essential fields; --full expands all)."""
    client = _client()
    info = client.get_user_info()
    data = info.model_dump(exclude_none=True)
    if not full:
        data = {k: data[k] for k in ("userId", "name", "roles") if k in data}
    output.emit(
        data,
        output.render_key_values,
        render_data=data,
        format=result_format(json_output),
    )


@app.command()
@handle_errors
def env(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Show environment and configuration information."""
    from shuhpc import mount

    data = config.describe()
    data["version"] = __version__
    data["fuse_binary"] = (
        str(mount.BUNDLED_BIN)
        if mount.is_available()
        else "Not built (automatically built on first use of exec)"
    )
    output.emit(data, output.render_key_values, format=result_format(json_output))


@app.command("usage")
@handle_errors
def usage_(
    ctx: typer.Context,
    days: int = typer.Option(
        30, "--days", help="Number of days covered by the heatmap/curve in non-interactive mode"
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Output as JSON (including the daily series)"
    ),
    interactive: bool = typer.Option(
        None,
        "--interactive/-i",
        "--no-interactive",
        help="Interactive view: two tabs, Overview/Hardcore; mouse-clickable; "
        "r to refresh, q to quit (entered automatically on a TTY by default)",
    ),
) -> None:
    """Quota and consumption analysis.

    Interactive view (entered automatically in a terminal by default; terminal
    handling is provided by the Rust frontend shuhpc-tui):
      Overview = heatmap + consumption rate
      Hardcore = model table + line chart + running containers
      Tab/1-2 switch tabs   ←/→ change range   ↑/↓ change model   d details   r refetch   q quit
      Tabs, ranges, and models are mouse-clickable; scroll the wheel to change the range

    In non-interactive mode or with --json, static text is emitted; --json is for
    machines (including the daily series). The daily distribution is an estimate
    that spreads each container's cumulative consumption across its lifetime — the
    platform does not provide per-day details.
    """
    from shuhpc import usage

    client = _client()
    # Fetch the notebook list (slow) first and /quota last — quota is a live
    # endpoint, so the final read is the freshest value and the progress bar
    # won't show a snapshot from several minutes ago.
    notebooks = client.list_notebooks(include_finished=True)
    templates = client.list_templates()
    quota = client.get_quota().model_dump()
    days = max(7, days)

    def loader(want_days: int, model: str | None) -> usage.UsageReport:
        return usage.build_report(
            quota=quota, notebooks=notebooks, templates=templates, days=want_days, model=model
        )

    def fetch() -> None:
        nonlocal notebooks, templates, quota
        notebooks = client.list_notebooks(include_finished=True)
        templates = client.list_templates()
        quota = client.get_quota().model_dump()

    loader.refresh = fetch  # type: ignore[attr-defined]

    # Strict mode: JSON by default; the interactive view is entered only
    # with an explicit -i (no more guessing based on TTY).
    if interactive:
        from shuhpc import tui

        try:
            # The interactive view fetches all 365 days at once; switching
            # ranges in the Rust frontend just slices the data, no refetch.
            code = tui.serve(loader(tui.MAX_DAYS, None))
            raise typer.Exit(code)
        except tui.TuiUnavailable as exc:
            print(
                f"Interactive view unavailable ({exc}); falling back to static output.",
                file=sys.stderr,
            )

    report = loader(days, None)
    # Structured formats (json/yaml) include the daily series; table/text render a
    # human-readable heatmap and curve.
    if output.is_json_mode() or json_output:
        output.emit(report.to_dict(), format=result_format(json_output))
        return
    print(usage.render_text(report, days=max(7, days)))


@app.command("doctor")
@handle_errors
def doctor_(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """One-shot health check: environment, login state, tunnel, mounts,
    and credential leaks (read-only).

    Run this first when something is wrong; it is faster than digging through logs.
    """
    from shuhpc import doctor

    report = doctor.run()
    if output.is_json_mode() or json_output:
        output.emit(report.to_dict(), format=result_format(json_output))
    else:
        print(report.render())
    raise typer.Exit(1 if report.failed else 0)


@app.command("log")
@handle_errors
def log_(
    ctx: typer.Context,
    lines: int = typer.Option(20, "--lines", "-n", help="Number of trailing lines to show"),
    audit_only: bool = typer.Option(False, "--audit", help="Show only the audit trail"),
    grep: str | None = typer.Option(None, "--grep", help="Filter by keyword"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Show persistent logs and the audit trail."""
    target = logs.AUDIT_LOG if audit_only else logs.RUN_LOG
    if not target.exists():
        if output.is_json_mode() or json_output:
            output.emit({"path": str(target), "lines": []}, format=result_format(json_output))
        else:
            output.console.print(f"[yellow]{target} has no records yet[/yellow]")
        return
    rows = target.read_text(encoding="utf-8", errors="replace").splitlines()
    if grep:
        rows = [r for r in rows if grep in r]
    rows = rows[-lines:]
    if output.is_json_mode() or json_output:
        output.emit({"path": str(target), "lines": rows}, format=result_format(json_output))
        return
    for row in rows:
        output.console.print(row, highlight=False)


# ---------------------------------------------------------------------- #
# GPU subcommands
# ---------------------------------------------------------------------- #
gpu_app = typer.Typer(help="GPU resources and container operations")
app.add_typer(gpu_app, name="gpu")


@gpu_app.command("status")
@handle_errors
def gpu_status(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """GPU resource analysis (public endpoint, no login required)."""
    client = _client(require_login=False)
    items = client.gpu_usage()
    output.emit(
        [item.model_dump() for item in items],
        output.render_gpu_usage,
        render_data=items,
        format=result_format(json_output),
    )


@gpu_app.command("list")
@handle_errors
def gpu_list(
    ctx: typer.Context,
    status: str | None = typer.Option(
        None, "--status", help="Filter by status, e.g. Running / Succeeded"
    ),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    limit: int = typer.Option(100, "--limit", help="Maximum number of results to return"),
    brief: bool = typer.Option(
        False, "--brief", help="Compact output: one container per line, only id/status/name/Pod"
    ),
    all_containers: bool = typer.Option(
        False, "--all", help="Include destroyed containers (filtered out by default)"
    ),
) -> None:
    """List my GPU containers (destroyed ones are excluded by default).

    The platform marks destroyed containers as Succeeded and keeps their records
    indefinitely; without filtering, 51 of 53 entries are historical junk. To see
    them use ``--all`` or ``--status Succeeded``; to see only live ones use
    ``--brief``, whose output is just 187 bytes.
    """
    client = _client()
    items = client.list_notebooks(
        status=status, size=min(limit, 100), include_finished=all_containers
    )
    if brief:
        output.emit_brief(
            [
                {
                    "id": i.id,
                    "status": i.status,
                    "name": i.showName,
                    "pods": [p.podName for p in i.pods if p.podName],
                }
                for i in items
            ],
            format=result_format(json_output),
        )
        return
    output.emit(
        [item.model_dump(exclude_none=True) for item in items],
        output.render_notebooks,
        render_data=items,
        format=result_format(json_output),
    )


@gpu_app.command("delete")
@handle_errors
def gpu_delete(
    ctx: typer.Context,
    notebook_id: int = typer.Argument(..., help="Container ID (see gpu list)"),
    assume_yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip confirmation (for scripts and agents)"
    ),
) -> None:
    """Destroy a GPU container (irreversible; unsaved data inside will be lost)."""
    dry_run_exit(ctx, "gpu.delete", str(notebook_id))
    confirm_or_exit("Destroy container", str(notebook_id), assume_yes)
    client = _client()
    with logs.audit_operation("gpu.delete", target=str(notebook_id)):
        client.delete_notebook(notebook_id)
    ack(
        ctx,
        f"[green]Destroyed container {notebook_id}[/green]",
        {"ok": True, "action": "gpu.delete", "notebook_id": notebook_id},
    )


@gpu_app.command("templates")
@handle_errors
def gpu_templates(
    ctx: typer.Context,
    gpu_model: str | None = typer.Option(
        None, "--gpu-model", help="Filter by GPU model, e.g. A100/4090"
    ),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    brief: bool = typer.Option(
        False, "--brief", help="Compact output: one template per line, only id/model/specs/price"
    ),
) -> None:
    """List available GPU container templates (the full JSON for 83 templates is 28 KB)."""
    client = _client()
    items = client.list_templates(gpu_model=gpu_model)
    if brief:
        output.emit_brief(
            [
                {
                    "id": i.id,
                    "name": i.name,
                    "gpu_model": i.gpuModel,
                    "gpu": i.gpu,
                    "cpu": i.cpu,
                    "memory": i.memory,
                    "pricing": i.pricing,
                }
                for i in items
            ],
            format=result_format(json_output),
        )
        return
    output.emit(
        [item.model_dump(exclude_none=True) for item in items],
        output.render_templates,
        render_data=items,
        gpu_model=gpu_model,
        format=result_format(json_output),
    )


@gpu_app.command("create")
@handle_errors
def gpu_create(
    ctx: typer.Context,
    name: str = typer.Option(..., "--name", "-n", help="Container name"),
    gpu_model: str = typer.Option(..., "--gpu-model", help="GPU model, e.g. A100/4090"),
    template_id: int | None = typer.Option(
        None,
        "--template-id",
        help="Template ID (by default the first available one for that model is selected)",
    ),
    volume_ids: str | None = typer.Option(
        None,
        "--volume",
        help="IDs of disks to mount, comma-separated (selected automatically by default)",
    ),
    wait: bool = typer.Option(
        False, "--wait", help="Block until the container reaches Running before returning"
    ),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Create a GPU container (disks are mounted automatically; optionally wait until ready)."""
    client = _client()
    if template_id is None:
        templates = [t for t in client.list_templates(gpu_model=gpu_model) if t.enabled]
        if not templates:
            raise AuthError(f"No available template for {gpu_model}")
        template_id = templates[0].id
        output.info(f"[dim]Auto-selected template: id={template_id} {templates[0].name}[/dim]")

    volumes = client.pick_volume(
        [int(v.strip()) for v in volume_ids.split(",") if v.strip()] if volume_ids else None
    )

    for vid in volumes:
        vol = client.find_volume(vid)
        if vol is None:
            output.info(f"[dim]Mounting disk id={vid}[/dim]")
            continue
        shared = (
            f", mounted by {len(vol.pods)} containers: {', '.join(vol.pods)}"
            if vol.pods
            else " (free)"
        )
        output.info(f"[dim]Mounting disk id={vol.id} {vol.name} ({vol.storage}Gi){shared}[/dim]")

    dry_run_exit(
        ctx,
        "gpu.create",
        name,
        gpu_model=gpu_model,
        template_id=template_id,
        volumes=volumes,
    )
    with logs.audit_operation(
        "gpu.create",
        target=name,
        detail={"template_id": template_id, "gpu_model": gpu_model, "volumes": volumes},
    ):
        result = client.create_notebook(template_id, name, gpu_model, volumes)

    # Wait in the command flow (not in the table-only renderer) so --wait takes
    # effect for every output format, including json/yaml and MCP callers.
    if wait:
        notebook_id = _await_running(client, name)
        result["notebook_id"] = notebook_id
        result["ready"] = True

    def render_created(_: Any) -> None:
        output.console.print(
            f"[green]Submitted container creation request: {name} (gpu={gpu_model})[/green]\n"
            "  Initialization takes about 5-10 minutes; check progress with "
            "shuhpc gpu list --status Pending"
        )
        if wait:
            output.console.print(
                f"[green]Container is ready: id={result['notebook_id']}; enter it with "
                f"shuhpc exec --id {result['notebook_id']}[/green]"
            )

    output.emit(result, render_created, format=result_format(json_output))


def _await_running(client: ShuhpcClient, name: str, timeout: float = 900.0) -> int:
    """Poll until a container with the same name reaches Running and return its
    ID; raise APIError on timeout."""
    import time

    deadline = time.monotonic() + timeout
    seen: set[int] = set()
    while time.monotonic() < deadline:
        for nb in client.list_notebooks():
            if nb.showName == name and nb.id not in seen:
                seen.add(nb.id)
            if nb.showName == name and nb.status == "Running":
                return nb.id
        time.sleep(15)
    raise APIError(f"Timed out waiting for container {name} to reach Running ({int(timeout)}s)")


@gpu_app.command("show")
@gpu_app.command("detail")
@handle_errors
def gpu_detail(
    ctx: typer.Context,
    notebook_id: int = typer.Argument(..., help="Container ID"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Show details of a GPU container (including SSH information)."""
    client = _client()
    detail = client.get_notebook_detail(notebook_id)

    def render_detail(_: Any) -> None:
        output.render_key_values(detail)
        if detail.version:
            output.console.print(f"[yellow]SSH password: [/yellow][bold]{detail.version}[/bold]")

    output.emit(
        detail.model_dump(exclude_none=True), render_detail, format=result_format(json_output)
    )


@app.command("ssh")
@handle_errors
def ssh_(
    ctx: typer.Context,
    notebook_id: int = typer.Option(..., "--id", help="GPU container ID (see gpu list)"),
    port: int = typer.Option(
        3333, "--port", help="Port on which sshd listens inside the container"
    ),
    user: str = typer.Option("jovyan", "--user", help="Login username"),
    start_cmd: str = typer.Option(
        "ccgo start", "--start-cmd", help="Command to start sshd inside the container"
    ),
    no_start: bool = typer.Option(False, "--no-start", help="Skip starting sshd"),
    check_only: bool = typer.Option(
        False,
        "--check",
        help="Only perform a connectivity check; do not print the full command",
    ),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Prepare and check the SSH tunnel: start sshd inside the container
    (`ccgo start`) and ensure port forwarding works.

    Prints an ssh command you can copy and run directly.
    """
    dry_run_exit(ctx, "ssh.prepare", str(notebook_id), port=port, start=not no_start)
    result: dict[str, Any] = {"id": notebook_id}
    audit_detail: dict[str, Any] = {"container_port": port}
    with logs.audit_operation("ssh.prepare", target=str(notebook_id), detail=audit_detail):
        client = _client()

        if not no_start:
            code, out = terminal.run_command(client, notebook_id, start_cmd, timeout=60)
            result["start_cmd"] = start_cmd
            result["start_ok"] = code == 0
            result["start_output"] = out
            if code != 0:
                raise APIError(
                    f"Failed to run `{start_cmd}` inside the container (exit code {code})\n{out}"
                )

        code, _ = terminal.run_command(
            client,
            notebook_id,
            f"(echo > /dev/tcp/127.0.0.1/{port}) 2>/dev/null && echo LISTENING || echo CLOSED",
            timeout=20,
        )
        result["port"] = port

        terminal.resolve_target(client, notebook_id)  # verify the container is exec-able
        notebook = client.find_notebook(notebook_id)
        if notebook is None:
            raise NotFoundError(f"Container {notebook_id} not found")
        entry = next((p for p in notebook.nodePorts if p.targetPort == port), None)
        if entry is None:
            created = client.add_port(notebook_id, port)
            entry = NodePort(
                id=created.get("id", 0),
                ip=created.get("ip", ""),
                port=created.get("port", 0),
                targetPort=port,
            )
            result["port_created"] = True
        result["ip"] = entry.ip
        result["node_port"] = entry.port
        result["node_port_id"] = entry.id
        audit_detail["node_port"] = entry.port
        audit_detail["ip"] = entry.ip

        reachable, banner = _probe_ssh(entry.ip or "", entry.port or 0)
        result["reachable"] = reachable
        result["banner"] = banner
        result["ssh_command"] = f"ssh -p {entry.port} {user}@{entry.ip}"

    def render_ssh(_: Any) -> None:
        if reachable:
            output.console.print(f"[green]SSH available[/green]  {banner}")
            if not check_only:
                output.console.print(f"\n  [bold]{result['ssh_command']}[/bold]\n")
        else:
            output.console.print(
                f"[yellow]! Port allocated ({entry.ip}:{entry.port} -> :{port}), "
                "but connection failed[/yellow]"
            )
        output.console.print(
            f"[dim]sshd inside the container listens on :{port}; forwarding record id={entry.id}"
            f" (delete it with shuhpc gpu port del --id {entry.id})[/dim]"
        )

    output.emit(result, render_ssh, format=result_format(json_output))


def _probe_ssh(ip: str, port: int, timeout: float = 6.0) -> tuple[bool, str]:
    """Probe the forwarded port locally to see whether it is an SSH service;
    return (reachable, banner)."""
    import socket

    try:
        with socket.create_connection((ip, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            data = sock.recv(64).decode(errors="replace").strip()
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if data.startswith("SSH-"):
        return True, data.splitlines()[0]
    return False, data or "(empty response)"


# GPU port-forwarding subcommands
gpu_port_app = typer.Typer(help="Port forwarding management")
gpu_app.add_typer(gpu_port_app, name="port")


@gpu_port_app.command("add")
@handle_errors
def gpu_port_add(
    ctx: typer.Context,
    notebook_id: int = typer.Option(..., "--id", help="Container ID"),
    target_port: int = typer.Option(..., "--port", help="Port inside the container"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Create a port forward."""
    dry_run_exit(ctx, "gpu.port.add", str(notebook_id), port=target_port)
    client = _client()
    with logs.audit_operation(
        "gpu.port.add", target=str(notebook_id), detail={"port": target_port}
    ):
        result = client.add_port(notebook_id, target_port)
    output.emit(
        {"ok": True, "notebook_id": notebook_id, "port": result},
        lambda _: output.console.print(
            f"[green]Created port forward: {result.get('ip', '')}:{result.get('port', '')}"
            f" -> :{target_port}[/green]"
        ),
        format=result_format(json_output),
    )


@gpu_port_app.command("del")
@handle_errors
def gpu_port_del(
    ctx: typer.Context,
    node_port_id: int = typer.Option(
        ..., "--id", help="Port-forward ID (see nodePorts in gpu list)"
    ),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Delete a port forward."""
    dry_run_exit(ctx, "gpu.port.del", str(node_port_id))
    client = _client()
    with logs.audit_operation("gpu.port.del", target=str(node_port_id)):
        client.delete_port(node_port_id)
    output.emit(
        {"ok": True, "node_port_id": node_port_id},
        lambda _: output.console.print(f"[green]Deleted port forward {node_port_id}[/green]"),
        format=result_format(json_output),
    )


# ---------------------------------------------------------------------- #
# Container terminal
# ---------------------------------------------------------------------- #
@app.command("exec")
@handle_errors
def exec_(
    ctx: typer.Context,
    notebook_id: int = typer.Option(..., "--id", help="GPU container ID (see gpu list)"),
    command: str | None = typer.Option(
        None, "--command", "-c", help="Non-interactive: run a single command and exit"
    ),
    timeout: float = typer.Option(
        10.0, "--timeout", help="Seconds to wait for output in non-interactive mode"
    ),
    pod_name: str | None = typer.Option(
        None, "--pod", help="Specify the Pod (required when there are multiple Pods)"
    ),
    container_name: str | None = typer.Option(
        None,
        "--container",
        help="Specify the container name (required when there are multiple containers)",
    ),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON (requires --command)"),
    with_command: bool = typer.Option(
        False,
        "--with-command",
        help="Echo the executed command in the JSON (omitted by default to save tokens)",
    ),
) -> None:
    """Enter the container terminal.

    For a notebook with multiple Pods/containers, omitting --pod / --container
    selects the first one, which may not be the one you intend to operate on.
    """
    client = _client()
    if command is None:
        if json_output:
            raise ShuhpcError("--json requires --command; add a command to run non-interactively")
        # Without --command this is an interactive terminal and always enters
        # the TUI (regardless of the default output format).
        terminal.interactive(
            client,
            notebook_id,
            command=None,
            timeout=timeout,
            pod_name=pod_name,
            container_name=container_name,
        )
        return
    # With --command: use the structured result envelope (JSON by default)
    # and execute here rather than via execve
    rc, stdout, stderr = terminal.run_capture(
        client,
        notebook_id,
        command=command or "",
        timeout=timeout,
        pod_name=pod_name,
        container_name=container_name,
    )
    # The command and container ID are already known to the caller, so echoing
    # them back wastes tokens; the full command is already in the audit trail
    # (logs.audit("exec.run", ...)); enable --with-command if you need it.
    result: dict[str, Any] = {
        "ok": rc == 0,
        "exit_code": rc,
        "stdout": stdout,
        "stderr": stderr,
    }
    if with_command:
        result = {
            "ok": rc == 0,
            "notebook_id": notebook_id,
            "command": command,
            **result,
        }
    output.emit(result, format=result_format(json_output))
    raise typer.Exit(code=rc)


# ---------------------------------------------------------------------- #
# Quota
# ---------------------------------------------------------------------- #
@app.command()
@handle_errors
def quota(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Show my quota."""
    client = _client()
    data = client.get_quota()
    output.emit(
        data.model_dump(exclude_none=True),
        output.render_quota,
        render_data=data,
        format=result_format(json_output),
    )


# ---------------------------------------------------------------------- #
# CPU jobs
# ---------------------------------------------------------------------- #
job_app = typer.Typer(help="CPU job management")
app.add_typer(job_app, name="job")


@job_app.command("list")
@handle_errors
def job_list(
    ctx: typer.Context,
    status: str | None = typer.Option(
        None, "--status", help="Filter by status, multiple values comma-separated, e.g. statR,statQ"
    ),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    limit: int = typer.Option(100, "--limit", help="Maximum number of results to return"),
) -> None:
    """List CPU jobs."""
    client = _client()
    statuses = [s.strip() for s in status.split(",") if s.strip()] if status else None
    items = client.list_jobs(statuses=statuses, size=min(limit, 100))
    output.emit(
        [item.model_dump(exclude_none=True) for item in items],
        output.render_jobs,
        render_data=items,
        format=result_format(json_output),
    )


@job_app.command("cancel")
@handle_errors
def job_cancel(
    ctx: typer.Context,
    job_ids: list[str] = typer.Argument(
        ..., help="Job IDs; multiple values allowed (see job list)"
    ),
    assume_yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip confirmation (for scripts and agents)"
    ),
) -> None:
    """Cancel jobs."""
    dry_run_exit(ctx, "job.cancel", ",".join(job_ids))
    confirm_or_exit("Cancel job", ",".join(job_ids), assume_yes)
    client = _client()
    for job_id in job_ids:
        client.cancel_job(job_id)
        ack(
            ctx,
            f"[green]Cancelled job {job_id}[/green]",
            {"ok": True, "action": "job.cancel", "job_id": job_id},
        )


@job_app.command("suspend")
@handle_errors
def job_suspend(
    ctx: typer.Context,
    job_ids: list[str] = typer.Argument(..., help="Job IDs; multiple values allowed"),
    assume_yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip confirmation (for scripts and agents)"
    ),
) -> None:
    """Suspend jobs."""
    dry_run_exit(ctx, "job.suspend", ",".join(job_ids))
    confirm_or_exit("Suspend job", ",".join(job_ids), assume_yes)
    client = _client()
    for job_id in job_ids:
        client.suspend_job(job_id)
        ack(
            ctx,
            f"[green]Suspended job {job_id}[/green]",
            {"ok": True, "action": "job.suspend", "job_id": job_id},
        )


@job_app.command("resume")
@handle_errors
def job_resume(
    ctx: typer.Context,
    job_id: str = typer.Argument(..., help="Job ID"),
) -> None:
    """Resume a job."""
    dry_run_exit(ctx, "job.resume", job_id)
    client = _client()
    client.resume_job(job_id)
    ack(
        ctx,
        f"[green]Resumed job {job_id}[/green]",
        {"ok": True, "action": "job.resume", "job_id": job_id},
    )


# ---------------------------------------------------------------------- #
# Disks
# ---------------------------------------------------------------------- #
volume_app = typer.Typer(help="GPU disk management")
app.add_typer(volume_app, name="volume")


@volume_app.command("list")
@handle_errors
def volume_list(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """List GPU disks."""
    client = _client()
    items = client.list_volumes()
    output.emit(
        [item.model_dump(exclude_none=True) for item in items],
        output.render_volumes,
        render_data=items,
        format=result_format(json_output),
    )


@volume_app.command("mount")
@handle_errors
def volume_mount(
    ctx: typer.Context,
    mountpoint: str = typer.Argument(..., help="Local mount directory (must be empty)"),
    volume_id: int = typer.Option(..., "--volume", "-v", help="Disk ID (see volume list)"),
    debug: bool = typer.Option(False, "--debug", help="FUSE debug output"),
) -> None:
    """Mount a data disk as a local directory.

    On first use the binary is built automatically from the mount/ source.
    The mount is currently read-only.
    """
    from shuhpc import mount

    dry_run_exit(ctx, "volume.mount", mountpoint, volume_id=volume_id)
    client = _client()
    try:
        code = mount.mount_volume(client, volume_id, mountpoint, debug=debug)
        raise typer.Exit(code)
    except APIError as exc:
        output.info(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc


@volume_app.command("umount")
@handle_errors
def volume_umount(
    ctx: typer.Context,
    mountpoint: str = typer.Argument(..., help="Mountpoint path"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Unmount a data disk."""
    from shuhpc import mount

    dry_run_exit(ctx, "volume.umount", mountpoint)
    mount.unmount(mountpoint)
    output.emit(
        {"ok": True, "mountpoint": mountpoint},
        lambda _: output.console.print(f"[green]Unmounted {mountpoint}[/green]"),
        format=result_format(json_output),
    )


# ---------------------------------------------------------------------- #
# File management (data disks)
# ---------------------------------------------------------------------- #
file_app = typer.Typer(help="Disk file management")
app.add_typer(file_app, name="file")


@file_app.command("list")
@file_app.command("ls")
@handle_errors
def file_ls(
    ctx: typer.Context,
    volume_id: int | None = typer.Option(None, "--volume", "-v", help="Disk ID (see volume list)"),
    notebook_id: int | None = typer.Option(None, "--id", help="Container ID (see gpu list)"),
    path: str = typer.Option("/", "--path", help="Directory path"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """List files on a disk or inside a container."""
    client = _client()
    if volume_id is not None:
        tree = client.list_pv_files(volume_id, path)
    elif notebook_id is not None:
        tree = client.list_container_files(notebook_id, path)
    else:
        raise ShuhpcError("Specify either --volume <disk-id> or --id <container-id>")
    output.emit(
        tree.model_dump(exclude_none=True),
        output.render_files,
        render_data=tree,
        path=path,
        format=result_format(json_output),
    )


@file_app.command("upload")
@handle_errors
def file_upload(
    ctx: typer.Context,
    volume_id: int | None = typer.Option(None, "--volume", "-v", help="Disk ID"),
    notebook_id: int | None = typer.Option(None, "--id", help="Container ID"),
    local: str = typer.Option(..., "--local", "-l", help="Local file path"),
    path: str = typer.Option("/", "--path", help="Remote directory to upload to"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Upload a file to a disk or container.

    Disks use direct HTTP upload (fast); containers use the Rust FUSE channel.
    """
    client = _client()
    if volume_id is None and notebook_id is None:
        raise ShuhpcError("Specify either --volume <disk-id> or --id <container-id>")
    dry_run_exit(
        ctx,
        "file.upload",
        path,
        volume_id=volume_id,
        notebook_id=notebook_id,
        local=local,
    )
    if volume_id is not None:
        client.upload_pv_file(volume_id, path, local)
        result = {"ok": True, "kind": "volume", "id": volume_id, "local": local, "path": path}
    else:
        assert notebook_id is not None  # the null check above already rules this out
        client.upload_container_file(notebook_id, path, local)
        result = {
            "ok": True,
            "kind": "container",
            "id": notebook_id,
            "local": local,
            "path": path,
        }
    where = f"disk {volume_id}" if volume_id is not None else f"container {notebook_id}"
    ack(ctx, f"[green]Uploaded {local} -> {where}:{path}[/green]", result)


@file_app.command("download")
@handle_errors
def file_download(
    ctx: typer.Context,
    volume_id: int | None = typer.Option(None, "--volume", "-v", help="Disk ID"),
    notebook_id: int | None = typer.Option(None, "--id", help="Container ID"),
    remote: str = typer.Option(..., "--remote", "-r", help="Remote file path"),
    local: str | None = typer.Option(
        None, "--local", "-l", help="Local path to save to (defaults to the file name)"
    ),
) -> None:
    """Download a file from a disk or container."""
    client = _client()
    if not local:
        local = remote.rstrip("/").split("/")[-1] or "download"
    if volume_id is None and notebook_id is None:
        raise ShuhpcError("Specify either --volume <disk-id> or --id <container-id>")
    dry_run_exit(
        ctx,
        "file.download",
        remote,
        volume_id=volume_id,
        notebook_id=notebook_id,
        local=local,
    )
    if volume_id is not None:
        client.download_pv_file(volume_id, remote, local)
    else:
        assert notebook_id is not None
        client.download_container_file(notebook_id, remote, local)
    ack(
        ctx,
        f"[green]Downloaded {remote} -> {local}[/green]",
        {
            "ok": True,
            "action": "file.download",
            "remote": remote,
            "local": local,
        },
    )


# ---------------------------------------------------------------------- #
# Profile management
# ---------------------------------------------------------------------- #
profile_app = typer.Typer(help="Configuration profile management")
app.add_typer(profile_app, name="profile")


@profile_app.command("list")
@handle_errors
def profile_list(ctx: typer.Context) -> None:
    """List profiles and the currently active one."""
    output.emit(
        {"profiles": config.list_profiles(), "active": config.resolve_profile()},
        format=result_format(),
    )


@profile_app.command("use")
@handle_errors
def profile_use(ctx: typer.Context, name: str = typer.Argument(..., help="Profile name")) -> None:
    """Switch the default profile (equivalent to setting active in the config file)."""
    config.use_profile(name)
    ack(
        ctx,
        f"[green]Switched to profile {name}[/green]",
        {"ok": True, "action": "profile.use", "profile": name},
    )


# ---------------------------------------------------------------------- #
# Token export (CI / agents)
# ---------------------------------------------------------------------- #
token_app = typer.Typer(help="Export the current login token")
app.add_typer(token_app, name="token")


@token_app.command("show")
@handle_errors
def token_show(
    shell: bool = typer.Option(False, "--shell", help="Print an `export SHUHPC_TOKEN=...` line"),
    json_output: bool = typer.Option(False, "--json", help="Print a JSON object with the token"),
    profile: str | None = typer.Option(
        None,
        "--profile",
        help="Read a file-based token from this profile (SHUHPC_TOKEN still takes precedence)",
    ),
) -> None:
    """Print the current login token to stdout.

    This is the only command that prints the token, and only an explicit call
    emits it: the token never appears in logs, audit records, debug output, or
    shell-completion echoes, and it is never accepted as a CLI argument.
    """
    token = config.get_token(profile)
    if not token:
        raise AuthError("No token found. Run `shuhpc login` first")
    if json_output:
        # Deliberately bypass output.emit(): --query and output formatting must
        # never be able to mangle or hide the credential.
        typer.echo(json.dumps({"token": token}, ensure_ascii=False))
    elif shell:
        # Always quote so the line is safe to `eval` even for unusual tokens.
        quoted = "'" + token.replace("'", "'\\''") + "'"
        typer.echo(f"export SHUHPC_TOKEN={quoted}")
    else:
        typer.echo(token)


# ---------------------------------------------------------------------- #
# Local configuration
# ---------------------------------------------------------------------- #
config_app = typer.Typer(help="Local configuration")
app.add_typer(config_app, name="config")


@config_app.command("set")
@handle_errors
def config_set(
    ctx: typer.Context,
    key: str = typer.Argument(..., help="Configuration key (currently only output is supported)"),
    value: str = typer.Argument(..., help="Configuration value"),
) -> None:
    """Set local configuration such as the default output format."""
    if key != "output":
        raise ShuhpcError(f"Unsupported configuration key {key}; available: output")
    if value not in output.FORMATS:
        raise ShuhpcError(f"output must be one of {', '.join(output.FORMATS)}")
    cfg = config.load_config()
    cfg["output"] = value
    config.save_config(cfg)
    ack(
        ctx,
        f"[green]Set output={value}[/green]",
        {"ok": True, "action": "config.set", "key": key, "value": value},
    )


# ---------------------------------------------------------------------- #
# MCP service
# ---------------------------------------------------------------------- #
mcp_app = typer.Typer(help="MCP (Model Context Protocol) service")
app.add_typer(mcp_app, name="mcp")


@mcp_app.command("serve")
@handle_errors
def mcp_serve() -> None:
    """Start the MCP server over stdio transport so agents can call shuhpc tools directly."""
    from shuhpc import mcp

    mcp.serve()


@mcp_app.command("list")
@handle_errors
def mcp_list(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Output as JSON (the default)"),
) -> None:
    """List the tools exposed over MCP and their JSON Schemas."""
    from shuhpc import mcp

    output.emit(mcp.list_tools(), format=result_format(json_output))


# ---------------------------------------------------------------------- #
# Plugins
# ---------------------------------------------------------------------- #
plugins_app = typer.Typer(help="Plugin management")
app.add_typer(plugins_app, name="plugins")


@plugins_app.command("list")
@handle_errors
def plugins_list(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Output as JSON (the default)"),
) -> None:
    """List discovered/loaded plugins."""
    output.emit(plugins.status(), format=result_format(json_output))


# ---------------------------------------------------------------------- #
# Interactive command prompt (AWS auto-prompt style)
# ---------------------------------------------------------------------- #
@app.command("prompt")
@handle_errors
def prompt_() -> None:
    """Interactively browse the command tree and fill in arguments, for when
    you don't know the exact command.

    0) List the top-level commands and pick one; if it is a command group, drill down;
    1) Ask for that command's arguments one by one (required ones must be given,
       optional ones can be skipped);
    2) Assemble the full command and execute it. Non-interactive terminals are refused.
    """
    if not sys.stdin.isatty():
        raise ShuhpcError(
            "prompt requires an interactive terminal; scripts should use explicit "
            "commands and arguments"
        )

    from typer.main import get_command

    root = get_command(app)

    def choose(options: list[str], label: str) -> str:
        for i, name in enumerate(options, 1):
            output.console.print(f"  [cyan]{i}[/cyan] {name}")
        while True:
            raw = typer.prompt(f"{label} (number or name)")
            if raw.isdigit() and 1 <= int(raw) <= len(options):
                return options[int(raw) - 1]
            if raw in options:
                return raw
            output.info(f"Invalid selection: {raw}")

    path: list[str] = []
    node: Any = root
    while _is_group(node):
        names = sorted(node.commands)
        if not names:
            break
        selected = choose(names, "Select command" if path else "Select command group")
        path.append(selected)
        node = node.commands[selected]
        if not _is_group(node):
            break

    argv = list(path)
    for param in getattr(node, "params", []):
        opts = list(getattr(param, "opts", []))
        if not opts:
            continue
        flag = next((o for o in opts if o.startswith("--")), opts[0])
        if flag in ("--help", "-h"):
            continue
        name = getattr(param, "name", flag.lstrip("-"))
        required = bool(getattr(param, "required", False))
        if required or typer.confirm(f"Set {flag} ({name})?", default=False):
            default = getattr(param, "default", None)
            value = typer.prompt(name, default=default if not required else ...)
            argv += [flag, str(value)]

    output.info(f"[dim]Running: shuhpc {' '.join(argv)}[/dim]")
    app(args=argv, prog_name="shuhpc", standalone_mode=False)


def _is_group(node: Any) -> bool:
    """Click/Typer group detection (compatible with typer's bundled _click copy)."""
    return hasattr(node, "commands") and isinstance(getattr(node, "commands", None), dict)


# ---------------------------------------------------------------------- #
# Entry point
# ---------------------------------------------------------------------- #
plugins.load(app)

if __name__ == "__main__":
    app()
