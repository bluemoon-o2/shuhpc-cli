"""Authentication: reuse the browser session automatically.

Open the browser to complete login when needed. The CLI accepts no username or
password; credentials always come from the browser, and no password or token
ever appears on the command line.

Browser-session support is deliberately narrow, and headless callers should use
the ``SHUHPC_TOKEN`` environment variable instead (see ``shuhpc.config.get_token``):

* Only locally installed Firefox is supported. Chrome/Edge cookie import is not
  implemented because their cookie stores are encrypted with OS-specific keyrings
  (Windows DPAPI, macOS Keychain, Linux libsecret) and are too platform-specific
  to read reliably from this CLI.
* The Firefox origin is hard-coded to ``https+++hpc5000.shu.edu.cn``; a login on
  a different host (e.g. a custom ``SHUHPC_BASE``) will not be imported.
* Imported browser tokens expire after roughly 24 hours and there is no
  proactive refresh. An expired token surfaces as an ``AuthError`` on the next
  API call (HTTP 401/403) with a "run shuhpc login" hint; in CI, refresh the
  ``SHUHPC_TOKEN`` secret on the same cadence instead.
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import webbrowser
from pathlib import Path

from shuhpc.config import DEFAULT_BASE
from shuhpc.errors import AuthError


def _firefox_profiles() -> list[Path]:
    """Scan common Firefox config directories and return a list of profile paths."""
    roots = [
        Path.home() / "snap/firefox/common/.mozilla/firefox",
        Path.home() / ".mozilla/firefox",
        Path.home() / ".var/app/org.mozilla.firefox/.mozilla/firefox",
    ]
    profiles: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        ini = root / "profiles.ini"
        if ini.exists():
            for line in ini.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("Path="):
                    p = root / line.split("=", 1)[1].strip()
                    if p.exists():
                        profiles.append(p)
        else:
            profiles.extend(p for p in root.glob("*.default*") if p.is_dir())
    return profiles


def import_firefox_token() -> dict[str, str]:
    """Extract hpc5000.shu.edu.cn login credentials from local Firefox localStorage.

    Firefox-only by design; Chrome/Edge are not supported (see module docstring).
    """
    for profile in _firefox_profiles():
        # Hard-coded origin: only the default platform host is imported. A custom
        # SHUHPC_BASE host will not match this directory name.
        for origin in profile.glob("storage/default/https+++hpc5000.shu.edu.cn"):
            db = origin / "ls" / "data.sqlite"
            if not db.exists():
                continue
            tmp = Path(tempfile.mkdtemp(prefix="shuhpc-fx-"))
            try:
                shutil.copy2(db, tmp / "data.sqlite")
                for suffix in ("-wal", "-shm"):
                    src = Path(str(db) + suffix)
                    if src.exists():
                        shutil.copy2(src, tmp / f"data.sqlite{suffix}")
                conn = sqlite3.connect(tmp / "data.sqlite")
                try:
                    rows = dict(conn.execute("SELECT key, value FROM data"))
                finally:
                    conn.close()

                token = rows.get("shu_user_token")
                if isinstance(token, bytes):
                    token = token.decode("utf-8", errors="ignore")
                if not token:
                    continue
                auth_type = rows.get("auth_type", b"")
                if isinstance(auth_type, bytes):
                    auth_type = auth_type.decode("utf-8", errors="ignore")
                return {
                    "token": token,
                    "auth_type": auth_type or "shu_auth",
                    "source": "firefox",
                }
            except sqlite3.Error as exc:
                raise AuthError(f"failed to read Firefox local storage: {exc}") from exc
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
    raise AuthError(
        "no platform credentials found in Firefox; please log in to the platform "
        "in your browser first"
    )


def try_import_browser_token() -> dict[str, str] | None:
    """Silently read any existing browser login state; return None if absent (no error).

    Called silently as the first step of `shuhpc login`; equivalent to the old
    --from-firefox, but no longer needs to be specified explicitly.
    """
    try:
        return import_firefox_token()
    except AuthError:
        return None


def open_login_page(url: str | None = None) -> bool:
    """Open the platform login page in the default browser; return whether it was launched."""
    target = url or DEFAULT_BASE
    try:
        return webbrowser.open(target, new=2)
    except Exception:  # noqa: BLE001 - browser backends vary; any failure means "open manually"
        return False
