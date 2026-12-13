"""MCP tool registration, argv mapping, and result handling (no real platform calls)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from mcp import types

from shuhpc import mcp


def _fake_invoke(monkeypatch, **result_kwargs):
    """Replace CliRunner.invoke with a controllable in-process result."""
    defaults = {
        "stdout": "",
        "stderr": "",
        "exit_code": 0,
        "exception": None,
    }
    defaults.update(result_kwargs)
    monkeypatch.setattr(
        mcp.CliRunner, "invoke", lambda self, app, args: SimpleNamespace(**defaults)
    )


def test_tool_listing_includes_json_schema() -> None:
    tools = {t["name"]: t for t in mcp.list_tools()}
    assert len(tools) >= 20
    assert "gpu_create" in tools
    schema = tools["gpu_create"]["inputSchema"]
    assert schema["required"] == ["name", "gpu_model"]
    assert schema["properties"]["dry_run"]["type"] == "boolean"


def test_all_tools_advertise_global_parameters() -> None:
    for tool in mcp.list_tools():
        props = tool["inputSchema"]["properties"]
        assert {"query", "output", "profile", "compact"} <= set(props)
        assert props["output"]["enum"] == ["json", "table", "text", "yaml"]
    # Globals are optional: they must not change the required list.
    schema = next(t for t in mcp.list_tools() if t["name"] == "gpu_create")["inputSchema"]
    assert schema["required"] == ["name", "gpu_model"]


def test_global_options_must_precede_subcommands() -> None:
    tool = next(t for t in mcp.TOOLS if t["name"] == "gpu_delete")
    argv = mcp._build_argv(tool, {"notebook_id": 42, "yes": True, "dry_run": True})
    assert argv == ["--dry-run", "gpu", "delete", "42", "--yes"]


def test_shared_global_parameters_are_mapped_into_argv() -> None:
    tool = next(t for t in mcp.TOOLS if t["name"] == "gpu_detail")
    argv = mcp._build_argv(
        tool,
        {
            "notebook_id": 7,
            "query": "id",
            "output": "yaml",
            "profile": "dev",
            "compact": True,
        },
    )
    assert argv == [
        "--query",
        "id",
        "--output",
        "yaml",
        "--profile",
        "dev",
        "--compact",
        "gpu",
        "detail",
        "7",
    ]


def test_compact_false_maps_to_pretty_and_integral_float_timeout_to_int() -> None:
    tool = next(t for t in mcp.TOOLS if t["name"] == "login")
    argv = mcp._build_argv(tool, {"timeout": 60.0, "no_browser": True, "compact": False})
    assert argv == ["--pretty", "login", "--timeout", "60", "--no-browser"]


def test_absent_global_parameters_change_nothing() -> None:
    tool = next(t for t in mcp.TOOLS if t["name"] == "env")
    assert mcp._build_argv(tool, {}) == ["env"]


def test_array_positional_arguments_are_expanded() -> None:
    tool = next(t for t in mcp.TOOLS if t["name"] == "job_cancel")
    argv = mcp._build_argv(tool, {"job_ids": ["a", "b"], "yes": True})
    assert argv == ["job", "cancel", "a", "b", "--yes"]


def test_schema_constraints_are_added_without_rejecting_valid_inputs() -> None:
    tools = {t["name"]: t for t in mcp.list_tools()}
    assert tools["job_list"]["inputSchema"]["properties"]["limit"]["minimum"] == 1
    assert tools["gpu_port_add"]["inputSchema"]["properties"]["port"]["maximum"] == 65535
    assert tools["config_set"]["inputSchema"]["properties"]["key"]["enum"] == ["output"]
    assert tools["config_set"]["inputSchema"]["properties"]["value"]["enum"] == [
        "json",
        "table",
        "text",
        "yaml",
    ]
    # The CLI clamps days to >= 7, so smaller values are still valid inputs.
    assert "minimum" not in tools["usage"]["inputSchema"]["properties"]["days"]


def test_new_tools_are_listed() -> None:
    names = {t["name"] for t in mcp.list_tools()}
    assert {"login", "logout", "log", "profile_use", "config_set", "gpu_show"} <= names
    assert "volume_mount" not in names
    assert "prompt" not in names
    assert "mcp_serve" not in names


def test_annotations_present_and_accurate() -> None:
    tools = {t["name"]: t for t in mcp.list_tools()}
    for tool in tools.values():
        ann = tool["annotations"]
        assert set(ann) == {"readOnlyHint", "destructiveHint", "idempotentHint"}
        assert all(isinstance(value, bool) for value in ann.values())

    assert tools["whoami"]["annotations"]["readOnlyHint"] is True
    assert tools["log"]["annotations"]["readOnlyHint"] is True
    destructive = {"gpu_delete", "job_cancel", "job_suspend", "volume_umount", "file_upload"}
    for name in destructive:
        assert tools[name]["annotations"]["destructiveHint"] is True
        assert tools[name]["annotations"]["readOnlyHint"] is False
    assert tools["login"]["annotations"]["readOnlyHint"] is False


def test_sdk_list_tools_uses_tool_annotations() -> None:
    result = asyncio.run(mcp._on_list_tools(None, None))
    by_name = {tool.name: tool for tool in result.tools}
    assert by_name["whoami"].annotations is not None
    assert by_name["whoami"].annotations.read_only_hint is True
    assert by_name["gpu_delete"].annotations is not None
    assert by_name["gpu_delete"].annotations.destructive_hint is True
    dumped = by_name["gpu_delete"].annotations.model_dump(by_alias=True, exclude_none=True)
    assert dumped == {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False}


def test_unknown_tool_returns_error_result() -> None:
    result = mcp.call_tool("no_such_tool", {})
    assert result["isError"] is True
    assert "Unknown tool" in result["content"][0]["text"]


def test_missing_required_argument_returns_error_result() -> None:
    result = mcp.call_tool("gpu_create", {"name": "x"})
    assert result["isError"] is True
    assert "gpu_model" in result["content"][0]["text"]


def test_error_envelope_preserved_when_stdout_has_content(monkeypatch) -> None:
    envelope = {"ok": False, "error": {"type": "APIError", "message": "boom", "exit_code": 1}}
    _fake_invoke(
        monkeypatch,
        stdout='{"ok":true,"action":"gpu.delete"}\n',
        stderr=json.dumps(envelope, separators=(",", ":")) + "\n",
        exit_code=1,
        exception=SystemExit(1),
    )
    result = mcp.call_tool("gpu_delete", {"notebook_id": 1})
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert "gpu.delete" in text  # stdout content was not dropped
    assert "APIError" in text and "boom" in text  # stderr envelope survived
    assert result["structuredContent"] == envelope  # structured error is exposed too


def test_successful_result_is_clean_and_structured(monkeypatch) -> None:
    payload = {"ok": True, "id": 3}
    _fake_invoke(monkeypatch, stdout=json.dumps(payload) + "\n", stderr="progress...\n")
    result = mcp.call_tool("env", {})
    assert "isError" not in result
    assert result["content"][0]["text"].strip() == json.dumps(payload)
    assert "progress" not in result["content"][0]["text"]
    assert result["structuredContent"] == payload


def test_invocation_is_protected_by_lock(monkeypatch) -> None:
    observed: list[bool] = []

    def invoke(self, app, args):
        observed.append(mcp._INVOKE_LOCK.locked())
        return SimpleNamespace(stdout="{}", stderr="", exit_code=0, exception=None)

    monkeypatch.setattr(mcp.CliRunner, "invoke", invoke)
    mcp.call_tool("env", {})
    assert observed == [True]
    assert not mcp._INVOKE_LOCK.locked()


def test_sdk_call_tool_exposes_structured_content(monkeypatch) -> None:
    payload = {"ok": True, "value": 42}
    _fake_invoke(monkeypatch, stdout=json.dumps(payload))
    params = SimpleNamespace(name="env", arguments={})
    result = asyncio.run(mcp._on_call_tool(None, params))
    assert isinstance(result, types.CallToolResult)
    assert result.is_error is False
    assert result.structured_content == payload
