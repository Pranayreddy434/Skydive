# VoiceDesk ML Evaluation Script (Windows PowerShell)
# Usage:
#   .\scripts\ml_eval.ps1
#   .\scripts\ml_eval.ps1 -Config ml\configs\eval.yaml

param(
    [string]$Config = "ml\configs\eval.yaml"
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $Root "backend\.venv\Scripts\python.exe"
$EvalScript = Join-Path $Root "ml\eval\evaluate.py"

if (-not (Test-Path $PythonExe)) {
    throw "Backend virtual environment not found. Run .\scripts\setup.ps1 first."
}

Push-Location $Root
try {
    & $PythonExe $EvalScript --config $Config
} finally {
    Pop-Location
}
