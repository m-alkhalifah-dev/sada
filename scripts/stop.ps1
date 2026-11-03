# Stops SADA (backend, llama-server, engine workers).
try { Invoke-WebRequest -UseBasicParsing -Method Post -TimeoutSec 3 "http://127.0.0.1:7860/api/shutdown" | Out-Null } catch {}
Start-Sleep -Seconds 2
$App = Split-Path -Parent $PSScriptRoot
Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($App, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
$ts = "$env:ProgramFiles\Tailscale\tailscale.exe"
if (Test-Path $ts) { & $ts serve --https=443 off 2>$null | Out-Null }
Write-Host "SADA stopped."
