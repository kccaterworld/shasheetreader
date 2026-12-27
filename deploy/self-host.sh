#!/usr/bin/env bash
# Serve shasheetreader from this computer to the internet through Tailscale Funnel until Ctrl+C:
# builds the page, starts the server with an upload limit, opens the Funnel, and closes both on
# the way out. On a computer not set up yet it first installs Tailscale (after asking), signs it
# in, and lets your Linux user open Funnels; those steps ask for your Linux password.
# See deploy/self-hosting.md.
#
# Usage: deploy/self-host.sh [port]
#   port            where the server listens on this computer (default 8000)
#   MAX_UPLOAD_MB   largest upload in MB (default 500)
#   ALLOWED_ORIGINS the page's site allowed to use this server (default: the GitHub Pages site
#                   of this repository's owner, such as https://kccaterworld.github.io)
# Either may be set in the environment or in .env, as may the server's other settings.
set -euo pipefail
cd "$(dirname "$0")/.."

port=${1:-8000}
server=""
funnel=0

fail() {
  printf '%s\n' "$*" >&2
  exit 1
}
# Setting up asks questions and for a password, so it needs someone at a terminal.
interactive() { [[ -t 0 && -t 1 ]]; }
ask() {
  local reply
  read -r -p "$1 " reply
  printf '%s' "$reply"
}
json_field() { python3 -c "import sys, json; print(json.load(sys.stdin).get('$1') or '')" 2>/dev/null || true; }

cleanup() {
  if ((funnel)); then
    tailscale funnel --https=443 off >/dev/null 2>&1 || tailscale funnel reset >/dev/null 2>&1 || true
    echo "Funnel closed: this computer is private again."
  fi
  if [[ -n $server ]] && kill -0 "$server" 2>/dev/null; then
    kill "$server" 2>/dev/null || true
    wait "$server" 2>/dev/null || true
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# --- Tailscale, set up once per computer --------------------------------------------------------

if ! command -v tailscale >/dev/null; then
  interactive || fail "Tailscale is not installed. Run deploy/self-host.sh in a terminal to install it."
  [[ $(ask "Tailscale is not installed. Install it now? It asks for your Linux password. [y/N]") == [yY]* ]] ||
    fail "Nothing installed."
  curl -fsSL https://tailscale.com/install.sh | sh
fi

state=$(tailscale status --json 2>/dev/null | json_field BackendState || true)
if [[ -z $state ]]; then
  fail "Tailscale is installed but not running. In WSL it needs systemd: put the two lines
  [boot]
  systemd=true
in /etc/wsl.conf, run 'wsl --shutdown' in Windows, open WSL again and run this script again."
fi
if [[ $state != Running ]]; then
  interactive || fail "Tailscale is not signed in. Run deploy/self-host.sh in a terminal to sign in."
  if [[ $state == Stopped ]]; then # signed in before, then 'tailscale down'
    echo "Starting Tailscale (asks for your Linux password)..."
    sudo tailscale up
  else
    suggested=shasheet-$(hostname | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9\n' '-')
    name=$(ask "Name for this computer; its address will be https://<name>.<your tailnet>.ts.net [$suggested]:")
    echo "Signing in: open the link Tailscale prints. It asks for your Linux password first."
    sudo tailscale up --hostname="${name:-$suggested}" --operator="$USER"
  fi
fi

operator=$(tailscale debug prefs 2>/dev/null | json_field OperatorUser || true)
if [[ $operator != "$USER" && $EUID -ne 0 ]]; then
  interactive || fail "This user may not open Funnels yet. Run once: sudo tailscale set --operator=\$USER"
  echo "Letting $USER open Funnels without sudo (asks for your Linux password)..."
  sudo tailscale set --operator="$USER"
fi

# --- The server and the Funnel ------------------------------------------------------------------

if ss -ltn "sport = :$port" | grep -q LISTEN; then
  fail "Something already listens on port $port (an earlier server?). Stop it, or give another port."
fi

echo "Building the page..."
(cd frontend && npm run --silent build >/dev/null)
uv sync --quiet

# A default for a setting given neither here nor in .env (the server reads .env itself, and a
# setting exported here would hide the one there).
default() {
  [[ -n ${!1:-} ]] || grep -qs "^$1=" .env || export "$1=$2"
}
# The GitHub Pages front calls this server from https://<owner>.github.io.
pages_site() {
  local owner
  owner=$(git remote get-url origin 2>/dev/null | sed -nE 's#^.*github\.com[:/]([^/]+)/.*$#\1#p')
  [[ -n $owner ]] && printf 'https://%s.github.io' "${owner,,}"
}

export SHASHEETREADER_STATIC="$PWD/frontend/dist"
default MAX_UPLOAD_MB 500
default ALLOWED_ORIGINS "$(pages_site || true)"
# Funnel replaces X-Forwarded-For with the visitor's own address (checked 2026-12-26, a forged
# one included), so per-address limits can trust exactly that one entry.
export FORWARDED_HOPS=1
.venv/bin/shasheetreader-web --port "$port" &
server=$!
for _ in $(seq 60); do
  curl -fsS "http://127.0.0.1:$port/api/health" >/dev/null 2>&1 && break
  kill -0 "$server" 2>/dev/null || fail "The server stopped while starting; its messages are above."
  sleep 1
done

# The first time on a tailnet, Tailscale may print a link to allow Funnel or HTTPS and wait.
tailscale funnel --bg "$port" || fail "Tailscale would not open the Funnel; its message is above."
funnel=1
echo "Serving until Ctrl+C."
wait "$server"
