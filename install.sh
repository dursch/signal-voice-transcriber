#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

log() {
  printf '\n==> %s\n' "$*"
}

fail() {
  printf '\nERROR: %s\n' "$*" >&2
  exit 1
}

require_root() {
  if [ "${EUID:-$(id -u)}" -ne 0 ]; then
    fail "Please run as root. Example: su - and then ./install.sh"
  fi
}

require_files() {
  [ -f "$PROJECT_DIR/docker-compose.yml" ] || fail "docker-compose.yml not found"
  [ -f "$PROJECT_DIR/.env.example" ] || fail ".env.example not found"
  [ -d "$PROJECT_DIR/bot" ] || fail "bot/ directory not found"
  [ -f "$PROJECT_DIR/bot/app.py" ] || fail "bot/app.py not found"
  [ -f "$PROJECT_DIR/bot/requirements.txt" ] || fail "bot/requirements.txt not found"
  [ -f "$PROJECT_DIR/bot/Dockerfile" ] || fail "bot/Dockerfile not found"
}

get_os_info() {
  [ -f /etc/os-release ] || fail "/etc/os-release is missing"
  . /etc/os-release
  OS_ID="${ID:-}"
  OS_CODENAME="${VERSION_CODENAME:-}"

  case "$OS_ID" in
    debian|ubuntu)
      ;;
    *)
      fail "This install.sh currently supports only Debian or Ubuntu. Detected: ${OS_ID:-unknown}"
      ;;
  esac

  [ -n "$OS_CODENAME" ] || fail "Could not determine VERSION_CODENAME"
}

install_docker() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    log "Docker and Docker Compose are already installed"
    return
  fi

  log "Installing Docker prerequisites"
  apt-get update
  apt-get install -y ca-certificates curl gnupg

  install -m 0755 -d /etc/apt/keyrings
  if [ ! -f /etc/apt/keyrings/docker.asc ]; then
    curl -fsSL "https://download.docker.com/linux/${OS_ID}/gpg" -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
  fi

  log "Adding Docker repository"
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${OS_ID} ${OS_CODENAME} stable" > /etc/apt/sources.list.d/docker.list

  log "Installing Docker Engine and Compose plugin"
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

  systemctl enable docker
  systemctl start docker
}

setup_env() {
  if [ ! -f "$PROJECT_DIR/.env" ]; then
    log "Creating .env from .env.example"
    cp "$PROJECT_DIR/.env.example" "$PROJECT_DIR/.env"
  else
    log ".env already exists and will not be overwritten"
  fi

  if ! grep -q '^SIGNAL_NUMBER=' "$PROJECT_DIR/.env"; then
    fail "SIGNAL_NUMBER is missing in .env"
  fi

  CURRENT_NUMBER="$(grep '^SIGNAL_NUMBER=' "$PROJECT_DIR/.env" | cut -d= -f2- || true)"
  if [ -z "$CURRENT_NUMBER" ] || [ "$CURRENT_NUMBER" = "+1234567890" ]; then
    printf '\nEnter your Signal number in international format, for example +15551234567\n'
    read -r -p 'SIGNAL_NUMBER: ' NEW_SIGNAL_NUMBER
    [ -n "$NEW_SIGNAL_NUMBER" ] || fail "No Signal number entered"
    sed -i "s|^SIGNAL_NUMBER=.*$|SIGNAL_NUMBER=${NEW_SIGNAL_NUMBER}|" "$PROJECT_DIR/.env"
  fi
}

prepare_dirs() {
  log "Creating runtime directories"
  mkdir -p "$PROJECT_DIR/signal-data"
  mkdir -p "$PROJECT_DIR/bot-data"
  mkdir -p "$PROJECT_DIR/hf-cache"
}

start_stack() {
  log "Building and starting containers"
  docker compose up -d --build
}

print_next_steps() {
  HOST_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"

  printf '\nDone.\n'
  printf '\nNext steps:\n'
  printf '1. View logs:\n'
  printf '   cd %s && docker compose logs -f bot signal-api\n' "$PROJECT_DIR"

  if [ -n "$HOST_IP" ]; then
    printf '\n2. Open the QR link in your browser:\n'
    printf '   http://127.0.0.1:8080/v1/qrcodelink?device_name=SignalTranscriber\n'
    printf '\n   If you are using SSH, create a tunnel if needed:\n'
    printf '   ssh -L 8080:127.0.0.1:8080 <user>@%s\n' "$HOST_IP"
  else
    printf '\n2. Open the QR link in your browser:\n'
    printf '   http://127.0.0.1:8080/v1/qrcodelink?device_name=SignalTranscriber\n'
  fi

  printf '\n3. Then send a voice message from a different Signal number and check the logs.\n'
}

main() {
  require_root
  require_files
  get_os_info
  install_docker
  setup_env
  prepare_dirs
  start_stack
  print_next_steps
}

main "$@"
