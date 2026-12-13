"""MCP (Model Context Protocol) server exposing shuhpc commands as tools.

Uses the official MCP SDK's low-level ``Server`` over stdio (start it with
``shuhpc mcp serve``): stdout carries only MCP protocol traffic, diagnostics go
to stderr. Every tool ultimately becomes a normal in-process CLI invocation via
``CliRunner``, so exit codes, ``--dry-run``, profiles, and the JSON error
envelope behave exactly as they do on the command line.

Every tool accepts four shared global parameters that are mapped to CLI options
*before* the subcommand: ``query`` (--query JMESPath projection), ``output``
(--output json/table/text/yaml), ``profile`` (--profile), and ``compact``
(True -> --compact, False -> --pretty; omitting it keeps the CLI default).
Absent values change nothing, so existing callers stay compatible.

A successful result carries a text block and, when the CLI printed JSON, a
``structuredContent`` block (supported by the installed MCP SDK). On failure
both streams are preserved: the structured error envelope written to stderr is
appended to any stdout output, and the invocation exception is included.

Deliberately not exposed as tools: ``volume mount`` (a foreground FUSE mount
that blocks until it is unmounted), ``prompt`` (requires an interactive
terminal), and ``mcp serve`` (recursive: it would start a server inside the
server). ``login`` *is* exposed, but a browser login may block for up to its
``timeout`` seconds; use ``no_browser=True`` on headless machines.
"""

from __future__ import annotations

import json
import threading
from typing import Any

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from typer.testing import CliRunner

from shuhpc import __version__, output

# Shared global parameters injected into every tool's inputSchema and mapped
# into argv before the subcommand. Keep in sync with shuhpc.cli.main.
GLOBAL_PARAMS: dict[str, dict[str, Any]] = {
    "query": {
        "type": "string",
        "description": "JMESPath projection applied to the result (same as the CLI --query).",
    },
    "output": {
        "type": "string",
        "enum": list(output.FORMATS),
        "description": "Output format (same as the CLI --output). Defaults to json.",
    },
    "profile": {
        "type": "string",
        "description": "Configuration profile to use (same as the CLI --profile).",
    },
    "compact": {
        "type": "boolean",
        "description": "True -> --compact (single-line JSON), False -> --pretty (indented). "
        "Omit to keep the CLI default.",
    },
}
_GLOBAL_VALUE_FLAGS = {"query": "--query", "output": "--output", "profile": "--profile"}

# Behavioral hints advertised to MCP clients. Only genuinely read-only tools
# get readOnlyHint=True; tools that delete/overwrite state get destructiveHint.
_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True}
_WRITE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False}
_IDEMPOTENT_WRITE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True}
_DESTRUCTIVE = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False}
_DESTRUCTIVE_IDEMPOTENT = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": True,
}

