#!/usr/bin/env bash
# Build the shuhpc single binary (no Python runtime required).
set -euo pipefail
cd "$(dirname "$0")/.."
python -m pip install -e '.[dist]' >/dev/null
for helper in shuhpc-fuse shuhpc-tui; do
  "src/shuhpc/bin/$helper" --version >/dev/null
done
python -m PyInstaller --noconfirm --clean shuhpc.spec
dist/shuhpc --version
echo "Single binary built: dist/shuhpc"
