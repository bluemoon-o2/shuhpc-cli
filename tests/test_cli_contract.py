"""CLI output contract: stdout carries only results, stderr carries messages, dry-run has no side
effects, and errors can be parsed by machines."""

from __future__ import annotations

import json
from types import SimpleNamespace

from typer.testing import CliRunner

from shuhpc import cli
from shuhpc.errors import APIError, AuthError

runner = CliRunner()


def test_dry_run_does_not_call_platform_and_prints_plan() -> None:
    called: list[object] = []
    # Change the module attribute directly and restore it at the end
    original = cli._client
    cli._client = lambda *a, **k: called.append(1)  # type: ignore[assignment]
    try:
        result = runner.invoke(cli.app, ["--dry-run", "gpu", "delete", "42502"])
    finally:
        cli._client = original  # type: ignore[assignment]
    assert result.exit_code == 0, result.output
    assert called == [], "dry-run must never create an object or call the platform"
    plan = json.loads(result.stdout)
    assert plan["dry_run"] is True
    assert plan["action"] == "gpu.delete"
    assert plan["target"] == "42502"


def test_dry_run_gpu_create_with_parsed_result_and_stdout_still_pure_json() -> None:
    template = SimpleNamespace(id=9, name="A100-1", enabled=True)
    volume = SimpleNamespace(id=1, name="v", storage=100, pods=[])
    fake = SimpleNamespace(
        list_templates=lambda gpu_model: [template],
        pick_volume=lambda ids: [1],
        find_volume=lambda vid: volume,
    )
    original = cli._client
    cli._client = lambda *a, **k: fake  # type: ignore[assignment]
    try:
        result = runner.invoke(
            cli.app,
            ["--dry-run", "gpu", "create", "-n", "demo", "--gpu-model", "A100"],
        )
    finally:
        cli._client = original  # type: ignore[assignment]
    assert result.exit_code == 0, result.output
    plan = json.loads(result.stdout)
    assert plan["template_id"] == 9
    assert plan["volumes"] == [1]
    assert "Auto-selected template" in result.stderr, "progress info must go to stderr"


def test_under_machine_mode_error_is_structured_envelope_in_stderr() -> None:
    def fail(*a: object, **k: object) -> None:
        raise AuthError("Not logged in")

    original = cli._client
    cli._client = fail  # type: ignore[assignment]
    try:
        result = runner.invoke(cli.app, ["whoami"])
    finally:
        cli._client = original  # type: ignore[assignment]
    assert result.exit_code == 2
    assert result.stdout.strip() == "", "errors must not pollute stdout"
    envelope = json.loads(result.stderr)
    assert envelope["ok"] is False
    assert envelope["error"]["type"] == "AuthError"
    assert envelope["error"]["exit_code"] == 2


def test_usage_errors_and_auth_errors_have_distinct_exit_codes() -> None:
    result = runner.invoke(cli.app, ["--no-such-option"])
    assert result.exit_code == 64, result.output
    assert result.stdout.strip() == ""
    envelope = json.loads(result.stderr)
    assert envelope["ok"] is False
    assert envelope["error"]["exit_code"] == 64
    assert "No such option" in envelope["error"]["message"]


def test_gpu_create_wait_applies_in_json_mode(monkeypatch) -> None:
    template = SimpleNamespace(id=9, name="A100-1", enabled=True)
    volume = SimpleNamespace(id=1, name="v", storage=100, pods=[])
    fake = SimpleNamespace(
        list_templates=lambda gpu_model: [template],
        pick_volume=lambda ids: [1],
        find_volume=lambda vid: volume,
        create_notebook=lambda *a: {"ok": True},
    )
    monkeypatch.setattr(cli, "_client", lambda *a, **k: fake)
    waited: list[str] = []

    def fake_wait(client: object, name: str) -> int:
        waited.append(name)
        return 48075

    monkeypatch.setattr(cli, "_await_running", fake_wait)
    result = runner.invoke(
        cli.app, ["gpu", "create", "-n", "demo", "--gpu-model", "A100", "--wait"]
    )
    assert result.exit_code == 0, result.output
    assert waited == ["demo"]
    data = json.loads(result.stdout)
    assert data["notebook_id"] == 48075
    assert data["ready"] is True


def test_query_applies_to_table_mode(monkeypatch) -> None:
    info = SimpleNamespace(
        name="Zhang San",
        userId="123",
        roles=["student"],
        model_dump=lambda **_: {"name": "Zhang San", "userId": "123", "roles": ["student"]},
    )
    monkeypatch.setattr(cli, "_client", lambda *a, **k: SimpleNamespace(get_user_info=lambda: info))
    result = runner.invoke(cli.app, ["--output", "table", "--query", "name", "whoami"])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "Zhang San"


