# Stops what run-all.ps1 started (supervisor first, so nothing is restarted).
$Run = Join-Path (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path "data\run"
foreach ($name in @("supervisor", "bot", "api", "tunnel", "caddy")) {
    $file = Join-Path $Run "$name.pid"
    if (-not (Test-Path $file)) { continue }
    $id = Get-Content $file
    $proc = Get-Process -Id $id -ErrorAction SilentlyContinue
    if ($proc) {
        Stop-Process -Id $id -Force
        Write-Host "stopped $name (PID $id)"
    }
    Remove-Item $file -ErrorAction SilentlyContinue
}
