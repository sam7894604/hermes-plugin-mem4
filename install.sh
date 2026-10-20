#!/usr/bin/env bash
# Symlink mem4 into the Hermes user-plugin directory.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
dest="${HERMES_HOME:-$HOME/.hermes}/plugins"
mkdir -p "$dest"
ln -sfn "$here/mem4" "$dest/mem4"
echo "linked $here/mem4 -> $dest/mem4"
