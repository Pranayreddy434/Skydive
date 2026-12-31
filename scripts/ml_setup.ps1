# VoiceDesk ML Setup Script (Windows PowerShell)
# Runs hardware check and optionally installs ml/requirements-ml.txt into backend\.venv.
# Usage:
#   .\scripts\ml_setup.ps1              # checks hardware and installs ML deps
#   .\scripts\ml_setup.ps1 -CheckOnly   # only runs hardware check (no installs)

param(
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $Root "backend\.venv\Scripts\python.exe"
$PipExe = Join-Path $Root "backend\.venv\Scripts\pip.exe"
$ReqsFile = Join-Path $Root "ml\requirements-ml.txt"
$CheckScript = Join-Path $Root "ml\check_hardware.py"

if (-not (Test-Path $PythonExe)) {
    throw "Backend virtual environment not found at $PythonExe. Run .\scripts\setup.ps1 first."
}

Write-Host "==> Running VoiceDesk ML hardware check..." -ForegroundColor Cyan
& $PythonExe $CheckScript

if ($CheckOnly) {
    Write-Host "`nCheck-only mode complete (no packages installed)." -ForegroundColor Green
    exit 0
}

Write-Host ""
Write-Host "==> Installing optional ML dependencies from ml\requirements-ml.txt..." -ForegroundColor Cyan
Write-Host "    (Tip: this is large (~2-4 GB with PyTorch). Normal backend installs stay light.)" -ForegroundColor DarkGray
& $PipExe install -r $ReqsFile

Write-Host ""
Write-Host "ML setup complete!" -ForegroundColor Green
Write-Host "Note: If check_hardware.py reported no CUDA GPU, use ml\notebooks\finetune_colab.ipynb on Google Colab or Kaggle for training."
