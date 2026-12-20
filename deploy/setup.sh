#!/usr/bin/env bash
# One-time / repeatable VM setup for Ubuntu or Debian (x86_64 or ARM64).
# Run from the project directory after copying or cloning it to /opt/deutsch-lehrer:
#   sudo bash /opt/deutsch-lehrer/deploy/setup.sh
# With the Mini App API (Caddy + HTTPS + DuckDNS + ufw), pass your DuckDNS name:
#   sudo MINIAPP_DOMAIN=lernwerk.duckdns.org bash /opt/deutsch-lehrer/deploy/setup.sh
set -euo pipefail

APP_DIR=/opt/deutsch-lehrer
APP_USER=deutsch
MINIAPP_DOMAIN="${MINIAPP_DOMAIN:-}"

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo." >&2
  exit 1
fi
if [[ ! -f "$APP_DIR/pyproject.toml" ]]; then
  echo "Copy or clone the project to $APP_DIR first." >&2
  exit 1
fi

echo "==> System packages"
apt-get update -y
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  ca-certificates curl git sqlite3 gzip

echo "==> Swap (helps 1 GB VMs during dependency install)"
if [[ "$(swapon --show | wc -l)" -eq 0 && "$(free -m | awk '/Mem:/ {print $2}')" -lt 2000 ]]; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "==> Service user"
id -u "$APP_USER" >/dev/null 2>&1 || \
  useradd --system --home-dir "$APP_DIR" --no-create-home --shell /usr/sbin/nologin "$APP_USER"

echo "==> uv"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin INSTALLER_NO_MODIFY_PATH=1 sh
fi

echo "==> Data directory and permissions"
mkdir -p "$APP_DIR/data/backups/daily" "$APP_DIR/data/audio"
chown -R "$APP_USER:$APP_USER" "$APP_DIR"
chmod 700 "$APP_DIR/data"
if [[ -f "$APP_DIR/.env" ]]; then
  chmod 600 "$APP_DIR/.env"
else
  echo "!! $APP_DIR/.env is missing: copy it over SSH before starting (see README)."
fi
chmod 755 "$APP_DIR/deploy/backup.sh" "$APP_DIR/deploy/duckdns-update.sh"

echo "==> Python and dependencies (Python is installed inside $APP_DIR)"
sudo -u "$APP_USER" env \
  HOME="$APP_DIR" \
  UV_PYTHON_INSTALL_DIR="$APP_DIR/.python" \
  UV_CACHE_DIR="$APP_DIR/.uv-cache" \
  uv sync --frozen --no-dev --project "$APP_DIR"

echo "==> Database migration (backs up first)"
if [[ -f "$APP_DIR/.env" ]]; then
  sudo -u "$APP_USER" bash -c "cd '$APP_DIR' && .venv/bin/deutsch-lehrer-bot migrate"
fi

echo "==> systemd"
install -m 644 "$APP_DIR/deploy/deutsch-lehrer.service" /etc/systemd/system/
install -m 644 "$APP_DIR/deploy/deutsch-lehrer-backup.service" /etc/systemd/system/
install -m 644 "$APP_DIR/deploy/deutsch-lehrer-backup.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable deutsch-lehrer.service deutsch-lehrer-backup.timer
systemctl start deutsch-lehrer-backup.timer

if [[ -n "$MINIAPP_DOMAIN" ]]; then
  if [[ ! "$MINIAPP_DOMAIN" =~ ^[a-z0-9-]+\.duckdns\.org$ ]]; then
    echo "MINIAPP_DOMAIN must look like name.duckdns.org" >&2
    exit 1
  fi

  echo "==> Firewall (ufw): SSH, 80 and 443 only"
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ufw
  ufw default deny incoming
  ufw default allow outgoing
  ufw allow OpenSSH
  # Keep a non-standard SSH port open too, so enabling ufw never locks you out.
  ssh_port=$(echo "${SSH_CONNECTION:-}" | awk '{print $4}')
  if [[ -n "$ssh_port" && "$ssh_port" != "22" ]]; then ufw allow "$ssh_port/tcp"; fi
  ufw allow 80/tcp
  ufw allow 443/tcp
  ufw --force enable

  echo "==> DuckDNS updater"
  mkdir -p /etc/deutsch-lehrer
  chmod 700 /etc/deutsch-lehrer
  if [[ ! -f /etc/deutsch-lehrer/duckdns.conf ]]; then
    printf 'DUCKDNS_DOMAIN=%s\nDUCKDNS_TOKEN=\n' "${MINIAPP_DOMAIN%.duckdns.org}" \
      > /etc/deutsch-lehrer/duckdns.conf
    echo "!! Put your DuckDNS token into /etc/deutsch-lehrer/duckdns.conf (sudo nano ...)."
  fi
  chmod 600 /etc/deutsch-lehrer/duckdns.conf
  install -m 644 "$APP_DIR/deploy/deutsch-lehrer-duckdns.service" /etc/systemd/system/
  install -m 644 "$APP_DIR/deploy/deutsch-lehrer-duckdns.timer" /etc/systemd/system/

  echo "==> Caddy (automatic HTTPS)"
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends caddy
  sed "s/__DOMAIN__/$MINIAPP_DOMAIN/" "$APP_DIR/deploy/Caddyfile" > /etc/caddy/Caddyfile
  caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile

  echo "==> Mini App API (127.0.0.1:8000)"
  install -m 644 "$APP_DIR/deploy/deutsch-lehrer-api.service" /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable --now deutsch-lehrer-duckdns.timer
  systemctl enable deutsch-lehrer-api.service caddy
  systemctl restart caddy
fi

echo
echo "Setup done. Start with:  sudo systemctl start deutsch-lehrer"
echo "Logs:                    journalctl -u deutsch-lehrer -f"
if [[ -n "$MINIAPP_DOMAIN" ]]; then
  echo "Mini App API:            sudo systemctl start deutsch-lehrer-api"
  echo "                         curl https://$MINIAPP_DOMAIN/api/health"
fi
