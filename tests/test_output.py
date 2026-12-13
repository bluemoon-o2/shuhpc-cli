"""The output layer: --query projection and compact JSON."""

from __future__ import annotations

import json

import pytest

from shuhpc import output
from shuhpc.errors import ConfigError


@pytest.fixture(autouse=True)
def reset_output():
    output.configure(query=None, compact=False)
    yield
    output.configure(query=None, compact=False)


def test_query_projection_outputs_only_requested_fields(capsys):
    output.configure(query="id", compact=True)
    output.print_json({"id": 48075, "command": "x" * 500})
    text = capsys.readouterr().out.strip()
    assert json.loads(text) == 48075
    assert len(text) < 20, f"projection should not bring back the echoed command: {text}"


def test_query_supports_list_projection(capsys):
    output.configure(query="[].id", compact=True)
    output.print_json([{"id": 1, "junk": "x"}, {"id": 2, "junk": "y"}])
    assert json.loads(capsys.readouterr().out) == [1, 2]


def test_compact_is_single_line_without_indentation(capsys):
    output.configure(compact=True)
    output.print_json({"a": 1, "b": [2, 3]})
    text = capsys.readouterr().out.strip()
    assert text == '{"a":1,"b":[2,3]}'


def test_pretty_indents_by_default(capsys):
    output.configure(compact=False)
    output.print_json({"a": 1})
    assert "\n" in capsys.readouterr().out


def test_square_brackets_are_not_treated_as_rich_markup(capsys):
    output.configure(compact=True)
    output.print_json({"text": "[1] 15632"})
    assert "[1] 15632" in capsys.readouterr().out


def test_print_compact_supports_query(capsys):
    output.configure(query="id")
    output.print_compact([{"id": 1, "junk": "x"}, {"id": 2, "junk": "y"}])
    lines = capsys.readouterr().out.strip().splitlines()
    assert [json.loads(line) for line in lines] == [1, 2]


def test_error_envelope_is_unaffected_by_query(capsys):
    output.configure(query="stdout", compact=True)
    output.print_json_raw({"ok": False, "error": "boom"})
    assert json.loads(capsys.readouterr().out)["error"] == "boom"


def test_invalid_query_raises():
    output.configure(query="[", compact=True)
    with pytest.raises(ConfigError):
        output.print_json({"a": 1})
