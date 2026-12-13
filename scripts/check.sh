#!/usr/bin/env bash
# Local quality gate: Python tests + lint + format + type checks, Rust format + clippy + tests.
# No network or deployment; runs in seconds to tens of seconds.
set -uo pipefail
cd "$(dirname "$0")/.."
fail=0
run() {
  printf '\n\033[1m> %s\033[0m\n' "$*"
  if "$@"; then printf '\033[32m  ✓ PASS\033[0m\n'; else printf '\033[31m  ✗ FAIL\033[0m\n'; fail=1; fi
}
run pytest -q
run ruff check src tests
run ruff format --check src tests
run mypy
run cargo fmt --manifest-path mount/Cargo.toml --check
run cargo clippy --manifest-path mount/Cargo.toml --all-targets -- -D warnings
run cargo test --manifest-path mount/Cargo.toml --quiet
run bash -c 'cmp -s .agents/skills/shuhpc-ops/SKILL.md .claude/skills/shuhpc-ops/SKILL.md && cmp -s .agents/skills/shuhpc-ops/SKILL.md plugins/shuhpc-ops/skills/shuhpc-ops/SKILL.md'
run bash -c 'python scripts/changelog.py >/dev/null && git diff --exit-code -- CHANGELOG.md'
printf '\n'
[ "$fail" -eq 0 ] && printf '\033[32mALL PASSED\033[0m\n' || printf '\033[31mFAILURES PRESENT\033[0m\n'
exit "$fail"
