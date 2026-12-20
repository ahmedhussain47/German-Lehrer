# Runs the Telegram bot, the Mini App API and Caddy on this Windows PC and keeps
# them running. Also keeps the DuckDNS name pointed at this connection.
#
# Needs in .env:   DUCKDNS_DOMAIN=<name>      (the part before .duckdns.org)
#                  DUCKDNS_TOKEN=<token>      (from duckdns.org)
# Start by hand:   powershell -ExecutionPolicy Bypass -File deploy\windows\run-all.ps1
# Autostart:       deploy\windows\install-autostart.ps1
# Stop:            deploy\windows\stop-all.ps1
# Logs:            data\logs\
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

# ---- configuration -----------------------------------------------------------
$Sub = (Read-EnvValue "DUCKDNS_DOMAIN") -replace "\.duckdns\.org$", ""
$Token = Read-EnvValue "DUCKDNS_TOKEN"
if (-not $Sub -or -not $Token) {
    Write-Log "Set DUCKDNS_DOMAIN and DUCKDNS_TOKEN in .env first."
    Remove-Item $SupervisorPid -ErrorAction SilentlyContinue
    exit 2
}
$Domain = "$Sub.duckdns.org"

$Bot = Join-Path $Root ".venv\Scripts\deutsch-lehrer-bot.exe"
$Api = Join-Path $Root ".venv\Scripts\deutsch-lehrer-api.exe"
$Caddy = (Get-Command caddy -ErrorAction SilentlyContinue).Source
if (-not $Caddy) {
    $Caddy = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter caddy.exe `
        -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName
}
$Frontend = Join-Path $Root "frontend\dist"
foreach ($need in @($Bot, $Api, $Caddy, (Join-Path $Frontend "index.html"))) {
    if (-not $need -or -not (Test-Path $need)) {
        Write-Log "Missing: $need  (uv sync / winget install CaddyServer.Caddy / npm run build)"
        Remove-Item $SupervisorPid -ErrorAction SilentlyContinue
        exit 2
    }
}

# The process environment wins over .env, so these need no .env entries.
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUNBUFFERED = "1"
$env:TELEGRAM_MINI_APP_URL = "https://$Domain/"
$env:MINIAPP_ORIGIN = "https://$Domain"
$env:MINIAPP_DEV_MODE = "false"
$env:API_HOST = "127.0.0.1"
$env:API_PORT = "8000"
$env:MINIAPP_DOMAIN = $Domain
$env:DL_FRONTEND = $Frontend -replace "\\", "/"
$env:DL_LOGS = $Logs -replace "\\", "/"

# ---- DuckDNS -----------------------------------------------------------------
function Update-DuckDns {
    try {
        $url = "https://www.duckdns.org/update?domains=$Sub&token=$Token&ip="
        $answer = Invoke-RestMethod -Uri $url -TimeoutSec 20
        if ("$answer" -notlike "OK*") { Write-Log "duckdns: update refused (check DUCKDNS_DOMAIN/TOKEN)" }
    } catch {
        Write-Log ("duckdns: " + ($_.Exception.Message -replace [regex]::Escape($Token), "[REDACTED]"))
    }
}

# ---- children ----------------------------------------------------------------
$Parts = [ordered]@{
    api   = @{ Exe = $Api;   Args = @();                                   Dir = $Root }
    caddy = @{ Exe = $Caddy; Args = @("run", "--config", (Join-Path $PSScriptRoot "Caddyfile"), "--adapter", "caddyfile"); Dir = $Root }
    bot   = @{ Exe = $Bot;   Args = @("run");                              Dir = $Root }
}
$Procs = @{}
$Restarts = @{}

function Start-Part([string]$name) {
    $p = $Parts[$name]
    $out = Join-Path $Logs "$name.log"
    $err = Join-Path $Logs "$name.err.log"
    foreach ($f in @($out, $err)) { if (Test-Path $f) { Move-Item $f "$f.prev" -Force } }
    $params = @{ FilePath = $p.Exe; WorkingDirectory = $p.Dir; WindowStyle = "Hidden"; PassThru = $true
                 RedirectStandardOutput = $out; RedirectStandardError = $err }
    # Start-Process joins arguments with spaces, so quote any that contain one.
    if ($p.Args.Count) { $params.ArgumentList = @($p.Args | ForEach-Object { if ($_ -match "\s") { "`"$_`"" } else { $_ } }) }
    $proc = Start-Process @params
    $Procs[$name] = $proc
    Set-Content -Path (Join-Path $Run "$name.pid") -Value $proc.Id
    Write-Log "started $name (PID $($proc.Id))"
}

Write-Log "supervisor up: https://$Domain/"
Update-DuckDns
$lastDns = Get-Date
foreach ($name in $Parts.Keys) { Start-Part $name; Start-Sleep -Seconds 2 }

while ($true) {
    Start-Sleep -Seconds 30
    foreach ($name in @($Parts.Keys)) {
        $proc = $Procs[$name]
        if ($proc -and -not $proc.HasExited) { continue }
        $code = if ($proc) { $proc.ExitCode } else { "?" }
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
    if (((Get-Date) - $lastDns).TotalMinutes -ge 5) { Update-DuckDns; $lastDns = Get-Date }
}
