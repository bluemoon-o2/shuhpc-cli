import json

import pytest

from shuhpc import logs


def last_json(path):
    """Return the last audit record: the prefix is logging format, with JSON at the end."""
    line = path.read_text(encoding="utf-8").strip().splitlines()[-1]
    return line[line.index("{") :]


def test_redact_jwt():
    jwt = "eyJhbGciOiJIUzUxMiJ9.eyJqdGkiOiIxIn0.abcdefghijklmnop"
    out = logs.redact(f"url wss://host/webshell/{jwt} done")
    assert jwt not in out
    assert "***" in out


def test_redact_token_assignment():
    assert "abc123" not in logs.redact("token=abc123")
    assert "hunter2" not in logs.redact("password: hunter2")
    assert "s3cret" not in logs.redact("Authorization: Bearer s3cret")


def test_redact_query_param():
    assert "zzz" not in logs.redact("https://host/pv/download?path=/a&token=zzz&x=1")


def test_redact_cli_token_flag():
    assert "abcdef" not in logs.redact("shuhpc-fuse --token abcdef --namespace shu-ai")


def test_redact_keeps_safe_text():
    text = "mount /home/bluemoon/mnt -> volume 4478 rc=0"
    assert logs.redact(text) == text


def test_audit_writes_jsonl(tmp_path, monkeypatch):
    log_file = tmp_path / "audit.jsonl"
    monkeypatch.setattr(logs, "AUDIT_LOG", log_file)
    logger = logs.get(logs._AUDIT_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logs._handler(log_file)
    logger.addHandler(handler)

    logs.audit("gpu.delete", target="42991", detail={"template_id": 231})

    record = json.loads(last_json(log_file))
    assert record["action"] == "gpu.delete"
    assert record["target"] == "42991"
    assert record["status"] == "ok"
    assert record["detail"] == {"template_id": 231}
    assert "ts" in record and "pid" in record


def test_audit_redacts_error(tmp_path, monkeypatch):
    log_file = tmp_path / "audit.jsonl"
    monkeypatch.setattr(logs, "AUDIT_LOG", log_file)
    logger = logs.get(logs._AUDIT_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    logger.addHandler(logs._handler(log_file))

    jwt = "eyJhbGciOiJIUzUxMiJ9.eyJqdGkiOiIxIn0.abcdefghijklmnop"
    logs.audit("login", status="error", error=f"token={jwt} is invalid")

    body = log_file.read_text(encoding="utf-8")
    assert jwt not in body
    assert json.loads(last_json(log_file))["status"] == "error"


def test_audit_operation_writes_ok_after_success(tmp_path, monkeypatch):
    log_file = tmp_path / "audit.jsonl"
    monkeypatch.setattr(logs, "AUDIT_LOG", log_file)
    logger = logs.get(logs._AUDIT_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    logger.addHandler(logs._handler(log_file))

    detail = {"port": 3333}
    with logs.audit_operation("gpu.port.add", target="42", detail=detail):
        detail["node_port"] = 11000

    record = json.loads(last_json(log_file))
    assert record["action"] == "gpu.port.add"
    assert record["status"] == "ok"
    assert record["detail"] == {"port": 3333, "node_port": 11000}


def test_audit_operation_failure_leaves_no_ok_record(tmp_path, monkeypatch):
    log_file = tmp_path / "audit.jsonl"
    monkeypatch.setattr(logs, "AUDIT_LOG", log_file)
    logger = logs.get(logs._AUDIT_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    logger.addHandler(logs._handler(log_file))

    with (
        pytest.raises(RuntimeError, match="boom"),
        logs.audit_operation("gpu.delete", target="42502"),
    ):
        raise RuntimeError("boom")

    body = log_file.read_text(encoding="utf-8")
    assert '"status": "ok"' not in body
    record = json.loads(last_json(log_file))
    assert record["status"] == "error"
    assert record["error"] == "RuntimeError"
    assert "boom" not in body  # only the exception type is recorded


def test_debug_flag_drives_stderr(tmp_path, monkeypatch):
    log_file = tmp_path / "run.log"
    monkeypatch.setattr(logs, "RUN_LOG", log_file)
    monkeypatch.setattr(logs, "_installed", False)
    monkeypatch.setattr(logs, "_debug", False)

    logs.install(debug=True)
    root = logs.logging.getLogger("shuhpc")
    assert any(isinstance(h, logs.logging.StreamHandler) for h in root.handlers)
    assert logs.debug_enabled() is True


def test_install_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(logs, "RUN_LOG", tmp_path / "run.log")
    monkeypatch.setattr(logs, "AUDIT_LOG", tmp_path / "audit.jsonl")
    monkeypatch.setattr(logs, "_installed", False)
    monkeypatch.setattr(logs, "_debug", False)

    logs.install()
    first = len(logs.logging.getLogger("shuhpc").handlers)
    logs.install()
    assert len(logs.logging.getLogger("shuhpc").handlers) == first


def test_run_log_records_command(tmp_path, monkeypatch):
    log_file = tmp_path / "run.log"
    monkeypatch.setattr(logs, "RUN_LOG", log_file)
    monkeypatch.setattr(logs, "AUDIT_LOG", tmp_path / "audit.jsonl")
    monkeypatch.setattr(logs, "_installed", False)
    monkeypatch.setattr(logs, "_debug", False)

    logs.install()
    logs.log("exec 42502: nvidia-smi")
    for handler in logs.logging.getLogger("shuhpc").handlers:
        handler.flush()

    assert "exec 42502: nvidia-smi" in log_file.read_text(encoding="utf-8")