# Tool table: params maps {argument name: (JSON type, description)}; the other
# fields describe how to map to CLI argv. ``constraints`` adds JSON Schema
# keywords (minimum/enum/...) to individual parameters, and ``annotations``
# holds the MCP behavioral hints above.
TOOLS: list[dict[str, Any]] = [
    {
        "name": "whoami",
        "description": "Current logged-in user identity (by default userId/name/roles)",
        "params": {},
        "required": [],
        "cmd": ["whoami"],
        "annotations": _READ_ONLY,
    },
    {
        "name": "env",
        "description": "Show login status, config path, and bundled binary status",
        "params": {},
        "required": [],
        "cmd": ["env"],
        "annotations": _READ_ONLY,
    },
    {
        "name": "login",
        "description": "Log in using existing credentials or a browser session. Browser login "
        "MAY BLOCK for up to `timeout` seconds while waiting for you to finish in "
        "the browser; on a headless machine use no_browser=True to only reuse an "
        "existing browser session.",
        "params": {
            "no_browser": (
                "boolean",
                "Do not open a browser; only reuse an existing browser session",
            ),
            "timeout": (
                "number",
                "Seconds to wait for browser login to complete (default 180)",
            ),
        },
        "required": [],
        "cmd": ["login"],
        "constraints": {"timeout": {"minimum": 0}},
        "switches": {"no_browser": "--no-browser"},
        "local": {"timeout": "--timeout"},
        "annotations": _IDEMPOTENT_WRITE,
    },
    {
        "name": "logout",
        "description": "Clear local login state (a later login will authenticate again)",
        "params": {},
        "required": [],
        "cmd": ["logout"],
        "annotations": _DESTRUCTIVE_IDEMPOTENT,
    },
    {
        "name": "quota",
        "description": "Show GPU quota",
        "params": {},
        "required": [],
        "cmd": ["quota"],
        "annotations": _READ_ONLY,
    },
    {
        "name": "gpu_status",
        "description": "Platform GPU resources: total/allocated/free (public endpoint, "
        "no login required)",
        "params": {},
        "required": [],
        "cmd": ["gpu", "status"],
        "annotations": _READ_ONLY,
    },
    {
        "name": "gpu_list",
        "description": "List my GPU containers, filtering out destroyed ones by default",
        "params": {
            "status": ("string", "Filter by status, e.g. Running / Succeeded (comma-separated)"),
            "limit": ("integer", "Maximum number of results to return"),
            "brief": ("boolean", "Keep only id/status/name/Pod"),
            "all_containers": ("boolean", "Include destroyed containers"),
        },
        "required": [],
        "cmd": ["gpu", "list"],
        "local": {"status": "--status", "limit": "--limit"},
        "switches": {"brief": "--brief", "all_containers": "--all"},
        # Status is an open, comma-separated set of platform values, so it
        # cannot be safely restricted to an enum here.
        "constraints": {"limit": {"minimum": 1}},
        "annotations": _READ_ONLY,
    },
    {
        "name": "gpu_templates",
        "description": "List available GPU container templates",
        "params": {
            "gpu_model": ("string", "Filter by GPU model, e.g. A100/4090"),
            "brief": ("boolean", "Keep only key fields"),
        },
        "required": [],
        "cmd": ["gpu", "templates"],
        "local": {"gpu_model": "--gpu-model"},
        "switches": {"brief": "--brief"},
        "annotations": _READ_ONLY,
    },
    {
        "name": "gpu_detail",
        "description": "Show details of a single GPU container (including SSH information)",
        "params": {"notebook_id": ("integer", "Container ID")},
        "required": ["notebook_id"],
        "cmd": ["gpu", "detail"],
        "positionals": ["notebook_id"],
        "constraints": {"notebook_id": {"minimum": 1}},
        "annotations": _READ_ONLY,
    },
    {
        "name": "gpu_show",
        "description": "Alias for gpu_detail: show details of a GPU container",
        "params": {"notebook_id": ("integer", "Container ID")},
        "required": ["notebook_id"],
        "cmd": ["gpu", "show"],
        "positionals": ["notebook_id"],
        "constraints": {"notebook_id": {"minimum": 1}},
        "annotations": _READ_ONLY,
    },
    {
        "name": "gpu_create",
        "description": "Create a GPU container (really consumes quota and incurs charges; "
        "consider a dry-run first)",
        "params": {
            "name": ("string", "Container name"),
            "gpu_model": ("string", "GPU model, e.g. A100/4090"),
            "template_id": ("integer", "Template ID (selected automatically by default)"),
            "volume_ids": (
                "string",
                "Disk IDs, comma-separated (selected automatically by default)",
            ),
            "wait": ("boolean", "Block until the container reaches Running"),
            "dry_run": ("boolean", "Only print the plan; produce no side effects"),
        },
        "required": ["name", "gpu_model"],
        "cmd": ["gpu", "create"],
        "global": {"dry_run": "--dry-run"},
        "local": {
            "name": "--name",
            "gpu_model": "--gpu-model",
            "template_id": "--template-id",
            "volume_ids": "--volume",
        },
        "switches": {"wait": "--wait"},
        "constraints": {"template_id": {"minimum": 1}},
        "annotations": _WRITE,
    },
    {
        "name": "gpu_delete",
        "description": "Destroy a GPU container (irreversible; unsaved data is lost)",
        "params": {
            "notebook_id": ("integer", "Container ID"),
            "yes": ("boolean", "Skip interactive confirmation"),
            "dry_run": ("boolean", "Only print the plan; produce no side effects"),
        },
        "required": ["notebook_id"],
        "cmd": ["gpu", "delete"],
        "global": {"dry_run": "--dry-run"},
        "positionals": ["notebook_id"],
        "switches": {"yes": "--yes"},
        "constraints": {"notebook_id": {"minimum": 1}},
        "annotations": _DESTRUCTIVE,
    },
    {
        "name": "gpu_port_add",
        "description": "Create a port forward for a container port",
        "params": {
            "notebook_id": ("integer", "Container ID"),
            "port": ("integer", "Port inside the container"),
            "dry_run": ("boolean", "Only print the plan"),
        },
        "required": ["notebook_id", "port"],
        "cmd": ["gpu", "port", "add"],
        "global": {"dry_run": "--dry-run"},
        "local": {"notebook_id": "--id", "port": "--port"},
        "constraints": {"notebook_id": {"minimum": 1}, "port": {"minimum": 1, "maximum": 65535}},
        "annotations": _WRITE,
    },
    {
        "name": "gpu_port_del",
        "description": "Delete a port forward",
        "params": {
            "node_port_id": ("integer", "Port-forward record ID"),
            "dry_run": ("boolean", "Only print the plan"),
        },
        "required": ["node_port_id"],
        "cmd": ["gpu", "port", "del"],
        "global": {"dry_run": "--dry-run"},
        "local": {"node_port_id": "--id"},
        "constraints": {"node_port_id": {"minimum": 1}},
        "annotations": _DESTRUCTIVE,
    },
    {
        "name": "job_list",
        "description": "List CPU jobs",
        "params": {
            "status": ("string", "Filter by status, comma-separated, e.g. statR,statQ"),
            "limit": ("integer", "Maximum number of results to return"),
        },
        "required": [],
        "cmd": ["job", "list"],
        "local": {"status": "--status", "limit": "--limit"},
        "constraints": {"limit": {"minimum": 1}},
        "annotations": _READ_ONLY,
    },
    {
        "name": "job_cancel",
        "description": "Cancel CPU jobs (multiple allowed, irreversible)",
        "params": {
            "job_ids": ("array", "List of job IDs"),
            "yes": ("boolean", "Skip interactive confirmation"),
            "dry_run": ("boolean", "Only print the plan"),
        },
        "required": ["job_ids"],
        "cmd": ["job", "cancel"],
        "global": {"dry_run": "--dry-run"},
        "positionals": ["job_ids"],
        "switches": {"yes": "--yes"},
        "annotations": _DESTRUCTIVE,
    },
    {
        "name": "job_suspend",
        "description": "Suspend CPU jobs (multiple allowed)",
        "params": {
            "job_ids": ("array", "List of job IDs"),
            "yes": ("boolean", "Skip interactive confirmation"),
            "dry_run": ("boolean", "Only print the plan"),
        },
        "required": ["job_ids"],
        "cmd": ["job", "suspend"],
        "global": {"dry_run": "--dry-run"},
        "positionals": ["job_ids"],
        "switches": {"yes": "--yes"},
        "annotations": _DESTRUCTIVE,
    },
    {
        "name": "job_resume",
        "description": "Resume a CPU job",
        "params": {
            "job_id": ("string", "Job ID"),
            "dry_run": ("boolean", "Only print the plan"),
        },
        "required": ["job_id"],
        "cmd": ["job", "resume"],
        "global": {"dry_run": "--dry-run"},
        "positionals": ["job_id"],
        "annotations": _IDEMPOTENT_WRITE,
    },
    {
        "name": "volume_list",
        "description": "List GPU data disks",
        "params": {},
        "required": [],
        "cmd": ["volume", "list"],
        "annotations": _READ_ONLY,
    },
    {
        "name": "volume_umount",
        "description": "Unmount a local data disk mount",
        "params": {
            "mountpoint": ("string", "Mountpoint path"),
            "dry_run": ("boolean", "Only print the plan"),
        },
        "required": ["mountpoint"],
        "cmd": ["volume", "umount"],
        "global": {"dry_run": "--dry-run"},
        "positionals": ["mountpoint"],
        "annotations": _DESTRUCTIVE,
    },
    {
        "name": "file_ls",
        "description": "List files on a data disk or inside a container",
        "params": {
            "volume_id": ("integer", "Disk ID (choose either this or notebook_id)"),
            "notebook_id": ("integer", "Container ID (choose either this or volume_id)"),
            "path": ("string", "Directory path"),
        },
        "required": [],
        "cmd": ["file", "ls"],
        "local": {"volume_id": "--volume", "notebook_id": "--id", "path": "--path"},
        "constraints": {"volume_id": {"minimum": 1}, "notebook_id": {"minimum": 1}},
        "annotations": _READ_ONLY,
    },
    {
        "name": "file_upload",
        "description": "Upload a local file to a data disk or container (--path is a directory)",
        "params": {
            "volume_id": ("integer", "Disk ID"),
            "notebook_id": ("integer", "Container ID"),
            "local": ("string", "Local file path"),
            "path": ("string", "Remote target directory"),
            "dry_run": ("boolean", "Only print the plan"),
        },
        "required": ["local"],
        "cmd": ["file", "upload"],
        "global": {"dry_run": "--dry-run"},
        "local": {
            "volume_id": "--volume",
            "notebook_id": "--id",
            "local": "--local",
            "path": "--path",
        },
        "constraints": {"volume_id": {"minimum": 1}, "notebook_id": {"minimum": 1}},
        "annotations": _DESTRUCTIVE,
    },
    {
        "name": "file_download",
        "description": "Download a file from a data disk or container",
        "params": {
            "volume_id": ("integer", "Disk ID"),
            "notebook_id": ("integer", "Container ID"),
            "remote": ("string", "Remote file path"),
            "local": ("string", "Local path to save to"),
            "dry_run": ("boolean", "Only print the plan"),
        },
        "required": ["remote"],
        "cmd": ["file", "download"],
        "global": {"dry_run": "--dry-run"},
        "local": {
            "volume_id": "--volume",
            "notebook_id": "--id",
            "remote": "--remote",
            "local": "--local",
        },
        "constraints": {"volume_id": {"minimum": 1}, "notebook_id": {"minimum": 1}},
        "annotations": _WRITE,
    },
    {
        "name": "exec_command",
        "description": "Run a single command inside a container; returns exit_code/stdout/stderr. "
        "The command itself may modify the container.",
        "params": {
            "notebook_id": ("integer", "Container ID"),
            "command": ("string", "Command to execute"),
            "timeout": ("number", "Seconds to wait for output"),
            "pod": ("string", "Specify the Pod"),
            "container": ("string", "Specify the container"),
            "with_command": ("boolean", "Echo the command and container ID in the result"),
        },
        "required": ["notebook_id", "command"],
        "cmd": ["exec"],
        "local": {
            "notebook_id": "--id",
            "command": "--command",
            "timeout": "--timeout",
            "pod": "--pod",
            "container": "--container",
        },
        "switches": {"with_command": "--with-command"},
        "constraints": {"notebook_id": {"minimum": 1}, "timeout": {"minimum": 0}},
        # An arbitrary command can do anything, so do not advertise it as
        # read-only or merely additive.
        "annotations": _DESTRUCTIVE,
    },
    {
        "name": "ssh_prepare",
        "description": "Start sshd inside the container and ensure port forwarding; "
        "return a copyable ssh command",
        "params": {
            "notebook_id": ("integer", "Container ID"),
            "port": ("integer", "sshd port inside the container"),
            "user": ("string", "Login username"),
            "no_start": ("boolean", "Skip starting sshd"),
            "check_only": ("boolean", "Only perform a connectivity check"),
            "dry_run": ("boolean", "Only print the plan"),
        },
        "required": ["notebook_id"],
        "cmd": ["ssh"],
        "global": {"dry_run": "--dry-run"},
        "local": {"notebook_id": "--id", "port": "--port", "user": "--user"},
        "switches": {"no_start": "--no-start", "check_only": "--check"},
        "constraints": {"notebook_id": {"minimum": 1}, "port": {"minimum": 1, "maximum": 65535}},
        "annotations": _IDEMPOTENT_WRITE,
    },
    {
        "name": "usage",
        "description": "Quota and consumption analysis (including the daily series)",
        # The CLI clamps days to at least 7, so smaller values are valid inputs
        # and are not rejected by a `minimum: 7` schema constraint.
        "params": {"days": ("integer", "Number of days covered (clamped to at least 7)")},
        "required": [],
        "cmd": ["usage"],
        "local": {"days": "--days"},
        "annotations": _READ_ONLY,
    },
    {
        "name": "doctor",
        "description": "One-shot health check: environment/login/tunnel/mounts/credential "
        "leaks (read-only)",
        "params": {},
        "required": [],
        "cmd": ["doctor"],
        "annotations": _READ_ONLY,
    },
    {
        "name": "log",
        "description": "Show persistent logs and the audit trail",
        "params": {
            "lines": ("integer", "Number of trailing lines to show (default 20)"),
            "audit": ("boolean", "Show only the audit trail"),
            "grep": ("string", "Filter log lines by keyword"),
        },
        "required": [],
        "cmd": ["log"],
        "local": {"lines": "--lines", "grep": "--grep"},
        "switches": {"audit": "--audit"},
        "constraints": {"lines": {"minimum": 1}},
        "annotations": _READ_ONLY,
    },
    {
        "name": "profile_list",
        "description": "List configuration profiles and the currently active one",
        "params": {},
        "required": [],
        "cmd": ["profile", "list"],
        "annotations": _READ_ONLY,
    },
    {
        "name": "profile_use",
        "description": "Switch the default configuration profile",
        "params": {"name": ("string", "Profile name to activate")},
        "required": ["name"],
        "cmd": ["profile", "use"],
        "positionals": ["name"],
        "annotations": _IDEMPOTENT_WRITE,
    },
    {
        "name": "config_set",
        "description": "Set a local configuration value (currently only `output` is supported)",
        "params": {
            "key": ("string", "Configuration key (only 'output' is valid)"),
            "value": ("string", "New default output format"),
        },
        "required": ["key", "value"],
        "cmd": ["config", "set"],
        "positionals": ["key", "value"],
        "constraints": {"key": {"enum": ["output"]}, "value": {"enum": list(output.FORMATS)}},
        "annotations": _IDEMPOTENT_WRITE,
    },
    {
        "name": "plugins_list",
        "description": "List discovered/loaded plugins",
        "params": {},
        "required": [],
        "cmd": ["plugins", "list"],
        "annotations": _READ_ONLY,
    },
]


