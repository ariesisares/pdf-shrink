# Run on Windows. Needs uv: https://docs.astral.sh/uv/
$ErrorActionPreference = "Stop"
Set-Location "$PSScriptRoot\.."
uv sync --python 3.12
if ($LASTEXITCODE) { exit $LASTEXITCODE }
uv run pyinstaller -y packaging/pdfshrink.spec
if ($LASTEXITCODE) { exit $LASTEXITCODE }
Compress-Archive -Force "dist\PDF Shrink" "dist\PDF-Shrink-Windows.zip"
Write-Output "Built dist\PDF-Shrink-Windows.zip"
