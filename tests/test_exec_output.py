"""The exec --json result envelope: no command echo by default, recoverable with --with-command."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from shuhpc import cli, terminal

runner = CliRunner()


def _fake_run(monkeypatch, rc=0, stdout="ok\n", stderr=""):
    monkeypatch.setattr(cli, "_client", lambda *a, **k: object())
    monkeypatch.setattr(
        terminal,
        "run_capture",
        lambda *a, **k: (rc, terminal.trim_shell_noise(stdout), stderr),
    )


def test_exec_json_does_not_echo_command_or_container_id_by_default(monkeypatch):
    _fake_run(monkeypatch)
    result = runner.invoke(cli.app, ["exec", "--id", "48075", "--command", "ninja -C build -j 16"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output.strip())
    assert data == {"ok": True, "exit_code": 0, "stdout": "ok", "stderr": ""}


def test_exec_json_with_command_recovers_full_envelope(monkeypatch):
    _fake_run(monkeypatch)
    result = runner.invoke(
        cli.app,
        [
            "exec",
            "--id",
            "48075",
            "--command",
            "ninja",
            "--with-command",
        ],
    )
    data = json.loads(result.output.strip())
    assert data["command"] == "ninja"
    assert data["notebook_id"] == 48075


def test_exec_json_without_command_emits_envelope(monkeypatch):
    monkeypatch.setattr(cli, "_client", lambda *a, **k: object())
    result = runner.invoke(cli.app, ["exec", "--id", "48075", "--json"])
    assert result.exit_code == 1, result.output
    assert result.stdout.strip() == ""
    envelope = json.loads(result.stderr)
    assert envelope["error"]["type"] == "ShuhpcError"
    assert "--command" in envelope["error"]["message"]


def test_global_query_selects_only_stdout(monkeypatch):
    _fake_run(monkeypatch, stdout="hello\n")
    result = runner.invoke(
        cli.app,
        ["--query", "stdout", "exec", "--id", "48075", "--command", "echo hello"],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output.strip()) == "hello"
