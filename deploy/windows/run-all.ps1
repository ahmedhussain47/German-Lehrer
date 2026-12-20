# Runs the Telegram bot, the Mini App API and Caddy on this Windows PC and keeps
# them running. Two ways to make the Mini App reachable for Telegram:
#
#   -Mode tunnel  (default) Cloudflare quick tunnel: no router changes, no open
#                 ports. The https://*.trycloudflare.com address changes whenever
#                 the tunnel restarts; the bot and API are then restarted with the
#                 new address, so /app and the "Lernen" menu button keep working.
#   -Mode duckdns Router forwards TCP 80/443 to this PC; Caddy gets a certificate
#                 for <DUCKDNS_DOMAIN>.duckdns.org. Needs DUCKDNS_DOMAIN and
#                 DUCKDNS_TOKEN in .env and open-firewall.ps1 (as admin).
#
# Start by hand:   powershell -ExecutionPolicy Bypass -File deploy\windows\run-all.ps1
# Autostart:       deploy\windows\install-autostart.ps1
# Stop:            deploy\windows\stop-all.ps1
# Logs:            data\logs\   (supervisor.log shows the current Mini App address)
param([ValidateSet("tunnel", "duckdns")][string]$Mode = "tunnel")
$ErrorActionPreference = "Stop"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Logs = Join-Path $Root "data\logs"
$Run = Join-Path $Root "data\run"
New-Item -ItemType Directory -Force $Logs, $Run | Out-Null
$SupervisorLog = Join-Path $Logs "supervisor.log"

function Write-Log([string]$msg) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    Add-Content -Path $SupervisorLog -Value $line -Encoding utf8
    Write-Host $line
}

function Read-EnvValue([string]$name) {
    $file = Join-Path $Root ".env"
    if (-not (Test-Path $file)) { return "" }
    $line = Get-Content $file | Where-Object { $_ -match "^\s*$name\s*=" } | Select-Object -Last 1
    if (-not $line) { return "" }
    return ($line -replace "^\s*$name\s*=\s*", "").Trim().Trim('"').Trim("'")
}

function Find-Exe([string]$name, [string]$package) {
    $cmd = (Get-Command $name -ErrorAction SilentlyContinue).Source
    if ($cmd) { return $cmd }
    return Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter "$name.exe" `
        -ErrorAction SilentlyContinue | Where-Object { $_.FullName -like "*$package*" } |
        Select-Object -First 1 -ExpandProperty FullName
}

function Exit-Supervisor([int]$code) {
    Remove-Item (Join-Path $Run "supervisor.pid") -ErrorAction SilentlyContinue
    exit $code
}

# ---- single supervisor -------------------------------------------------------
$SupervisorPid = Join-Path $Run "supervisor.pid"
if (Test-Path $SupervisorPid) {
    $old = Get-Content $SupervisorPid -ErrorAction SilentlyContinue
    if ($old -and (Get-Process -Id $old -ErrorAction SilentlyContinue)) {
        Write-Host "Already running (supervisor PID $old). Use stop-all.ps1 first."
        exit 0
    }
}
Set-Content -Path $SupervisorPid -Value $PID

# ---- programs ----------------------------------------------------------------
$Bot = Join-Path $Root ".venv\Scripts\deutsch-lehrer-bot.exe"
$Api = Join-Path $Root ".venv\Scripts\deutsch-lehrer-api.exe"
$Caddy = Find-Exe "caddy" "CaddyServer.Caddy"
$Frontend = Join-Path $Root "frontend\dist"
$needed = @($Bot, $Api, $Caddy, (Join-Path $Frontend "index.html"))
if ($Mode -eq "tunnel") {
    $Cloudflared = Find-Exe "cloudflared" "Cloudflare.cloudflared"
    $needed += $Cloudflared
}
foreach ($need in $needed) {
    if (-not $need -or -not (Test-Path $need)) {
        Write-Log "Missing: $need  (uv sync / winget install CaddyServer.Caddy Cloudflare.cloudflared / npm run build)"
        Exit-Supervisor 2
    }
}

$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUNBUFFERED = "1"
$env:MINIAPP_DEV_MODE = "false"
$env:API_HOST = "127.0.0.1"
$env:API_PORT = "8000"
$env:DL_FRONTEND = $Frontend -replace "\\", "/"
$env:DL_LOGS = $Logs -replace "\\", "/"

# ---- address of the Mini App -------------------------------------------------
function Set-PublicUrl([string]$origin) {
    # The process environment wins over .env, so these need no .env entries.
    $env:TELEGRAM_MINI_APP_URL = "$origin/"
    $env:MINIAPP_ORIGIN = $origin
    Set-Content -Path (Join-Path $Run "miniapp-url.txt") -Value "$origin/"
    Write-Log "Mini App address: $origin/"
}

if ($Mode -eq "duckdns") {
    $Sub = (Read-EnvValue "DUCKDNS_DOMAIN") -replace "\.duckdns\.org$", ""
    $Token = Read-EnvValue "DUCKDNS_TOKEN"
    if (-not $Sub -or -not $Token) {
        Write-Log "Set DUCKDNS_DOMAIN and DUCKDNS_TOKEN in .env first."
        Exit-Supervisor 2
    }
    $env:MINIAPP_DOMAIN = "$Sub.duckdns.org"
    $CaddyConfig = Join-Path $PSScriptRoot "Caddyfile"
    Set-PublicUrl "https://$Sub.duckdns.org"
} else {
    $CaddyConfig = Join-Path $PSScriptRoot "Caddyfile.tunnel"
}

function Update-DuckDns {
    if ($Mode -ne "duckdns") { return }
    try {
        $answer = Invoke-RestMethod -Uri "https://www.duckdns.org/update?domains=$Sub&token=$Token&ip=" -TimeoutSec 20
        if ("$answer" -notlike "OK*") { Write-Log "duckdns: update refused (check DUCKDNS_DOMAIN/TOKEN)" }
    } catch {
        Write-Log ("duckdns: " + ($_.Exception.Message -replace [regex]::Escape($Token), "[REDACTED]"))
    }
}

# ---- children ----------------------------------------------------------------
$Parts = [ordered]@{
    caddy  = @{ Exe = $Caddy; Args = @("run", "--config", $CaddyConfig, "--adapter", "caddyfile") }
    tunnel = @{ Exe = $Cloudflared; Args = @("tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8088") }
    api    = @{ Exe = $Api; Args = @() }
    bot    = @{ Exe = $Bot; Args = @("run") }
}
if ($Mode -ne "tunnel") { $Parts.Remove("tunnel") }
$Procs = @{}
$Restarts = @{}

function Start-Part([string]$name) {
    $p = $Parts[$name]
    $out = Join-Path $Logs "$name.log"
    $err = Join-Path $Logs "$name.err.log"
    foreach ($f in @($out, $err)) { if (Test-Path $f) { Move-Item $f "$f.prev" -Force } }
    $params = @{ FilePath = $p.Exe; WorkingDirectory = $Root; WindowStyle = "Hidden"; PassThru = $true
                 RedirectStandardOutput = $out; RedirectStandardError = $err }
    # Start-Process joins arguments with spaces, so quote any that contain one.
    if ($p.Args.Count) { $params.ArgumentList = @($p.Args | ForEach-Object { if ($_ -match "\s") { "`"$_`"" } else { $_ } }) }
    $proc = Start-Process @params
    $Procs[$name] = $proc
    Set-Content -Path (Join-Path $Run "$name.pid") -Value $proc.Id
    Write-Log "started $name (PID $($proc.Id))"
}

