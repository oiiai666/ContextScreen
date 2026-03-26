$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

$venvPython = Join-Path $here ".venv\Scripts\python.exe"
$entry = Join-Path $here "step4_app.py"

if (-not (Test-Path $venvPython)) {
    Write-Error "Missing venv python: $venvPython"
}

if (-not (Test-Path $entry)) {
    Write-Error "Missing entry file: $entry"
}

try {
    & $venvPython -c "import keyboard, requests; import PyQt6; print('deps_ok')"
} catch {
    Write-Host "Dependency check failed. Install in venv:"
    Write-Host "pip install pyqt6 requests keyboard mss"
    throw
}

Write-Host 'Starting step4_app.py (Ctrl+Alt+Q to quit, Esc to hide overlay)...'
& $venvPython $entry

