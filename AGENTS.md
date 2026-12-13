# AGENTS.md

## Role

This repository contains `shuhpc`, a command-line client for the Shanghai University HPC5000
supercomputing platform. Make small, well-tested changes that match the patterns in the
surrounding code. The Rust `mount/` crate ships two binaries that are bundled into the wheel;
treat it as a separate component with its own tests.

## Scope and precedence

This root `AGENTS.md` applies to the whole repository. Direct user instructions take precedence.

## Commands

Run commands from the repository root unless noted otherwise.

### Setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

On Windows, activate the environment with `.venv\Scripts\activate`. Set
`SHUHPC_SKIP_RUST_BUILD=1` to skip the install-time Rust build; `scripts/check.sh` compiles and
tests Rust separately.

### Test

```bash
# Full local quality gate, equivalent to CI
bash scripts/check.sh

# Python tests only
pytest -q

# Rust tests only
cargo test --manifest-path mount/Cargo.toml
```

### Lint and format

```bash
ruff check src tests
ruff format --check src tests
mypy
cargo fmt --manifest-path mount/Cargo.toml --check
cargo clippy --manifest-path mount/Cargo.toml --all-targets -- -D warnings
```

### Build

```bash
python -m build
bash scripts/build-binary.sh
```

### Changelog

Each release has `.changes/<version>.json` containing structured entries with `category`,
`description` and `type` (`enhancement`, `bugfix`, `breaking-change` or `api-change`). Put
unreleased entries in `.changes/next-release/` and fold them into the version file when
releasing. Regenerate the committed changelog with:

```bash
python scripts/changelog.py
```

The quality gate fails if `CHANGELOG.md` is out of date.

## Quality contract

- Preserve Python 3.10+ compatibility and keep code cross-platform.
- Keep stdout machine-readable by default. Diagnostic messages go to stderr.
- A failed command must emit a JSON error envelope and a documented exit code.
- Public documentation and help text are written in English.

## Agent skill

An agent skill for operating HPC5000 through this CLI is published with this repository.

```bash
npx skills add bluemoon-o2/shuhpc-cli
```

Restart the agent after installing. The skill is tool-agnostic: it describes CLI commands and
shares the same output, profile, and exit-code conventions as the CLI.
