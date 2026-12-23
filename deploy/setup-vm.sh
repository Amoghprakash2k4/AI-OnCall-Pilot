#!/usr/bin/env bash
# Set up (or update) the public demo on a fresh Ubuntu 24.04 VM, e.g. Oracle Cloud's free
# Ampere A1 instance. Run it ON THE VM, from the repo folder, as the default user:
#
#     git clone https://github.com/Amoghprakash2k4/AI-OnCall-Pilot.git
#     cd AI-OnCall-Pilot && bash deploy/setup-vm.sh
#
# Safe to run again (after `git pull`, to change the domain, ...). What it does:
#   1. installs Docker, uv and Caddy
#   2. opens ports 80/443 in the VM's own firewall (Oracle's images block them)
#   3. creates .env from your answers if it doesn't exist (Gemini key, access code)
#   4. builds and starts the demo stack (services + Prometheus/Loki/Jaeger/Grafana)
#   5. installs two systemd services: the stack (at boot) and the demo web server
#   6. configures Caddy for HTTPS with a free sslip.io name (or DEMO_DOMAIN if set)
# Full walkthrough: deploy/README.md
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="$(id -un)"
cd "$REPO"
say() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }

say "1/6 packages"
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
fi
sudo usermod -aG docker "$USER_NAME"
if ! command -v uv >/dev/null && [ ! -x "$HOME/.local/bin/uv" ]; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
UV="$HOME/.local/bin/uv"
if ! command -v caddy >/dev/null; then
  sudo apt-get update -y
  sudo apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
    | sudo gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
    | sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  sudo apt-get update -y && sudo apt-get install -y caddy
fi
sudo apt-get install -y iptables-persistent >/dev/null 2>&1 || true

say "2/6 firewall: allow 80 and 443"
for port in 80 443; do
  if ! sudo iptables -C INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT 2>/dev/null; then
    # Oracle's Ubuntu image ends INPUT with a REJECT rule: insert before it, not after.
    reject_at="$(sudo iptables -L INPUT --line-numbers -n | awk '$2 == "REJECT" {print $1; exit}')"
    if [ -n "$reject_at" ]; then
      sudo iptables -I INPUT "$reject_at" -p tcp --dport "$port" -m state --state NEW -j ACCEPT
    fi
  fi
done
sudo netfilter-persistent save >/dev/null 2>&1 || true

say "3/6 .env"
if [ ! -f .env ]; then
  read -r -s -p "Gemini API key (input hidden): " GEMINI_KEY; echo
  CODE="$(head -c 18 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 20)"
  umask 077
  cat > .env <<EOF
LLM_PROVIDER=GEMINI
GEMINI_API_KEY=${GEMINI_KEY}
LLM_MIN_INTERVAL_SECONDS=12
DEMO_ACCESS_CODE=${CODE}
DEMO_DAILY_RUNS=15
DEMO_RUNS_PER_VISITOR=3
EOF
  echo "created .env (mode 600)"
fi
grep -q '^DEMO_ACCESS_CODE=.\+' .env || { echo "DEMO_ACCESS_CODE missing in .env" >&2; exit 1; }
grep -q '^GEMINI_API_KEY=.\+' .env || { echo "GEMINI_API_KEY missing in .env" >&2; exit 1; }

say "4/6 Python env + demo stack (the first build takes ~10 minutes)"
UV_PYTHON=3.12 "$UV" sync --no-dev
sudo docker compose -f infra/docker-compose.yml up -d --build

say "5/6 systemd services"
sed -e "s#__REPO__#$REPO#g" -e "s#__USER__#$USER_NAME#g" deploy/oncall-stack.service \
  | sudo tee /etc/systemd/system/oncall-stack.service >/dev/null
sed -e "s#__REPO__#$REPO#g" -e "s#__USER__#$USER_NAME#g" -e "s#__UV__#$UV#g" deploy/oncall-demo.service \
  | sudo tee /etc/systemd/system/oncall-demo.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable oncall-stack.service >/dev/null
sudo systemctl enable oncall-demo.service >/dev/null
sudo systemctl restart oncall-demo.service

say "6/6 HTTPS (Caddy)"
DOMAIN="${DEMO_DOMAIN:-}"
if [ -z "$DOMAIN" ]; then
  IP="$(curl -fsS https://api.ipify.org)"
  DOMAIN="${IP//./-}.sslip.io"   # sslip.io resolves 1-2-3-4.sslip.io to 1.2.3.4: no DNS setup
fi
sed "s#__DOMAIN__#$DOMAIN#g" deploy/Caddyfile | sudo tee /etc/caddy/Caddyfile >/dev/null
sudo systemctl reload caddy || sudo systemctl restart caddy

CODE="$(grep '^DEMO_ACCESS_CODE=' .env | cut -d= -f2-)"
say "done"
cat <<EOF
Public page (replays only):   https://$DOMAIN/
Link to share (live runs):    https://$DOMAIN/?code=$CODE

Check:  systemctl status oncall-demo     logs: journalctl -u oncall-demo -f
If the page doesn't load, open ports 80 and 443 in the cloud firewall too (Oracle:
VCN > Security List > Ingress Rules); see deploy/README.md.
EOF
