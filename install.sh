#!/usr/bin/env bash
# Install the latest shuhpc standalone binary from GitHub Releases.
# Usage: curl -fsSL https://raw.githubusercontent.com/bluemoon-o2/shuhpc-cli/main/install.sh | bash
set -euo pipefail

REPO="bluemoon-o2/shuhpc-cli"
ASSET="shuhpc"
INSTALL_DIR="${SHUHPC_INSTALL_DIR:-$HOME/.local/bin}"
BASE_URL="https://github.com/${REPO}/releases/latest/download"

if [[ "$(uname -s)" != Linux || "$(uname -m)" != x86_64 ]]; then
  echo "install.sh: the standalone release requires Linux x86_64; see the README for Python installation" >&2
  exit 1
fi

if ! command -v curl >/dev/null 2>&1; then
  echo "install.sh: curl is required" >&2
  exit 1
fi

mkdir -p "$INSTALL_DIR"
destination="${INSTALL_DIR}/${ASSET}"
if [[ -d "$destination" ]]; then
  echo "install.sh: destination is a directory: $destination" >&2
  exit 1
fi
tmp="$(mktemp "${INSTALL_DIR}/.${ASSET}.XXXXXX")"
trap 'rm -f -- "$tmp"' EXIT
echo "Downloading ${ASSET} from ${BASE_URL}/${ASSET}" >&2
curl -fsSL "${BASE_URL}/${ASSET}" -o "$tmp"
chmod +x "$tmp"
if ! "$tmp" --version; then
  echo "install.sh: downloaded binary failed its version check; existing installation unchanged" >&2
  exit 1
fi
mv -fT -- "$tmp" "$destination"

echo "Installed ${destination}" >&2
case ":$PATH:" in
  *":${INSTALL_DIR}:"*) ;;
  *) echo "Add ${INSTALL_DIR} to your PATH to use '${ASSET}' from any shell." >&2 ;;
esac
