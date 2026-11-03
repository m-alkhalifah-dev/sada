# SADA first-run setup (idempotent). Downloads runtime, llama.cpp (Vulkan), ffmpeg, the LFM3-Omni model and avatars.
param([switch]$Force)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$App = Split-Path -Parent $PSScriptRoot
$Bin = Join-Path $App "bin"
$Logs = Join-Path $App "logs"
New-Item -ItemType Directory -Force -Path $Bin, $Logs, (Join-Path $App "data"), (Join-Path $App "web\avatars") | Out-Null
Start-Transcript -Path (Join-Path $Logs "setup.log") -Append | Out-Null

$LLAMA_TAG = "b11960"     # llama.cpp v0.8.0 - first build with LFM3 realtime + /tts
$SETUP_VERSION = "2"

function Step($msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Cyan }
function Get-File($url, $out) {
    # resumable download with retries (curl.exe ships with Windows 10/11)
    $dir = Split-Path -Parent $out
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    for ($i = 1; $i -le 6; $i++) {
        & curl.exe -L --fail --retry 5 --retry-delay 3 -C - -o "$out.part" "$url"
        if ($LASTEXITCODE -eq 0) { Move-Item -Force "$out.part" $out; return }
        if ($LASTEXITCODE -eq 33) { Remove-Item -Force "$out.part" -ErrorAction SilentlyContinue }   # range not supported
        Write-Host "  retry $i ($LASTEXITCODE)..." -ForegroundColor Yellow
        Start-Sleep -Seconds 3
    }
    throw "download failed: $url"
}
function Expand-To($zip, $dest) {
    if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
    Expand-Archive -Force -Path $zip -DestinationPath $dest
}

Write-Host ""
Write-Host "   SADA - setup" -ForegroundColor Magenta
Write-Host "   App folder: $App"
Get-ChildItem -Path $App -Recurse -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue

# ---------------------------------------------------------------- models location
$Models = Join-Path $App "models"
if (Test-Path "A:\") { $Models = "A:\SADA-models" }
New-Item -ItemType Directory -Force -Path $Models | Out-Null
Set-Content -Path (Join-Path $App "data\models_dir.txt") -Value $Models -Encoding ascii
Write-Host "   Models folder: $Models"

# ---------------------------------------------------------------- uv + python
$uv = Join-Path $Bin "uv\uv.exe"
if (-not (Test-Path $uv)) {
    Step "Downloading uv (Python manager)"
    $z = Join-Path $Bin "uv.zip"
    Get-File "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip" $z
    Expand-To $z (Join-Path $Bin "uv")
    Remove-Item $z
}
$py = Join-Path $App ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Step "Creating Python 3.12 environment"
    & $uv venv (Join-Path $App ".venv") --python 3.12
    if ($LASTEXITCODE -ne 0) { throw "uv venv failed" }
}
Step "Installing Python packages"
& $uv pip install --python $py -r (Join-Path $App "server\requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# ---------------------------------------------------------------- llama.cpp
foreach ($flavor in @("vulkan", "cpu")) {
    $dest = Join-Path $Bin "llama\$flavor"
    if ($Force -or -not (Get-ChildItem -Path $dest -Recurse -Filter "llama-server.exe" -ErrorAction SilentlyContinue)) {
        Step "Downloading llama.cpp $LLAMA_TAG ($flavor)"
        $z = Join-Path $Bin "llama-$flavor.zip"
        Get-File "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_TAG/llama-$LLAMA_TAG-bin-win-$flavor-x64.zip" $z
        Expand-To $z $dest
        Remove-Item $z
    }
}

# ---------------------------------------------------------------- ffmpeg (video input)
$ff = Get-ChildItem -Path (Join-Path $Bin "ffmpeg") -Recurse -Filter "ffmpeg.exe" -ErrorAction SilentlyContinue
if (-not $ff -and -not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Step "Downloading ffmpeg"
    $z = Join-Path $Bin "ffmpeg.zip"
    try { Get-File "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" $z }
    catch { Get-File "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip" $z }
    Expand-To $z (Join-Path $Bin "ffmpeg")
    Remove-Item $z
}

# ---------------------------------------------------------------- LFM3-Omni model (GGUF)
$HF = "https://huggingface.co/LiquidAI/LFM3-Omni-2B-GGUF/resolve/main"
foreach ($f in @("LFM3-Omni-2B-Q8_0.gguf", "mmproj-LFM3-Omni-2B-Q8_0.gguf")) {
    $out = Join-Path $Models $f
    if (-not (Test-Path $out)) { Step "Downloading $f"; Get-File "$HF/$f" $out }
}

# ---------------------------------------------------------------- 3D characters (free VRM / GLB, list in web\avatars\avatars.json)
$manifest = Join-Path $App "web\avatars\avatars.json"
if (Test-Path $manifest) {
    $list = Get-Content $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($a in $list) {
        $out = Join-Path $App ("web\avatars\" + $a.file)
        if ($a.url -and -not (Test-Path $out)) {
            Step "Downloading 3D character $($a.file)"
            try { Get-File $a.url $out } catch { Write-Host "  (skipped $($a.file))" -ForegroundColor Yellow }
        }
    }
}

# ---------------------------------------------------------------- desktop launcher (the only file outside the app folder)
$desk = [Environment]::GetFolderPath("Desktop")
$launcher = "@echo off`r`ntitle SADA`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"$App\scripts\start.ps1`"`r`nif errorlevel 1 pause`r`n"
Set-Content -Path (Join-Path $desk "SADA.bat") -Value $launcher -Encoding ascii -NoNewline
Write-Host "   Desktop launcher: $desk\SADA.bat"

Set-Content -Path (Join-Path $App "data\.setup-done") -Value $SETUP_VERSION -Encoding ascii
Step "Setup complete"
Stop-Transcript | Out-Null
