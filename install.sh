#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
command -v docker >/dev/null && docker compose version >/dev/null || {
  echo "Install Docker Engine and the Docker Compose plugin first: https://docs.docker.com/engine/install/"
  exit 1
}
umask 077
[[ -f .env ]] || cp .env.example .env
mkdir -p signal-data bot-data hf-cache
docker compose up -d --build
port="$(grep '^DASHBOARD_PORT=' .env | tail -1 | cut -d= -f2 || true)"
echo "Dashboard: http://127.0.0.1:${port:-8080}"
echo "Username: admin"
echo "Generated password (unless DASHBOARD_PASSWORD is set): docker compose exec bot cat /data/admin-token"
echo "For a remote host, use SSH local port forwarding. See README.md."
