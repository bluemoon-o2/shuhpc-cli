"""Container output cleanup and native-child invocation safety."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from shuhpc import terminal
from shuhpc.errors import APIError
from shuhpc.terminal import _is_job_notice, trim_shell_noise


class FakeClient:
    base = "https://hpc5000.shu.edu.cn"
    token = "super-secret-token"

    def resolve_container(self, notebook_id, pod_name=None, container_name=None):
        return (
            "shu-ai",
            pod_name or "pod-0",
            container_name or "ctr-0",
            f"container {notebook_id}",
        )


def test_recognizes_job_notices():
    assert _is_job_notice("[1] 15632")
    assert _is_job_notice("[1]+ Done ninja")
    assert not _is_job_notice("[1,2] matrix")
    assert not _is_job_notice("error[1] occurred")


def test_removes_leading_blank_lines_and_job_notices():
    raw = "\n\n[1] 15632\nbuild ok\n[1]+ Done ninja\n\n"
    assert trim_shell_noise(raw) == "build ok"


def test_keeps_square_brackets_in_command_output():
    raw = "\n[1,2] matrix\n"
    assert trim_shell_noise(raw) == "[1,2] matrix"


def test_wall_timeout_never_shorter_than_command_timeout():
    assert terminal._wall_timeout(5) == terminal.CHILD_WALL_TIMEOUT
    assert terminal._wall_timeout(1000) >= 1000


def test_run_command_child_stderr_goes_to_stderr_not_stdout(monkeypatch, capsys):
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(returncode=0, stdout='{"ok": true}\n', stderr="DEBUG handshake\n")

    monkeypatch.setattr(terminal.subprocess, "run", fake_run)
    monkeypatch.setattr(terminal.logs, "debug", lambda *a, **k: None)
    monkeypatch.setattr(terminal.logs, "log", lambda *a, **k: None)

    rc, out = terminal.run_command(FakeClient(), 42, "ls", timeout=5)

    assert rc == 0
    assert out == '{"ok": true}'
    assert seen["timeout"] >= terminal.CHILD_WALL_TIMEOUT
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "DEBUG handshake" in captured.err


def test_run_command_redacts_secrets_from_child_stderr(monkeypatch, capsys):
    def fake_run(argv, **kwargs):
        return SimpleNamespace(returncode=0, stdout="", stderr="token=super-secret-token\n")

    monkeypatch.setattr(terminal.subprocess, "run", fake_run)
    monkeypatch.setattr(terminal.logs, "debug", lambda *a, **k: None)
    monkeypatch.setattr(terminal.logs, "log", lambda *a, **k: None)

    terminal.run_command(FakeClient(), 42, "ls", timeout=5)

    captured = capsys.readouterr()
    assert "super-secret-token" not in captured.err
    assert "***" in captured.err


def test_run_command_timeout_raises_api_error(monkeypatch):
    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(terminal.subprocess, "run", fake_run)
    with pytest.raises(APIError, match="timed out"):
        terminal.run_command(FakeClient(), 42, "sleep 999", timeout=5)


def test_run_capture_timeout_raises_api_error(monkeypatch):
    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(terminal.subprocess, "run", fake_run)
    with pytest.raises(APIError, match="timed out"):
        terminal.run_capture(FakeClient(), 42, "sleep 999", timeout=5)


def test_run_capture_passes_wall_timeout_and_redacts_stderr(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(
            returncode=0, stdout="ok\n", stderr="token=super-secret-token debug\n"
        )

    monkeypatch.setattr(terminal.subprocess, "run", fake_run)
    monkeypatch.setattr(terminal.logs, "debug", lambda *a, **k: None)
    monkeypatch.setattr(terminal.logs, "log", lambda *a, **k: None)

    rc, out, err = terminal.run_capture(FakeClient(), 42, "ls", timeout=5)

    assert (rc, out) == (0, "ok")
    assert "super-secret-token" not in err
    assert seen["timeout"] >= terminal.CHILD_WALL_TIMEOUT
