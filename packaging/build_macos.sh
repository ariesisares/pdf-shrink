#!/bin/bash
# Run on a Mac. Needs uv: https://docs.astral.sh/uv/
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync --python 3.12
uv run pyinstaller -y packaging/pdfshrink.spec
stage=$(mktemp -d)
cp -R "dist/PDF Shrink.app" "$stage/"
ln -s /Applications "$stage/Applications"
hdiutil create -volname "PDF Shrink" -srcfolder "$stage" -ov -format UDZO "dist/PDF-Shrink-macOS-$(uname -m).dmg"
rm -rf "$stage"
echo "Built dist/PDF-Shrink-macOS-$(uname -m).dmg"
