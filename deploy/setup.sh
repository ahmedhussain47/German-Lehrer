#!/usr/bin/env bash
# One-time / repeatable VM setup for Ubuntu or Debian (x86_64 or ARM64).
# Run from the project directory after copying or cloning it to /opt/deutsch-lehrer:
#   sudo bash /opt/deutsch-lehrer/deploy/setup.sh
set -euo pipefail

APP_DIR=/opt/deutsch-lehrer
APP_USER=deutsch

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
chmod 755 "$APP_DIR/deploy/backup.sh"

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

echo
echo "Setup done. Start with:  sudo systemctl start deutsch-lehrer"
echo "Logs:                    journalctl -u deutsch-lehrer -f"
