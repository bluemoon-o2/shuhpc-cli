"""Multiple output formats, the plugin listing, and non-interactive auto-prompt behavior."""

from __future__ import annotations

import json
from types import SimpleNamespace

import yaml
from typer.testing import CliRunner

from shuhpc import cli

runner = CliRunner()
INFO = SimpleNamespace(
    name="Zhang San",
    userId="123",
    roles=["student"],
    model_dump=lambda **_: {
        "name": "Zhang San",
        "userId": "123",
        "roles": ["student"],
        "yuanxi": "School of Computer Engineering and Science",
        "ptype": "student",
    },
)


def _fake(monkeypatch) -> None:
    monkeypatch.setattr(cli, "_client", lambda *a, **k: SimpleNamespace(get_user_info=lambda: INFO))


def test_output_json(monkeypatch) -> None:
    _fake(monkeypatch)
    result = runner.invoke(cli.app, ["--output", "json", "whoami"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["userId"] == "123"


def test_default_output_is_json(monkeypatch) -> None:
    _fake(monkeypatch)
    result = runner.invoke(cli.app, ["whoami"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["userId"] == "123"


def test_env_var_changes_default_format(monkeypatch) -> None:
    _fake(monkeypatch)
    monkeypatch.setenv("SHUHPC_OUTPUT", "table")
    result = runner.invoke(cli.app, ["whoami"])
    assert result.exit_code == 0, result.output
    assert "Zhang San" in result.stdout


def test_whoami_defaults_to_identity_fields_only_with_full_for_the_rest(monkeypatch) -> None:
    _fake(monkeypatch)
    compact = json.loads(runner.invoke(cli.app, ["whoami"]).stdout)
    assert set(compact) == {"userId", "name", "roles"}
    full = json.loads(runner.invoke(cli.app, ["whoami", "--full"]).stdout)
    assert full["yuanxi"] == "School of Computer Engineering and Science"


def test_output_yaml(monkeypatch) -> None:
    _fake(monkeypatch)
    result = runner.invoke(cli.app, ["--output", "yaml", "whoami"])
    assert result.exit_code == 0, result.output
    assert yaml.safe_load(result.stdout)["userId"] == "123"


def test_output_text(monkeypatch) -> None:
    _fake(monkeypatch)
    result = runner.invoke(cli.app, ["--output", "text", "whoami"])
    assert result.exit_code == 0, result.output
    assert "userId: 123" in result.stdout


def test_output_table(monkeypatch) -> None:
    _fake(monkeypatch)
    result = runner.invoke(cli.app, ["--output", "table", "whoami"])
    assert result.exit_code == 0, result.output
    assert "Zhang San" in result.stdout


def test_local_json_overrides_global_output(monkeypatch) -> None:
    _fake(monkeypatch)
    result = runner.invoke(cli.app, ["--output", "yaml", "whoami", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["userId"] == "123"


def test_brief_honors_output_format(monkeypatch) -> None:
    nb = SimpleNamespace(
        id=1, status="Running", showName="demo", pods=[SimpleNamespace(podName="pod-1")]
    )
    monkeypatch.setattr(
        cli,
        "_client",
        lambda *a, **k: SimpleNamespace(list_notebooks=lambda **k: [nb]),
    )

    ndjson = runner.invoke(cli.app, ["gpu", "list", "--brief"])
    assert ndjson.exit_code == 0, ndjson.output
    lines = ndjson.stdout.strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["id"] == 1

    table = runner.invoke(cli.app, ["--output", "table", "gpu", "list", "--brief"])
    assert table.exit_code == 0, table.output
    assert "demo" in table.stdout
    assert "id" in table.stdout

    machine = runner.invoke(cli.app, ["--output", "yaml", "gpu", "list", "--brief"])
    assert machine.exit_code == 0, machine.output
    assert yaml.safe_load(machine.stdout)[0]["id"] == 1


def test_templates_brief_honors_output(monkeypatch) -> None:
    tpl = SimpleNamespace(
        id=7, name="A100", gpuModel="A100", gpu=1, cpu=8, memory="32Gi", pricing={}
    )
    monkeypatch.setattr(
        cli, "_client", lambda *a, **k: SimpleNamespace(list_templates=lambda **k: [tpl])
    )
    result = runner.invoke(cli.app, ["--output", "table", "gpu", "templates", "--brief"])
    assert result.exit_code == 0, result.output
    assert "A100" in result.stdout


def test_plugins_list() -> None:
    result = runner.invoke(cli.app, ["plugins", "list"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["group"] == "shuhpc.plugins"
    assert isinstance(data["available"], list)


def test_prompt_refuses_in_non_interactive_mode() -> None:
    result = runner.invoke(cli.app, ["prompt"])
    assert result.exit_code == 1
    assert "interactive terminal" in result.stderr
