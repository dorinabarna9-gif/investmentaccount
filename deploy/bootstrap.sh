#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu 24.04 server for the portfolio agent, reachable only over Tailscale.
# Run as root:  bash bootstrap.sh
# Safe to re-run: every step checks before it changes anything.
set -euo pipefail

APP_USER="${APP_USER:-agent}"
REPO_SSH="${REPO_SSH:-git@github.com:dorinabarna9-gif/investmentaccount.git}"
BRANCH="${BRANCH:-claude/affectionate-bohr-vhtttl}"
TIMEZONE="${TIMEZONE:-Europe/Berlin}"     # the daily briefing runs at 07:40 in this time zone
APP_DIR="/home/${APP_USER}/investmentaccount"

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
[ "$(id -u)" -eq 0 ] || { echo "Run as root." >&2; exit 1; }

say "System updates, automatic security patches, firewall"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get upgrade -yq
apt-get install -yq git curl ufw unattended-upgrades
dpkg-reconfigure -f noninteractive unattended-upgrades
timedatectl set-timezone "$TIMEZONE"

say "Service user ${APP_USER}"
id "$APP_USER" >/dev/null 2>&1 || adduser --disabled-password --gecos "" "$APP_USER"

say "Tailscale"
if ! command -v tailscale >/dev/null; then
  curl -fsSL https://tailscale.com/install.sh | sh
fi
if ! tailscale status >/dev/null 2>&1; then
  echo "Open the link below in your browser to add this server to your tailnet."
  tailscale up --ssh --hostname portfolio
fi

say "Firewall: nothing inbound except over Tailscale"
ufw default deny incoming
ufw default allow outgoing
ufw allow in on tailscale0
ufw allow 22/tcp comment 'public SSH: removed by lockdown.sh once Tailscale SSH works'
ufw --force enable

say "uv (Python toolchain) for ${APP_USER}"
sudo -iu "$APP_USER" bash -c 'command -v uv >/dev/null || [ -x ~/.local/bin/uv ] || curl -LsSf https://astral.sh/uv/install.sh | sh'

say "Read-only deploy key for the private GitHub repo"
KEY="/home/${APP_USER}/.ssh/id_ed25519"
if [ ! -f "$KEY" ]; then
  sudo -iu "$APP_USER" bash -c "mkdir -p ~/.ssh && chmod 700 ~/.ssh && ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519 -C portfolio-server"
  sudo -iu "$APP_USER" bash -c 'ssh-keyscan -t ed25519 github.com >> ~/.ssh/known_hosts 2>/dev/null'
fi
if [ ! -d "$APP_DIR/.git" ]; then
  echo
  echo "Add this public key on GitHub: repo Settings -> Deploy keys -> Add deploy key (leave 'write access' OFF):"
  echo
  cat "${KEY}.pub"
  echo
  read -rp "Press Enter once the key is added... " _
  sudo -iu "$APP_USER" git clone --branch "$BRANCH" "$REPO_SSH" "$APP_DIR"
fi

say "Python dependencies"
sudo -iu "$APP_USER" bash -c "cd '$APP_DIR' && ~/.local/bin/uv sync --frozen --no-dev"

say "Secrets file (.env), readable only by ${APP_USER}"
ENV_FILE="$APP_DIR/.env"
if [ ! -f "$ENV_FILE" ]; then
  install -o "$APP_USER" -g "$APP_USER" -m 600 /dev/null "$ENV_FILE"
  {
    echo "# Fill in, then: sudo systemctl restart portfolio-agent"
    echo "APP_PASSWORD="
    echo "APP_SECRET=$(head -c 32 /dev/urandom | base64 | tr -d '=+/')"
    echo "ANTHROPIC_API_KEY="
    echo "FINNHUB_API_KEY="
    echo "TELEGRAM_BOT_TOKEN="
    echo "TELEGRAM_CHAT_ID="
  } > "$ENV_FILE"
fi
sudo -iu "$APP_USER" mkdir -p "$APP_DIR/data/backups"

say "systemd: web app, daily briefing, weekly discovery, nightly backup"
for unit in "$APP_DIR"/deploy/systemd/*; do
  sed -e "s#@USER@#${APP_USER}#g" -e "s#@APP_DIR@#${APP_DIR}#g" "$unit" > "/etc/systemd/system/$(basename "$unit")"
done
systemctl daemon-reload
systemctl enable --now portfolio-backup.timer portfolio-briefing.timer portfolio-discovery.timer
systemctl enable portfolio-agent.service

say "Expose the web app inside your tailnet only (HTTPS, never public)"
tailscale serve --bg 8501

cat <<MSG

Done. Next:
  1. Edit $ENV_FILE (set APP_PASSWORD at least), then: systemctl restart portfolio-agent
  2. Open https://portfolio.<your-tailnet>.ts.net on a device signed in to Tailscale
     and upload your Revolut CSV under Settings.
  3. From your computer, check:  ssh ${APP_USER}@portfolio   (over Tailscale)
     Once that works, run:  bash $APP_DIR/deploy/lockdown.sh   to close public SSH.
MSG
