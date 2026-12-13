"""Persistent logs and operation auditing.

- run log: ~/.shuhpc/logs/shuhpc.log (rotating, 5MiB x 5)
- audit trail: ~/.shuhpc/logs/audit.jsonl (rotating, append-only, records command/target/result)
- all output passes through redaction; tokens / JWTs / passwords never hit the disk
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from shuhpc.config import HOME_DIR, load_config

LOG_DIR = HOME_DIR / "logs"
RUN_LOG = LOG_DIR / "shuhpc.log"
AUDIT_LOG = LOG_DIR / "audit.jsonl"

MAX_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 5

_ROOT_NAME = "shuhpc"
_AUDIT_NAME = "shuhpc.audit"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "***"),
    (re.compile(r"(?i)\b(bearer)\s+(\S+)"), r"\1 ***"),
    (
        re.compile(r"(?i)\b(token|password|passwd|pwd|authorization|secret)(\s*[=:]\s*)(\S+)"),
        r"\1\2***",
    ),
    (re.compile(r"(--token\s+)(\S+)"), r"\1***"),
    (re.compile(r"(?i)([?&](?:token|access_token|password)=)([^&\s]+)"), r"\1***"),
)

_installed = False
_debug = False


def redact(text: str) -> str:
    """Erase tokens / JWTs / passwords."""
    out = text
    for pattern, template in _PATTERNS:
        out = pattern.sub(template, out)
    return out


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(str(record.msg))
        if record.args:
            record.args = tuple(redact(str(a)) for a in record.args)
        return True


def _handler(path: Path) -> logging.Handler:
    handler = logging.handlers.RotatingFileHandler(
        path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s %(message)s"))
    handler.addFilter(RedactFilter())
    return handler


def install(debug: bool = False) -> None:
    """Wire up file logging and stderr. Repeated calls take effect only once."""
    global _installed, _debug
    _debug = debug or _debug
    if _installed:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger(_ROOT_NAME)
    root.setLevel(logging.DEBUG)
    root.propagate = False
    root.addHandler(_handler(RUN_LOG))

    audit = logging.getLogger(_AUDIT_NAME)
    audit.setLevel(logging.INFO)
    audit.propagate = False
    audit.addHandler(_handler(AUDIT_LOG))

    _installed = True
    _sync_stderr()


def _sync_stderr() -> None:
    root = logging.getLogger(_ROOT_NAME)
    have_stderr = any(isinstance(h, logging.StreamHandler) for h in root.handlers)
    if _debug and not have_stderr:
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
        stream.addFilter(RedactFilter())
        root.addHandler(stream)
        root.setLevel(logging.DEBUG)


def debug_enabled() -> bool:
    return _debug


def get(name: str = _ROOT_NAME) -> logging.Logger:
    install()
    return logging.getLogger(name)


def log(message: str, level: int = logging.INFO, name: str = _ROOT_NAME) -> None:
    get(name).log(level, message)


def debug(message: str, name: str = _ROOT_NAME) -> None:
    get(name).log(logging.DEBUG, message)


def _actor() -> dict[str, Any]:
    cfg = load_config()
    return {"username": cfg.get("username"), "source": cfg.get("auth_type")}


def audit(
    action: str,
    *,
    target: str | None = None,
    detail: dict[str, Any] | None = None,
    status: str = "ok",
    error: str | None = None,
) -> None:
    """Write one audit record (JSON Lines, append-only)."""
    record: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "action": action,
        "status": status,
        "pid": os.getpid(),
        **_actor(),
    }
    if target:
        record["target"] = target
    if detail:
        record["detail"] = detail
    if error:
        record["error"] = error
    get(_AUDIT_NAME).info(json.dumps(record, ensure_ascii=False, sort_keys=True))


@contextmanager
def audit_operation(
    action: str,
    *,
    target: str | None = None,
    detail: dict[str, Any] | None = None,
) -> Iterator[None]:
    """Audit a mutating operation without claiming success prematurely.

    The ``ok`` record is written only after the guarded block returns normally.
    If the block raises, an ``error`` record carrying the exception type is
    written instead and the exception is re-raised for normal error handling.
    ``detail`` is read on exit, so callers may enrich it while the block runs.
    """
    try:
        yield
    except BaseException as exc:
        audit(action, target=target, detail=detail, status="error", error=type(exc).__name__)
        raise
    else:
        audit(action, target=target, detail=detail)
