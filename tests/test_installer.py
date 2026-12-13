"""Exercise the public installer without downloading or contacting HPC5000."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux installer")


def executable(path: Path, text: str) -> None:
    path.write_text("#!/bin/sh\n" + text)
    path.chmod(0o755)


@pytest.mark.parametrize("scenario", ["ok", "bad_binary", "bad_download", "unsupported"])
def test_upgrade(tmp_path: Path, scenario: str) -> None:
    install_dir = tmp_path / "install dir"
    install_dir.mkdir()
    original = install_dir / "shuhpc"
    executable(original, "echo old\n")

    commands = tmp_path / "commands"
    commands.mkdir()
    machine = "aarch64" if scenario == "unsupported" else "x86_64"
    executable(commands / "uname", f'if [ "$1" = -s ]; then echo Linux; else echo {machine}; fi\n')
    new = tmp_path / "download"
    executable(new, "echo new\n" if scenario == "ok" else "exit 5\n")
    curl_log = tmp_path / "curl-called"
    executable(
        commands / "curl",
        'touch "$MOCK_CURL_LOG"\n'
        'if [ "$MOCK_CASE" = bad_download ]; then exit 22; fi\n'
        '[ "$3" = "-o" ] || exit 99\n'
        'cp "$MOCK_BINARY" "$4"\n',
    )
    env = {
        **os.environ,
        "PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
        "SHUHPC_INSTALL_DIR": str(install_dir),
        "MOCK_CURL_LOG": str(curl_log),
        "MOCK_BINARY": str(new),
        "MOCK_CASE": scenario,
    }

    result = subprocess.run(["bash", str(INSTALLER)], env=env, capture_output=True, check=False)

    assert (result.returncode == 0) == (scenario == "ok")
    assert curl_log.exists() == (scenario != "unsupported")
    assert list(install_dir.iterdir()) == [original]
    output = subprocess.check_output([str(original), "--version"], text=True).strip()
    assert output == ("new" if scenario == "ok" else "old")
