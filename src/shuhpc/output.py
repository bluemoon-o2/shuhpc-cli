"""Terminal output: rich tables, JSON, spinner, error messages."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import jmespath
import yaml
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from shuhpc.errors import ConfigError, ShuhpcError
from shuhpc.usage import yuan_per_real_hour

console = Console()
error_console = Console(stderr=True)

FORMATS = ("json", "table", "text", "yaml")


def stdout_is_tty() -> bool:
    """Whether stdout is connected to a terminal."""
    return console.is_terminal


# Global output shape, injected by the CLI's --query / --compact / --output so callers
# receive only the fields they request.
_query: str | None = None
_compact: bool = False
_format: str = "json"


def configure(
    *,
    query: str | None = None,
    compact: bool | None = None,
    json_mode: bool | None = None,
    output_format: str | None = None,
) -> None:
    """Set process-wide output options. ``None`` means keep the current value / auto-detect."""
    global _query, _compact, _format
    if query is not None:
        _query = query
    else:
        _query = None
    if compact is not None:
        _compact = compact
    if output_format is not None:
        if output_format not in FORMATS:
            raise ConfigError(
                f"unsupported output format {output_format!r}; choose from: {', '.join(FORMATS)}"
            )
        _format = output_format
    if json_mode is not None:
        # Backward compatibility with older callers: when json_mode is given explicitly, infer
        # the format from it (json/yaml are machine modes).
        _format = ("json" if json_mode else "table") if output_format is None else _format


def is_json_mode() -> bool:
    """Whether the current output mode is machine-readable (dry-run, ack, etc. pick their output
    shape based on this)."""
    return _format in ("json", "yaml")


def current_format() -> str:
    return _format


def emit(
    data: Any,
    renderer: Any = None,
    *,
    render_data: Any = None,
    raw: bool = False,
    format: str | None = None,
    **render_kwargs: Any,
) -> None:
    """Emit a command result in the specified/current format.

    ``renderer`` is the human-readable rendering function for ``table`` format (e.g.
    ``render_notebooks``); all other formats go through structured serialization to keep stdout
    parseable. ``render_data`` is for cases where the table needs the raw model rather than a
    serialized dict. ``format`` lets a command-local ``--json`` override the global ``--output``.
    """
    fmt = format or _format
    if fmt not in FORMATS:
        raise ConfigError(f"unsupported output format {fmt!r}; choose from: {', '.join(FORMATS)}")
    projected = data if raw else _project(data)
    if fmt == "table":
        # Apply --query to table output too. A scalar projection has no table
        # structure, so print it plainly; otherwise keep the original renderer
        # and raw model objects when no projection was applied.
        if not isinstance(projected, (dict, list)):
            _emit_text(projected)
        elif projected is data:
            target = render_data if render_data is not None else projected
            (renderer or render_key_values)(target, **render_kwargs)
        else:
            # A projection flattened the models into plain data; the specialized
            # renderer can no longer consume them.
            render_key_values(projected)
        return
    if fmt == "json":
        _emit_json(projected)
    elif fmt == "yaml":
        text = yaml.safe_dump(projected, allow_unicode=True, sort_keys=False)
        console.print(text, soft_wrap=True, markup=False, highlight=False)
    elif fmt == "text":
        _emit_text(projected)


def _emit_text(data: Any) -> None:
    """Plain text: no ANSI, no box lines, suitable for logs and simple scripts."""
    if isinstance(data, list):
        for row in data:
            if isinstance(row, dict):
                console.print(" ".join(f"{k}={v}" for k, v in row.items()), markup=False)
            else:
                console.print(str(row), markup=False)
    elif isinstance(data, dict):
        for key, value in data.items():
            console.print(f"{key}: {value}", markup=False)
    else:
        console.print(str(data), markup=False)


def _project(data: Any) -> Any:
    if not _query:
        return data
    try:
        return jmespath.search(_query, data)
    except Exception as exc:
        raise ConfigError(f"invalid --query expression {_query!r}: {exc}") from exc


def _emit_json(data: Any) -> None:
    if _compact:
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(data, ensure_ascii=False, indent=2)
    # markup=False: when data contains [xxx], rich must not consume it as a tag.
    console.print(text, soft_wrap=True, markup=False, highlight=False)


def print_json(data: Any) -> None:
    """Output JSON.

    Serialization is single-line by default for machine formats (control it with
    ``--compact``/``--pretty``); it is indented only when ``compact=False`` (the
    ``--pretty`` flag, or the default for ``--output table``). ``--query`` projects
    the data onto the needed fields before serializing.
    """
    _emit_json(_project(data))


def print_json_raw(data: Any) -> None:
    """Do not apply ``--query``: the error envelope must be shown in full, not hidden by
    projection into null."""
    _emit_json(data)


def print_compact(rows: list[dict[str, Any]]) -> None:
    """Compact JSON (NDJSON): one object per line, fields trimmed to what's needed.

    Reading the full JSON of ``gpu list`` costs an agent 30KB (40 containers, mostly finished
    historical tasks), when what it usually needs is just "the running ones + their ID/status".
    The full JSON is still available (``--json``); brief is the lightweight default for everyday
    queries.
    """
    for row in rows:
        projected = _project(row)
        print(json.dumps(projected, ensure_ascii=False, separators=(",", ":")))


def render_brief(rows: list[dict[str, Any]]) -> None:
    """Human-readable renderer for ``--brief`` rows (table/text go through ``emit``)."""
    if not rows:
        return
    columns = list(rows[0])
    table = Table(title="Brief", header_style="bold cyan")
    for column in columns:
        table.add_column(column)
    for row in rows:
        table.add_row(*(str(row.get(column, "")) for column in columns))
    console.print(table)


def emit_brief(rows: list[dict[str, Any]], *, format: str | None = None) -> None:
    """Emit brief rows, honoring ``--output``.

    ``json`` keeps the token-economical NDJSON shape (one compact object per line);
    every other format uses the normal ``emit`` path (table/text/yaml).
    """
    fmt = format or _format
    if fmt == "json":
        print_compact(rows)
    else:
        emit(rows, render_brief, format=fmt)


def info(message: str) -> None:
    """Progress, hints and diagnostic messages always go to stderr.

    stdout carries only the command's formal result (JSON or human-readable table), so
    ``shuhpc --json ... | jq`` always gets a single parseable payload, never polluted by process
    messages like "auto-selecting template".
    """
    error_console.print(message)


def print_error(message: str, hint: str | None = None) -> None:
    """Print an error message (stderr), with an optional hint."""
    error_console.print(f"[bold red]Error:[/bold red]{message}")
    if hint:
        error_console.print(f"[dim]Hint: {hint}[/dim]")


def _emit_stderr_json(data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    error_console.print(text, soft_wrap=True, markup=False, highlight=False)


def _error_envelope(
    error_type: str, message: str, code: int, *, status_code: int | None = None
) -> dict[str, Any]:
    """Build the structured error envelope shared by command and usage errors."""
    error: dict[str, Any] = {"type": error_type, "message": message, "exit_code": code}
    if status_code is not None:
        error["status_code"] = status_code
    return {"ok": False, "error": error}


def render_error(exc: Exception) -> int:
    """Render an error and return an exit code. Error content always goes only to stderr.

    In machine-readable mode (JSON/YAML by default, unless ``--output table`` is explicit), emit a
    structured envelope so the agent can read ``error.type`` / ``error.exit_code`` directly; in
    human-readable mode it remains rich text with a hint.
    """
    error_type = type(exc).__name__
    if isinstance(exc, ShuhpcError):
        code, message = exc.exit_code, str(exc)
    elif hasattr(exc, "response"):
        code, message = 1, str(exc)
    else:
        code, message = 1, f"{error_type}: {exc}"
    if is_json_mode():
        envelope = _error_envelope(
            error_type, message, code, status_code=getattr(exc, "status_code", None)
        )
        if _format == "yaml":
            error_console.print(
                yaml.safe_dump(envelope, allow_unicode=True, sort_keys=False),
                soft_wrap=True,
                markup=False,
                highlight=False,
            )
        else:
            _emit_stderr_json(envelope)
    else:
        print_error(message)
    return code


def render_usage_error(exc: Exception, message: str, exit_code: int) -> None:
    """Emit a structured envelope for Click usage errors.

    Usage errors are raised while parsing, before the global callback (and thus
    ``--output``) is processed, so always use the JSON envelope on stderr.
    """
    _emit_stderr_json(_error_envelope(type(exc).__name__, message, exit_code))


@contextmanager
def spinner(message: str) -> Iterator[None]:
    """Show a loading spinner. Automatically degrades to text in non-TTY environments."""
    if not console.is_terminal:
        console.print(f"… {message}")
        try:
            yield
        finally:
            console.print(message)
        return

    import itertools

    chars = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    spin = itertools.cycle(chars)
    stop = False

    def _render() -> None:
        with console._lock:
            console.print(f"\r[cyan]{next(spin)}[/cyan] {message}", end="", highlight=False)

    import threading

    def _loop() -> None:
        while not stop:
            _render()
            import time

            time.sleep(0.08)
            console.file.write("\b" * (len(message) + 4))
            console.file.flush()

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop = True
        thread.join(timeout=0.2)
        console.file.write("\r" + " " * (len(message) + 4) + "\r")
        console.file.flush()


def render_gpu_usage(items: list[Any]) -> None:
    table = Table(title="GPU resource usage", header_style="bold cyan")
    table.add_column("Model", style="bold")
    table.add_column("Total", justify="right")
    table.add_column("Allocated", justify="right")
    table.add_column("Free", justify="right")
    table.add_column("Usage", justify="right")
    for item in items:
        total = item.total
        used = item.allocated
        pct = f"{used / total * 100:.1f}%" if total else "-"
        color = "green" if item.free > 0 else "red"
        table.add_row(
            item.gpuModel,
            str(total),
            str(used),
            f"[{color}]{item.free}[/{color}]",
            pct,
        )
    console.print(table)


def render_notebooks(items: list[Any]) -> None:
    table = Table(title="My GPU containers", header_style="bold cyan")
    table.add_column("ID", justify="right", style="dim")
    table.add_column("Name")
    table.add_column("Status")
    table.add_column("GPU", justify="right")
    table.add_column("CPU", justify="right")
    table.add_column("Memory")
    table.add_column("Start time")
    table.add_column("¥/real hour", justify="right")
    table.add_column("GPU hours / spent")
    status_style = {
        "Running": "green",
        "Waiting": "yellow",
        "Pending": "cyan",
        "Failed": "red",
        "Unknown": "dim",
        "Terminating": "yellow",
        "Succeeded": "dim",
    }
    for nb in items:
        tpl = nb.sysPodTemplates
        status = nb.status
        style = status_style.get(status, "")
        table.add_row(
            str(nb.id),
            nb.showName,
            f"[{style}]{status}[/{style}]" if style else status,
            str(tpl.gpu if tpl else "-"),
            str(tpl.cpu if tpl else "-"),
            (tpl.memory if tpl else "-") or "-",
            nb.lastProbeTime or "-",
            f"¥{nb.yuan_per_real_hour:.2f}" if nb.yuan_per_real_hour else "-",
            (
                f"{nb.expenditureFormat} weighted ¥{nb.spent_yuan:,.0f}"
                if nb.expenditureFormat and nb.spent_yuan is not None
                else (nb.expenditureFormat or "-")
            ),
        )
    console.print(table)


def render_quota(data: Any) -> None:
    table = Table(title="My quota", header_style="bold cyan")
    table.add_column("Item", style="bold")
    table.add_column("Value")
    for k, v in [
        ("Total machine-hours", data.timeQuotaFormat),
        ("Used machine-hours", data.usedTimeFormat),
        ("Remaining machine-hours", data.unUsedTimeFormat),
    ]:
        if v is not None:
            table.add_row(k, str(v))
    console.print(table)


def render_templates(items: list[Any], gpu_model: str | None = None) -> None:
    title = f"GPU templates ({gpu_model})" if gpu_model else "GPU templates"
    table = Table(title=title, header_style="bold cyan")
    table.add_column("ID", justify="right", style="dim")
    table.add_column("Name")
    table.add_column("GPU model")
    table.add_column("GPU", justify="right")
    table.add_column("CPU", justify="right")
    table.add_column("Memory")
    table.add_column("¥/real hour", justify="right")
    table.add_column("Available")
    for t in items:
        table.add_row(
            str(t.id),
            t.name or "-",
            t.gpuModel or "-",
            str(t.gpu if t.gpu is not None else "-"),
            str(t.cpu if t.cpu is not None else "-"),
            (t.memory or "-") or "-",
            f"¥{yuan_per_real_hour(t.pricing):.2f}" if t.pricing else "-",
            "[green]Yes[/green]" if t.enabled else "[red]No[/red]",
        )
    console.print(table)


def render_jobs(items: list[Any]) -> None:
    table = Table(title="CPU jobs", header_style="bold cyan")
    table.add_column("Job ID")
    table.add_column("Name")
    table.add_column("Status")
    table.add_column("CPU", justify="right")
    table.add_column("Queue")
    table.add_column("Submit time")
    status_style = {
        "statR": "green",
        "statQ": "yellow",
        "statH": "cyan",
        "statS": "magenta",
        "statE": "dim",
        "statC": "green",
        "statT": "cyan",
        "statW": "dim",
        "change": "yellow",
    }
    for j in items:
        status = j.status or j.jobStatus if hasattr(j, "jobStatus") else j.status
        style = status_style.get(status or "", "")
        table.add_row(
            j.jobId or str(j.id or "-"),
            j.showName or j.name or "-",
            f"[{style}]{status}[/{style}]" if style else (status or "-"),
            str(j.jobProcNum if j.jobProcNum is not None else "-"),
            j.queueName or "-",
            j.submitTime or "-",
        )
    console.print(table)


def render_volumes(items: list[Any]) -> None:
    table = Table(title="GPU volumes", header_style="bold cyan")
    table.add_column("ID", justify="right", style="dim")
    table.add_column("Name")
    table.add_column("Capacity", justify="right")
    table.add_column("Status")
    table.add_column("Mounted by")
    table.add_column("Created")
    for v in items:
        table.add_row(
            str(v.id),
            v.name,
            f"{v.storage}Gi",
            v.phase or "-",
            ", ".join(v.pods) if v.pods else "-",
            v.createTime or "-",
        )
    console.print(table)


def render_files(tree: Any, path: str = "/") -> None:
    table = Table(title=f"Files: {path}", header_style="bold cyan")
    table.add_column("Name")
    table.add_column("Type")
    table.add_column("Size")
    table.add_column("Time")
    table.add_column("Permissions")
    for node in tree.Nodes:
        if node.is_dir:
            name = f"[cyan]{node.Name}[/cyan]"
            kind = "[cyan]Directory[/cyan]"
        else:
            name = node.Name
            kind = "File"
        table.add_row(
            name,
            kind,
            node.Size or "-",
            node.Time or "-",
            node.Permission or "-",
        )
    console.print(table)


def render_key_values(data: Any) -> None:
    """Render a dict/model as key-value pairs."""
    if hasattr(data, "model_dump"):
        items = data.model_dump(exclude_none=True)
    elif isinstance(data, dict):
        items = data
    else:
        console.print(data)
        return
    for k, v in items.items():
        console.print(f"[bold]{k}[/bold]: {v}")


def panel(title: str, content: str) -> None:
    console.print(Panel(content, title=title, border_style="cyan"))
