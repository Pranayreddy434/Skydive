# VoiceDesk One-Command Launcher (Windows PowerShell)
#
# Default (FAST mode):
#   Serves the pre-built Angular production bundle (320 KB vs 7 MB dev server!)
#   straight from FastAPI on http://127.0.0.1:8000 and opens VoiceDesk in its
#   own compact standalone desktop app window so it keeps listening even while
#   you browse YouTube, switch to VS Code, or work in any other app!
#
# Dev mode (hot reload):
#   .\scripts\run.ps1 -Dev

param(
    [switch]$Dev,
    [switch]$NoWindow
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"
$DistIndex = Join-Path $FrontendDir "dist\frontend\browser\index.html"
$UvicornExe = Join-Path $BackendDir ".venv\Scripts\uvicorn.exe"

if (-not (Test-Path $UvicornExe)) {
    throw "Backend virtual environment not found. Run .\scripts\setup.ps1 first."
}

function Open-VoiceDeskWindow([string]$Url) {
    $candidates = @(
        "C:\Program Files\Google\Chrome\Application\chrome.exe",
        "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
        "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    )
    $browser = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($browser) {
        Start-Process -FilePath $browser -ArgumentList "--app=$Url", "--window-size=680,260", "--window-position=360,20" | Out-Null
    } else {
        Start-Process $Url | Out-Null
    }
}

$FrontendProc = $null
$UseFastProd = (-not $Dev) -and (Test-Path $DistIndex)
# Always generate a random one-time launch code (works for both Fast and -Dev modes!)
$bytes = New-Object byte[] 24
[System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
$LaunchCode = [Convert]::ToBase64String($bytes).Replace("+", "-").Replace("/", "_").TrimEnd("=")
$env:VOICEDESK_LAUNCH_CODE = $LaunchCode

Write-Host "==> Starting VoiceDesk backend on http://127.0.0.1:8000 ..." -ForegroundColor Cyan
$BackendProc = Start-Process `
    -FilePath $UvicornExe `
    -ArgumentList "app.main:app", "--host", "127.0.0.1", "--port", "8000" `
    -WorkingDirectory $BackendDir `
    -PassThru `
    -NoNewWindow
Remove-Item Env:VOICEDESK_LAUNCH_CODE -ErrorAction SilentlyContinue

if ($UseFastProd) {
    $UiUrl = "http://localhost:8000"
    $OpenUrl = "http://localhost:8000/?launch_code=$LaunchCode"
    $LaunchCode = ""
    Write-Host "==> FAST mode: serving production UI directly (1 process, ~22x smaller bundle)!" -ForegroundColor Green
    Start-Sleep -Milliseconds 1200
} else {
    if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
        throw "Frontend node_modules not found. Run .\scripts\setup.ps1 first."
    }
    $UiUrl = "http://localhost:4200"
    $OpenUrl = "http://localhost:4200/?launch_code=$LaunchCode"
    $LaunchCode = ""
    Write-Host "==> Starting Angular dev server on $UiUrl ..." -ForegroundColor Cyan
    $FrontendProc = Start-Process `
        -FilePath "npm.cmd" `
        -ArgumentList "start" `
        -WorkingDirectory $FrontendDir `
        -PassThru `
        -NoNewWindow
    Start-Sleep -Seconds 3
}

if (-not $NoWindow) {
    Open-VoiceDeskWindow $OpenUrl
}
$OpenUrl = ""

Write-Host ""
Write-Host "VoiceDesk is running!" -ForegroundColor Green
Write-Host "  Floating UI:        $UiUrl (standalone window - stays active over other apps!)"
Write-Host "  API Docs:           http://127.0.0.1:8000/docs"
Write-Host "  Kill switch hotkey: Ctrl+Alt+Q (or double-tap Esc)"
Write-Host "  Press Ctrl+C in this window to stop."
Write-Host ""

try {
    while (-not $BackendProc.HasExited -and ($null -eq $FrontendProc -or -not $FrontendProc.HasExited)) {
        Start-Sleep -Milliseconds 500
    }
} finally {
    Write-Host "`nStopping VoiceDesk..." -ForegroundColor Yellow
    if ($BackendProc -and -not $BackendProc.HasExited) {
        Stop-Process -Id $BackendProc.Id -Force -ErrorAction SilentlyContinue
    }
    if ($FrontendProc -and -not $FrontendProc.HasExited) {
        Stop-Process -Id $FrontendProc.Id -Force -ErrorAction SilentlyContinue
    }
}
