"""Authentication: reuse the browser session automatically, opening the browser when needed."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from shuhpc import auth, cli
from shuhpc.errors import AuthError

runner = CliRunner()
CRED = {"token": "tok-new", "auth_type": "shu_auth", "source": "firefox"}
INFO = SimpleNamespace(name="Zhang San", userId="123456", roles=["student"])


def _output(result):
    return result.output + (getattr(result, "stderr", "") or "")


def test_try_import_browser_token_with_session(monkeypatch):
    monkeypatch.setattr(auth, "import_firefox_token", lambda: CRED)
    assert auth.try_import_browser_token() == CRED


def test_try_import_browser_token_no_session_returns_none(monkeypatch):
    def boom():
        raise AuthError("no session")

    monkeypatch.setattr(auth, "import_firefox_token", boom)
    assert auth.try_import_browser_token() is None


def test_import_firefox_no_profile(monkeypatch):
    monkeypatch.setattr(auth, "_firefox_profiles", list)
    with pytest.raises(AuthError):
        auth.import_firefox_token()


def test_open_login_page(monkeypatch):
    seen = []
    monkeypatch.setattr(auth.webbrowser, "open", lambda url, new: seen.append(url) or True)
    assert auth.open_login_page("https://example.test") is True
    assert seen == ["https://example.test"]


# ---------------------------------------------------------------------- #
# login command (AWS sso login style)
# ---------------------------------------------------------------------- #
@pytest.fixture
def login_env(monkeypatch):
    state = {"token": None, "saved": None, "browser_calls": 0, "opened": []}
    monkeypatch.setattr(cli.config, "get_token", lambda: state["token"])
    monkeypatch.setattr(cli.config, "save_config", lambda cfg: state.update(saved=cfg))
    monkeypatch.setattr(cli.config, "DEFAULT_BASE", "https://hpc5000.shu.edu.cn")
    monkeypatch.setattr(auth, "DEFAULT_BASE", "https://hpc5000.shu.edu.cn")
    monkeypatch.setattr(cli, "_valid_user_info", lambda token: INFO if token else None)
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)

    def fake_import():
        state["browser_calls"] += 1

    monkeypatch.setattr(cli.auth, "try_import_browser_token", fake_import)
    monkeypatch.setattr(
        cli.auth, "open_login_page", lambda url: state["opened"].append(url) or True
    )
    return state


def test_login_reuses_valid_local_credentials(login_env):
    login_env["token"] = "saved-ok"
    result = runner.invoke(cli.app, ["login"])
    assert result.exit_code == 0, _output(result)
    assert "logged in" in _output(result)
    assert login_env["opened"] == []


def test_login_auto_reuses_browser_session_without_flag(login_env):
    def with_session():
        login_env["browser_calls"] += 1
        return CRED

    cli.auth.try_import_browser_token = with_session
    result = runner.invoke(cli.app, ["login"])
    assert result.exit_code == 0, _output(result)
    assert "Imported credentials from the browser session" in _output(result)
    assert login_env["saved"] == CRED
    assert login_env["opened"] == []


def test_login_polls_for_new_session_after_opening_browser(login_env):
    responses = iter([None, CRED])
    cli.auth.try_import_browser_token = lambda: next(responses)
    result = runner.invoke(cli.app, ["login", "--timeout", "10"])
    assert result.exit_code == 0, _output(result)
    assert "Login successful" in _output(result)
    assert login_env["saved"] == CRED
    assert login_env["opened"] == ["https://hpc5000.shu.edu.cn"]


def test_login_no_browser_fails_without_session(login_env):
    result = runner.invoke(cli.app, ["login", "--no-browser"])
    assert result.exit_code == 3, _output(result)
    assert "No reusable browser session found" in _output(result)
    assert login_env["opened"] == []


def test_logout_shows_forced_relogin_hint(monkeypatch):
    calls = []
    monkeypatch.setattr(cli.config, "clear_config", lambda: calls.append(1))
    result = runner.invoke(cli.app, ["logout"])
    assert result.exit_code == 0, _output(result)
    assert calls
    assert "logout" in _output(result) and "login" in _output(result)