def _annotations(tool: dict[str, Any]) -> dict[str, bool]:
    """Return MCP behavioral hints (camelCase keys) for a tool."""
    hints = tool.get("annotations", {})
    return {
        "readOnlyHint": bool(hints.get("readOnlyHint", False)),
        "destructiveHint": bool(hints.get("destructiveHint", False)),
        "idempotentHint": bool(hints.get("idempotentHint", False)),
    }


def _schema_for(tool: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema for a tool, including the shared global parameters."""
    properties: dict[str, Any] = {}
    for name, (kind, desc) in tool["params"].items():
        prop: dict[str, Any] = {"type": kind, "description": desc}
        prop.update(tool.get("constraints", {}).get(name, {}))
        properties[name] = prop
    for name, spec in GLOBAL_PARAMS.items():
        properties[name] = dict(spec)
    return {"type": "object", "properties": properties, "required": list(tool["required"])}


def list_tools() -> list[dict[str, Any]]:
    """Descriptions for MCP tools/list (shown by ``shuhpc mcp list`` and used by the SDK)."""
    return [
        {
            "name": tool["name"],
            "description": tool["description"],
            "inputSchema": _schema_for(tool),
            "annotations": _annotations(tool),
        }
        for tool in TOOLS
    ]


def _arg_str(value: Any) -> str:
    """Format a tool argument as a single CLI token (integral floats become ints)."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _build_argv(tool: dict[str, Any], arguments: dict[str, Any]) -> list[str]:
    """Map tool arguments into CLI argv; global options must come before subcommands."""
    argv = [flag for key, flag in tool.get("global", {}).items() if arguments.get(key) is True]
    for key, flag in _GLOBAL_VALUE_FLAGS.items():
        value = arguments.get(key)
        if value is not None:
            argv.extend([flag, _arg_str(value)])
    if arguments.get("compact") is not None:
        argv.append("--compact" if arguments["compact"] else "--pretty")
    argv.extend(tool["cmd"])
    for key in tool.get("positionals", []):
        value = arguments.get(key)
        if value is None:
            continue
        if isinstance(value, list):
            argv.extend(_arg_str(item) for item in value)
        else:
            argv.append(_arg_str(value))
    for key, flag in tool.get("local", {}).items():
        value = arguments.get(key)
        if value is not None:
            argv.extend([flag, _arg_str(value)])
    argv.extend(
        flag for key, flag in tool.get("switches", {}).items() if arguments.get(key) is True
    )
    return argv


def _parse_json(text: str) -> Any | None:
    """Return a JSON object/array from ``text``, or None if it is not parseable."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, (dict, list)) else None


def _first_json(*texts: str) -> Any | None:
    """First parseable JSON object/array among ``texts`` (in priority order)."""
    for text in texts:
        parsed = _parse_json(text)
        if parsed is not None:
            return parsed
    return None


# CliRunner().invoke runs in-process and shares global mutable state
# (output._format/_query, config._profile_override, logs._installed), so
# concurrent MCP calls must not interleave an invocation.
_INVOKE_LOCK = threading.Lock()

# The installed SDK exposes structured_content (alias structuredContent) on
# CallToolResult; older SDKs do not. Detect it so text-only results still work.
_STRUCTURED_CONTENT_SUPPORTED = "structured_content" in getattr(
    types.CallToolResult, "model_fields", {}
)


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute one MCP tool and return an MCP tool result."""
    tool = next((t for t in TOOLS if t["name"] == name), None)
    if tool is None:
        return _error_result(f"Unknown tool: {name}")
    missing = [key for key in tool["required"] if arguments.get(key) is None]
    if missing:
        return _error_result(f"Missing required arguments: {', '.join(missing)}")

    from shuhpc.cli import app  # lazy import to avoid a circular dependency between mcp and cli

    try:
        with _INVOKE_LOCK:
            result = CliRunner().invoke(app, _build_argv(tool, arguments))
    except Exception as exc:  # noqa: BLE001 - return any exception as an MCP error result
        return _error_result(f"{type(exc).__name__}: {exc}")

    stdout, stderr = result.stdout or "", result.stderr or ""
    failed = result.exception is not None or result.exit_code != 0
    result_payload: dict[str, Any] = {"content": []}

    if failed:
        # Do not drop the error envelope on stderr just because an ack or
        # progress line was already written to stdout.
        parts = [part for part in (stdout, stderr) if part]
        exception = result.exception
        if exception is not None:
            exc_text = f"{type(exception).__name__}: {exception}"
            if exc_text not in "\n".join(parts):
                parts.append(exc_text)
        text = "\n".join(parts) or "(no output)"
        result_payload["isError"] = True
        structured = _first_json(stderr, stdout)
    else:
        # Successful results stay clean: stdout is the formal result, stderr
        # is only a fallback for commands that print their result there.
        text = stdout or stderr
        structured = _first_json(stdout, stderr)

    result_payload["content"] = [{"type": "text", "text": text}]
    if structured is not None:
        result_payload["structuredContent"] = structured
    return result_payload


def _error_result(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


# --------------------------------------------------------------------------- #
# Official MCP SDK wiring (no hand-written JSON-RPC)
# --------------------------------------------------------------------------- #
async def _on_list_tools(context: Any, params: Any) -> types.ListToolsResult:
    def tool_annotations(tool: dict[str, Any]) -> types.ToolAnnotations:
        hints = _annotations(tool)
        return types.ToolAnnotations(
            read_only_hint=hints["readOnlyHint"],
            destructive_hint=hints["destructiveHint"],
            idempotent_hint=hints["idempotentHint"],
        )

    return types.ListToolsResult(
        tools=[
            types.Tool(
                name=t["name"],
                description=t["description"],
                input_schema=_schema_for(t),
                annotations=tool_annotations(t),
            )
            for t in TOOLS
        ]
    )


async def _on_call_tool(context: Any, params: Any) -> types.CallToolResult:
    arguments = dict(params.arguments or {})
    result = await anyio.to_thread.run_sync(call_tool, params.name, arguments)
    content = result.get("content") or [{"type": "text", "text": ""}]
    text = content[0].get("text", "") if isinstance(content[0], dict) else str(content[0])
    kwargs: dict[str, Any] = {
        "content": [types.TextContent(type="text", text=str(text))],
        "is_error": bool(result.get("isError")),
    }
    structured = result.get("structuredContent")
    if _STRUCTURED_CONTENT_SUPPORTED and structured is not None:
        kwargs["structured_content"] = structured
    # On SDKs without structured_content, only the text block is returned.
    return types.CallToolResult(**kwargs)


server = Server(
    "shuhpc", version=__version__, on_list_tools=_on_list_tools, on_call_tool=_on_call_tool
)


def serve() -> None:
    """Run the official MCP server over stdio transport."""

    async def _main() -> None:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    anyio.run(_main)
