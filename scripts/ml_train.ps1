# VoiceDesk ML Fine-Tuning Launcher (Windows PowerShell)
# Usage:
#   .\scripts\ml_train.ps1                                       # full LoRA/QLoRA config
#   .\scripts\ml_train.ps1 -Config ml\configs\train_smoke.yaml   # quick smoke test

param(
    [string]$Config = "ml\configs\train_lora.yaml"
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $Root "backend\.venv\Scripts\python.exe"
$TrainScript = Join-Path $Root "ml\train\finetune_lora.py"

if (-not (Test-Path $PythonExe)) {
    throw "Backend virtual environment not found. Run .\scripts\setup.ps1 first."
}

Push-Location $Root
try {
    & $PythonExe $TrainScript --config $Config
} finally {
    Pop-Location
}
