# VoiceDesk Windows One-Click Standalone Packager (ASCII-only for PS 5.1)
# Builds backend executable with PyInstaller and optional installer with Inno Setup.
param(
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$DistDir = Join-Path $Root "release"

if (-not (Test-Path $VenvPython)) {
    throw "Backend virtualenv not found at $VenvPython. Run scripts\setup.ps1 first."
}

if (-not $SkipFrontend) {
    Write-Host "[1/3] Building Angular production bundle..." -ForegroundColor Cyan
    Push-Location $FrontendDir
    npm run build
    if ($LASTEXITCODE -ne 0) { Pop-Location; throw "Angular build failed." }
    Pop-Location
}

Write-Host "[2/3] Checking PyInstaller..." -ForegroundColor Cyan
& $VenvPython -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('PyInstaller') else 1)"
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing PyInstaller in backend venv..." -ForegroundColor Yellow
    & (Join-Path $BackendDir ".venv\Scripts\pip.exe") install pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "Failed to install PyInstaller." }
}

Write-Host "[3/3] Packaging VoiceDesk standalone executable..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null
Push-Location $BackendDir
& $VenvPython -m PyInstaller `
    --noconfirm `
    --name VoiceDesk `
    --distpath $DistDir `
    --add-data "$FrontendDir\dist\frontend\browser;frontend/dist/frontend/browser" `
    --exclude-module torch `
    --exclude-module torchvision `
    --exclude-module torchaudio `
    --exclude-module transformers `
    --exclude-module datasets `
    --exclude-module bitsandbytes `
    --exclude-module peft `
    --exclude-module trl `
    --exclude-module scipy `
    --exclude-module sklearn `
    --exclude-module matplotlib `
    --exclude-module av `
    --exclude-module tkinter `
    --exclude-module pytest `
    --hidden-import uvicorn.logging `
    --hidden-import uvicorn.loops.auto `
    --hidden-import uvicorn.protocols.http.auto `
    --hidden-import uvicorn.protocols.websockets.auto `
    app\main.py
$pyiExit = $LASTEXITCODE
Pop-Location
if ($pyiExit -ne 0) { throw "PyInstaller build failed." }

Write-Host "Standalone build created under: $DistDir\VoiceDesk" -ForegroundColor Green
$iscc = Get-Command "ISCC.exe" -ErrorAction SilentlyContinue
if ($null -ne $iscc) {
    $issFile = Join-Path $PSScriptRoot "voicedesk_installer.iss"
    if (Test-Path $issFile) {
        Write-Host "Building Inno Setup installer..." -ForegroundColor Cyan
        & $iscc.Source $issFile
    }
} else {
    Write-Host "Note: Inno Setup (ISCC.exe) not found. Install Inno Setup 6 and run ISCC scripts\voicedesk_installer.iss to wrap into a single Setup.exe." -ForegroundColor Yellow
}