def test_query_applies_to_dry_run_and_ack(monkeypatch) -> None:
    monkeypatch.setattr(cli.config, "clear_config", lambda *a, **k: None)
    dry = runner.invoke(cli.app, ["--dry-run", "--query", "action", "gpu", "delete", "42502"])
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.stdout) == "gpu.delete"

    done = runner.invoke(cli.app, ["--query", "action", "logout"])
    assert done.exit_code == 0, done.output
    assert json.loads(done.stdout) == "logout"


def test_main_callback_config_error_is_structured() -> None:
    result = runner.invoke(cli.app, ["--output", "bogus", "whoami"])
    assert result.exit_code == 5, result.output
    assert result.stdout.strip() == ""
    envelope = json.loads(result.stderr)
    assert envelope["error"]["type"] == "ConfigError"
    assert envelope["error"]["exit_code"] == 5


def test_confirmation_refusal_emits_envelope(monkeypatch) -> None:
    def fail_client(*a: object, **k: object) -> None:
        raise AssertionError("platform must not be called without confirmation")

    monkeypatch.setattr(cli, "_client", fail_client)
    result = runner.invoke(cli.app, ["gpu", "delete", "42502"])
    assert result.exit_code == 7, result.output
    envelope = json.loads(result.stderr.strip().splitlines()[-1])
    assert envelope["error"]["type"] == "ConfirmationRefusedError"
    assert envelope["error"]["exit_code"] == 7


def test_api_error_status_code_in_envelope(monkeypatch) -> None:
    def fail(*a: object, **k: object) -> None:
        raise APIError("bad request", status_code=503)

    monkeypatch.setattr(cli, "_client", fail)
    result = runner.invoke(cli.app, ["whoami"])
    assert result.exit_code == 1, result.output
    envelope = json.loads(result.stderr)
    assert envelope["error"]["status_code"] == 503


def test_token_show_default_prints_raw_token(monkeypatch) -> None:
    monkeypatch.setattr(cli.config, "get_token", lambda profile=None: "tok-123")
    result = runner.invoke(cli.app, ["token", "show"])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "tok-123"
    assert result.stderr == ""


def test_token_show_shell_and_json(monkeypatch) -> None:
    monkeypatch.setattr(cli.config, "get_token", lambda profile=None: "a'b")
    shell = runner.invoke(cli.app, ["token", "show", "--shell"])
    assert shell.exit_code == 0, shell.output
    assert shell.stdout.strip() == "export SHUHPC_TOKEN='a'\\''b'"
    machine = runner.invoke(cli.app, ["token", "show", "--json"])
    assert machine.exit_code == 0, machine.output
    assert json.loads(machine.stdout) == {"token": "a'b"}


def test_token_show_without_token_emits_envelope(monkeypatch) -> None:
    monkeypatch.setattr(cli.config, "get_token", lambda profile=None: None)
    result = runner.invoke(cli.app, ["token", "show"])
    assert result.exit_code == 2, result.output
    assert result.stdout.strip() == ""
    envelope = json.loads(result.stderr)
    assert envelope["error"]["type"] == "AuthError"


def test_token_bypasses_query_and_is_not_logged(monkeypatch, tmp_path) -> None:
    token = "secret-token-xyz"
    monkeypatch.setattr(cli.config, "get_token", lambda profile=None: token)
    run_log = tmp_path / "run.log"
    audit_log = tmp_path / "audit.jsonl"
    monkeypatch.setattr(cli.logs, "RUN_LOG", run_log)
    monkeypatch.setattr(cli.logs, "AUDIT_LOG", audit_log)

    loggers = [cli.logs.logging.getLogger(n) for n in ("shuhpc", "shuhpc.audit")]
    saved = {logger: list(logger.handlers) for logger in loggers}
    for logger in loggers:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
    try:
        monkeypatch.setattr(cli.logs, "_installed", False)
        result = runner.invoke(cli.app, ["--query", "nope", "token", "show", "--json"])
    finally:
        for logger in loggers:
            for handler in list(logger.handlers):
                logger.removeHandler(handler)
            for handler in saved[logger]:
                logger.addHandler(handler)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"token": token}
    assert token not in result.stderr
    for path in (run_log, audit_log):
        if path.exists():
            assert token not in path.read_text(encoding="utf-8", errors="replace")


def test_mcp_list_accepts_local_json_option_as_documented() -> None:
    """The documented `shuhpc mcp list --json` must work, not just the global form."""
    result = runner.invoke(cli.app, ["mcp", "list", "--json"])
    assert result.exit_code == 0, result.output
    tools = json.loads(result.stdout)
    assert isinstance(tools, list) and tools
    assert all("inputSchema" in tool and "annotations" in tool for tool in tools)


def test_plugins_list_accepts_local_json_option() -> None:
    result = runner.invoke(cli.app, ["plugins", "list", "--json"])
    assert result.exit_code == 0, result.output
    status = json.loads(result.stdout)
    assert set(status) == {"group", "available", "loaded", "failed"}
