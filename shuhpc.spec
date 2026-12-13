# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller single-file build: bundle shuhpc and its Rust binaries into one executable.

Usage: pip install -e '.[dist]' && python -m PyInstaller --noconfirm --clean shuhpc.spec
Output: dist/shuhpc (a single file; no Python needed on the target machine)
"""

from pathlib import Path

bin_dir = Path("src/shuhpc/bin")
datas = [(str(p), "shuhpc/bin") for p in bin_dir.glob("*")] if bin_dir.exists() else []

a = Analysis(
    ["src/shuhpc/__main__.py"],
    pathex=["src"],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "shuhpc.cli",
        "shuhpc.client",
        "shuhpc.config",
        "shuhpc.usage",
        "shuhpc.output",
        "shuhpc.terminal",
        "shuhpc.mount",
        "shuhpc.auth",
        "shuhpc.logs",
        "shuhpc.doctor",
        "shuhpc.plugins",
        "jmespath",
        "mcp",
        "mcp.server.lowlevel",
        "mcp.server.stdio",
        "mcp.types",
        "anyio",
        "yaml",
        "typer",
        "rich",
        "pydantic",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=2,
)

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="shuhpc",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
