#!/bin/bash
# Run on a Mac. Needs uv: https://docs.astral.sh/uv/
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync --python 3.12
# Stop if the app can't be signed; macOS refuses to open it otherwise.
export PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR=1 PYINSTALLER_VERIFY_BUNDLE_SIGNATURE=1
uv run pyinstaller -y packaging/pdfshrink.spec
stage=$(mktemp -d)
cp -R "dist/PDF Shrink.app" "$stage/"
ln -s /Applications "$stage/Applications"
hdiutil create -volname "PDF Shrink" -srcfolder "$stage" -ov -format UDZO "dist/PDF-Shrink-macOS-$(uname -m).dmg"
rm -rf "$stage"
echo "Built dist/PDF-Shrink-macOS-$(uname -m).dmg"
