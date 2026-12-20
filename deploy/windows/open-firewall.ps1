# Run once as Administrator. Allows inbound TCP 80 and 443 for caddy.exe only;
# Python (bot and API) stays unreachable from the network.
# Remove again with:  Remove-NetFirewallRule -DisplayName "Deutsch-Lehrer Caddy 80/443"
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Host "Run this in an Administrator PowerShell."; exit 1 }
$caddy = Get-ChildItem "C:\Users\*\AppData\Local\Microsoft\WinGet\Packages\CaddyServer.Caddy*" -Recurse `
    -Filter caddy.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName
if (-not $caddy) { Write-Host "caddy.exe not found (winget install CaddyServer.Caddy)"; exit 1 }
Remove-NetFirewallRule -DisplayName "Deutsch-Lehrer Caddy 80/443" -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName "Deutsch-Lehrer Caddy 80/443" -Direction Inbound -Action Allow `
    -Protocol TCP -LocalPort 80, 443 -Program $caddy -Profile Any | Out-Null
Write-Host "Firewall rule added for $caddy (TCP 80, 443)."