function Stop-Part([string]$name) {
    $proc = $Procs[$name]
    if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    $Procs[$name] = $null
}

# Starts cloudflared and waits for the https://*.trycloudflare.com address it prints.
function Start-Tunnel {
    Start-Part "tunnel"
    $err = Join-Path $Logs "tunnel.err.log"
    for ($i = 0; $i -lt 90; $i++) {
        Start-Sleep -Seconds 1
        if ($Procs["tunnel"].HasExited) { break }
        $m = Select-String -Path $err -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($m) { return $m.Matches[0].Value }
    }
    Write-Log "tunnel: no address from cloudflared (see data\logs\tunnel.err.log)"
    Stop-Part "tunnel"
    return $null
}

function Connect-Tunnel {
    # Retries until Cloudflare hands out an address, then (re)starts API and bot with it.
    $delay = 30
    while ($true) {
        $url = Start-Tunnel
        if ($url) { break }
        Start-Sleep -Seconds $delay
        $delay = [Math]::Min($delay * 2, 600)
    }
    Set-PublicUrl $url
    foreach ($name in @("api", "bot")) { if ($Procs[$name]) { Stop-Part $name } }
    Start-Sleep -Seconds 2
    foreach ($name in @("api", "bot")) { if ($Parts.Contains($name)) { Start-Part $name } }
}

function Test-PublicHealth {
    try {
        $r = Invoke-RestMethod -Uri "$($env:MINIAPP_ORIGIN)/api/health" -TimeoutSec 20
        return ($r.status -eq "ok")
    } catch { return $false }
}

Write-Log "supervisor up (mode $Mode)"
Update-DuckDns
Start-Part "caddy"
Start-Sleep -Seconds 2
if ($Mode -eq "tunnel") {
    Connect-Tunnel
} else {
    Start-Part "api"; Start-Sleep -Seconds 2; Start-Part "bot"
}
$lastCheck = Get-Date
$healthFails = 0

while ($true) {
    Start-Sleep -Seconds 30
    foreach ($name in @($Parts.Keys)) {
        $proc = $Procs[$name]
        if ($proc -and -not $proc.HasExited) { continue }
        $code = if ($proc) { $proc.ExitCode } else { "?" }
        if ($name -eq "tunnel") {
            Write-Log "tunnel exited (code $code); new tunnel, new address"
            Connect-Tunnel
            continue
        }
        $now = Get-Date
        $Restarts[$name] = @($Restarts[$name] | Where-Object { $_ -gt $now.AddMinutes(-10) }) + $now
        if ($code -eq 2 -or $code -eq 3) {
            Write-Log "$name exited with $code (config error or second instance): not restarting. See data\logs\$name.err.log"
            $Parts.Remove($name)
            continue
        }
        if ($Restarts[$name].Count -gt 5) {
            Write-Log "$name keeps crashing (exit $code); waiting 5 minutes"
            Start-Sleep -Seconds 300
            $Restarts[$name] = @()
        }
        Write-Log "$name exited (code $code); restarting"
        Start-Part $name
    }
    if (((Get-Date) - $lastCheck).TotalMinutes -ge 5) {
        $lastCheck = Get-Date
        Update-DuckDns
        if ($Mode -eq "tunnel") {
            if (Test-PublicHealth) { $healthFails = 0 } else {
                $healthFails++
                Write-Log "tunnel: public health check failed ($healthFails/3)"
                if ($healthFails -ge 3) {
                    $healthFails = 0
                    Stop-Part "tunnel"
                    Connect-Tunnel
                }
            }
        }
    }
}
