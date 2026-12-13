"""Tests for the interactive view launcher.

Interaction itself (keyboard, mouse, rendering) lives on the Rust side in ``mount/src/tui``;
what is tested here is "the Python half handed to Rust": locating the binary, assembling the
refresh command, and falling back to static output on failure.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from shuhpc import tui
from shuhpc.usage import build_report

QUOTA = {
    "timeQuotaFormat": "100\u6838\u5c0f\u65f6",
    "usedTimeFormat": "25\u6838\u5c0f\u65f6",
    "unUsedTimeFormat": "75\u6838\u5c0f\u65f6",
}


@pytest.fixture
def report():
    return build_report(QUOTA, [], [], days=30)


def test_refresh_command_fetches_data_in_one_python_call(report) -> None:
    argv = tui.refresh_argv()
    assert argv[1:4] == ["-m", "shuhpc", "usage"]
    assert "--json" in argv
    # The interactive view fetches everything at once; the Rust side just slices the range
    assert argv[-2:] == ["--days", str(tui.MAX_DAYS)]


def tmp_script(monkeypatch, name: str, body: str) -> Path:
    p = Path("/tmp") / f"shuhpc-test-{name}"
    p.write_text(body, encoding="utf-8")
    p.chmod(0o755)
    return p


def test_report_json_fields_match_rust_model() -> None:
    """Rust deserializes this JSON (mount/src/tui/model.rs); changing a field name should turn
    this test red."""
    nb = SimpleNamespace(
        id=42502,
        showName="22",
        status="Running",
        createTime="2026-09-22T16:11:01+08:00",
        updateTime=None,
        lastDeductionTime=None,
        expenditure=123.6 * 3600,
        sysPodTemplates=SimpleNamespace(gpuModel="4090", pricing=0.4375, gpu=1),
    )
    tpl = SimpleNamespace(gpuModel="4090", pricing=0.4375, gpu=1)
    payload = build_report(QUOTA, [nb], [tpl], days=7).to_dict()

    assert payload["quota"]["total_core_hours"] == 100.0
    assert "burn_rate_core_hours_per_day" in payload
    assert {"date", "core_hours"} == set(payload["daily"][0])
    assert {
        "gpu_model",
        "core_hours_per_real_hour",
        "yuan_per_real_hour",
        "real_hours_left",
        "days_left",
    } <= set(payload["by_model"][0])
    assert {
        "id",
        "name",
        "gpu_model",
        "weighted_card_hours",
        "real_hours",
        "yuan",
        "running",
    } <= set(payload["containers"][0])
    assert payload["containers"][0]["running"] is True


def test_missing_binary_raises_instead_of_failing_silently(report, monkeypatch) -> None:
    monkeypatch.delenv("SHUHPC_TUI_BIN", raising=False)
    monkeypatch.setattr(tui, "BUNDLED_BIN", Path("/nonexistent/shuhpc-tui"))
    with pytest.raises(tui.TuiUnavailable):
        tui.tui_bin(build=False)
    assert tui.is_interactive_available() is False


def test_env_var_takes_precedence(monkeypatch, tmp_path: Path) -> None:
    fake = tmp_path / "shuhpc-tui"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("SHUHPC_TUI_BIN", str(fake))
    assert tui.tui_bin(build=False) == str(fake)


def test_exit_code_is_passed_through(monkeypatch, report) -> None:
    """Rust's exit code is passed through; only 'terminal could not start' (4) becomes
    unavailable."""
    monkeypatch.setenv("SHUHPC_TUI_BIN", "/bin/false")
    assert tui.serve(report) == 1, "non-zero codes pass through; Rust prints the reason itself"

    fake = tmp_script(monkeypatch, "shuhpc-tui", "#!/bin/sh\nexit 4\n")
    monkeypatch.setenv("SHUHPC_TUI_BIN", str(fake))
    with pytest.raises(tui.TuiUnavailable, match="terminal"):
        tui.serve(report)


def test_no_interactive_mode_without_tty(tmp_path: Path) -> None:
    """If stdout is not a TTY (pipe / CI), we should not enter interactive mode, or logs fill
    up with escape sequences."""
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        assert tui.is_interactive_available() in (True, False)
    # pytest captures stdout, so it is not a real TTY
    assert tui.is_interactive_available() is False
