# VoiceDesk One-Command Setup Script (Windows PowerShell)
# Usage: .\scripts\setup.ps1

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"
$VenvDir = Join-Path $BackendDir ".venv"
$EnvFile = Join-Path $Root ".env"
$EnvExample = Join-Path $Root ".env.example"

Write-Host "==> VoiceDesk Setup" -ForegroundColor Cyan

# 1. Check prerequisites
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python 3.11+ is required but was not found on PATH."
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "Node.js / npm is required for the Angular frontend but was not found on PATH."
}

# 2. Copy .env.example -> .env if missing
if (-not (Test-Path $EnvFile)) {
    Copy-Item $EnvExample $EnvFile
    Write-Host "Created .env from .env.example. Remember to add your API key and VOICEDESK_LLM_MODEL!" -ForegroundColor Yellow
} else {
    Write-Host ".env already exists (leaving it untouched)." -ForegroundColor DarkGray
}

# 3. Create Python virtual environment and install pinned backend dependencies
if (-not (Test-Path (Join-Path $VenvDir "Scripts\python.exe"))) {
    Write-Host "Creating Python virtual environment at backend\.venv..." -ForegroundColor Cyan
    python -m venv $VenvDir
}

Write-Host "Installing pinned backend dependencies..." -ForegroundColor Cyan
& (Join-Path $VenvDir "Scripts\python.exe") -m pip install --upgrade pip
& (Join-Path $VenvDir "Scripts\pip.exe") install -r (Join-Path $BackendDir "requirements.txt")

# 4. Install frontend npm packages
Write-Host "Installing Angular frontend packages..." -ForegroundColor Cyan
Push-Location $FrontendDir
try {
    npm install
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "Setup complete!" -ForegroundColor Green
Write-Host "Next steps:"
Write-Host "  1. Edit $EnvFile to set VOICEDESK_LLM_PROVIDER, VOICEDESK_LLM_MODEL, and your API key."
Write-Host "  2. Run .\scripts\run.ps1 to start the backend and frontend together."
