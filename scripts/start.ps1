# SADA launcher: runs setup on first use, starts the backend hidden, opens the app window.
$ErrorActionPreference = "Stop"
$App = Split-Path -Parent $PSScriptRoot
$Port = 7860
$Url = "http://127.0.0.1:$Port"
$Logs = Join-Path $App "logs"
New-Item -ItemType Directory -Force -Path $Logs | Out-Null

function Test-Up { try { (Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 "$Url/api/settings").StatusCode -eq 200 } catch { $false } }

function Open-App {
    $edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    $chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe", "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    $b = if ($edge) { $edge } elseif ($chrome) { $chrome } else { $null }
    $prof = Join-Path $App "data\browser-profile"
    if ($b) { Start-Process $b -ArgumentList "--app=$Url", "--start-maximized", "--user-data-dir=`"$prof`"", "--autoplay-policy=no-user-gesture-required" }
    else { Start-Process $Url }
}

if (Test-Up) { Open-App; exit 0 }

$done = Join-Path $App "data\.setup-done"
$need = "2"
if (-not (Test-Path $done) -or ((Get-Content $done -Raw).Trim() -ne $need)) {
    Write-Host "First run: installing SADA (one time, downloads ~3 GB)..." -ForegroundColor Cyan
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "setup.ps1")
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $done)) {
        Write-Host "Setup failed - see $Logs\setup.log" -ForegroundColor Red
        Read-Host "Press Enter to close"
        exit 1
    }
}

$md = Join-Path $App "data\models_dir.txt"
$env:SADA_MODELS = if (Test-Path $md) { (Get-Content $md -Raw).Trim() } else { Join-Path $App "models" }
$env:SADA_ROOT = $App
$env:PYTHONUTF8 = "1"
$py = Join-Path $App ".venv\Scripts\python.exe"

Write-Host "Starting SADA..." -ForegroundColor Cyan
Start-Process -FilePath $py -ArgumentList "`"$App\server\app.py`"" -WorkingDirectory $App -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Logs "server.log") -RedirectStandardError (Join-Path $Logs "server.err.log")

for ($i = 0; $i -lt 60; $i++) { Start-Sleep -Milliseconds 700; if (Test-Up) { break } }

# phone access over Tailscale (HTTPS so the phone microphone works): https://<this-pc>.<tailnet>.ts.net
$ts = @("$env:ProgramFiles\Tailscale\tailscale.exe", "${env:ProgramFiles(x86)}\Tailscale\tailscale.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($ts) {
    try {
        & $ts serve --bg --https=443 "http://127.0.0.1:$Port" 2>&1 | Out-File (Join-Path $Logs "tailscale.log")
        $dns = ((& $ts status --json | ConvertFrom-Json).Self.DNSName).TrimEnd(".")
        if ($dns) { Write-Host "Phone: https://$dns" -ForegroundColor Green }
    } catch { }
}
if (-not (Test-Up)) {
    Write-Host "Server did not start - see $Logs\server.err.log" -ForegroundColor Red
    Get-Content (Join-Path $Logs "server.err.log") -Tail 30 -ErrorAction SilentlyContinue
    Read-Host "Press Enter to close"
    exit 1
}
Open-App
