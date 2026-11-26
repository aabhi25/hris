#!/usr/bin/env bash
# KJS HRMS - install or update on an Ubuntu server (AWS Lightsail, Ubuntu 24.04 LTS).
#
#   sudo bash deploy/install.sh payroll.yourdomain.in   # with your own domain
#   sudo bash deploy/install.sh                          # no domain: uses <server-ip>.sslip.io
#
# Run it again after uploading a new version of the app: it backs up the data first,
# keeps the data and the address, and restarts the app.
set -euo pipefail

APP_SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR=/opt/kjs-hrms
DATA_DIR=/var/lib/kjs-hrms
CONF_DIR=/etc/kjs-hrms
PORT=8765

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run with sudo:  sudo bash deploy/install.sh [domain]"
  exit 1
fi
if [ "$APP_SRC" = "$APP_DIR" ]; then
  echo "Unzip the app in your home folder (not in $APP_DIR) and run this script from there."
  exit 1
fi

mkdir -p "$CONF_DIR"
DOMAIN="${1:-}"
if [ -z "$DOMAIN" ] && [ -f "$CONF_DIR/domain" ]; then
  DOMAIN="$(cat "$CONF_DIR/domain")"
fi
if [ -z "$DOMAIN" ]; then
  IP="$(curl -fsS --max-time 10 https://checkip.amazonaws.com | tr -d '[:space:]' || true)"
  if [ -z "$IP" ]; then
    echo "Could not find this server's public IP address. Run again with your domain name."
    exit 1
  fi
  DOMAIN="${IP//./-}.sslip.io"
fi
DOMAIN="$(echo "$DOMAIN" | tr 'A-Z' 'a-z' | sed -e 's#^https\?://##' -e 's#/.*$##')"
echo "$DOMAIN" > "$CONF_DIR/domain"
echo "==> Address: https://$DOMAIN"

echo "==> Setting the clock to Indian time"
timedatectl set-timezone Asia/Kolkata || ln -sf /usr/share/zoneinfo/Asia/Kolkata /etc/localtime

# Small plans (512 MB) need a swap file so installs and PDF printing never run out of memory.
if ! swapon --show | grep -q . && [ "$(awk '/MemTotal/ {print $2}' /proc/meminfo)" -lt 1600000 ] && [ ! -f /swapfile ]; then
  echo "==> Adding a 1 GB swap file"
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile \
    && echo '/swapfile none swap sw 0 0' >> /etc/fstab || echo "   (swap file skipped)"
fi

echo "==> Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q python3 python3-venv caddy rsync sqlite3 unattended-upgrades curl >/dev/null
# Security updates are installed automatically.
dpkg-reconfigure -f noninteractive unattended-upgrades >/dev/null 2>&1 || true

echo "==> Creating the app user and folders"
id kjs >/dev/null 2>&1 || useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin kjs
mkdir -p "$APP_DIR" "$DATA_DIR/backups"
chown -R kjs:kjs "$DATA_DIR"
chmod 750 "$DATA_DIR"

if [ -f "$DATA_DIR/kjs-hrms.db" ]; then
  STAMP="$(date +%F_%H%M%S)"
  echo "==> Backing up the data before updating (kjs-hrms_$STAMP-before-update.db)"
  sudo -u kjs sqlite3 "$DATA_DIR/kjs-hrms.db" ".backup '$DATA_DIR/backups/kjs-hrms_$STAMP-before-update.db'"
fi

echo "==> Copying the app"
rsync -a --delete \
  --exclude '.venv' --exclude 'data' --exclude 'dist' --exclude 'tests' \
  --exclude '__pycache__' --exclude '.pytest_cache' --exclude '.git' \
  "$APP_SRC"/ "$APP_DIR"/
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"
chown -R root:root "$APP_DIR"

echo "==> Setting up the app service"
sed -e "s#@APP_DIR@#$APP_DIR#g" -e "s#@DATA_DIR@#$DATA_DIR#g" -e "s#@PORT@#$PORT#g" \
  "$APP_DIR/deploy/kjs-hrms.service" > /etc/systemd/system/kjs-hrms.service
systemctl daemon-reload
systemctl enable kjs-hrms >/dev/null
systemctl restart kjs-hrms

echo "==> Setting up HTTPS (Caddy)"
sed -e "s#@DOMAIN@#$DOMAIN#g" -e "s#@PORT@#$PORT#g" "$APP_DIR/deploy/Caddyfile" > /etc/caddy/Caddyfile
# Main domain (e.g. example.com): also answer on www.example.com and redirect it, if www points here.
case "$DOMAIN" in
  www.*|*.sslip.io) ;;
  *.*.*) ;;
  *)
    MYIP="$(curl -fsS --max-time 10 https://checkip.amazonaws.com | tr -d '[:space:]' || true)"
    WWWIP="$(getent ahostsv4 "www.$DOMAIN" | awk 'NR==1 {print $1}' || true)"
    if [ -n "$MYIP" ] && [ "$WWWIP" = "$MYIP" ]; then
      printf '\nwww.%s {\n\tredir https://%s{uri} permanent\n}\n' "$DOMAIN" "$DOMAIN" >> /etc/caddy/Caddyfile
      echo "   www.$DOMAIN redirects to $DOMAIN"
    else
      echo "   (www.$DOMAIN does not point to this server yet; run this script again after it does)"
    fi
    ;;
esac
systemctl enable caddy >/dev/null
systemctl reload caddy 2>/dev/null || systemctl restart caddy

echo "==> Checking the app"
for _ in $(seq 1 20); do
  if curl -fsS -o /dev/null "http://127.0.0.1:$PORT/login" 2>/dev/null; then break; fi
  sleep 1
done
if ! curl -fsS -o /dev/null "http://127.0.0.1:$PORT/login"; then
  echo "The app did not start. Show the log with:  sudo journalctl -u kjs-hrms -n 50"
  exit 1
fi

echo
echo "============================================================"
echo " KJS HRMS is running at:  https://$DOMAIN"
echo " (the security certificate can take a minute the first time)"
CODE="$(sudo -u kjs env KJS_DATA_DIR="$DATA_DIR" "$APP_DIR/.venv/bin/python" "$APP_DIR/run.py" --setup-code)"
case "$CODE" in
  *already*) echo " Sign in with your existing users." ;;
  *) echo " First-time setup code:  $CODE"
     echo " Open the address, enter this code and create the administrator." ;;
esac
echo "============================================================"
