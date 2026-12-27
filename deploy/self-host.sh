#!/usr/bin/env bash
# Serve shasheetreader from this computer to the internet through Tailscale Funnel until Ctrl+C:
# builds the page, starts the server with an upload limit, opens the Funnel, and closes both on
# the way out. See deploy/self-hosting.md.
#
# Usage: deploy/self-host.sh [port]
#   port            where the server listens on this computer (default 8000)
#   MAX_UPLOAD_MB   largest upload in MB (default 500); .env works as usual
#
# Once per computer, so Funnel can be opened without sudo:
#   sudo tailscale set --operator=$USER
set -euo pipefail
cd "$(dirname "$0")/.."

port=${1:-8000}
server=""
funnel=0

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

if ! tailscale status >/dev/null 2>&1; then
  echo "Tailscale is not running or not signed in; start it and run 'tailscale up' first." >&2
  exit 1
fi
if ss -ltn "sport = :$port" | grep -q LISTEN; then
  echo "Something already listens on port $port (an earlier server?). Stop it, or give another port." >&2
  exit 1
fi

echo "Building the page..."
(cd frontend && npm run --silent build >/dev/null)
uv sync --quiet

export SHASHEETREADER_STATIC="$PWD/frontend/dist"
export MAX_UPLOAD_MB="${MAX_UPLOAD_MB:-500}"
# Funnel replaces X-Forwarded-For with the visitor's own address (checked 2026-12-26, a forged
# one included), so per-address limits can trust exactly that one entry.
export FORWARDED_HOPS=1
.venv/bin/shasheetreader-web --port "$port" &
server=$!
for _ in $(seq 60); do
  curl -fsS "http://127.0.0.1:$port/api/health" >/dev/null 2>&1 && break
  if ! kill -0 "$server" 2>/dev/null; then
    echo "The server stopped while starting; its messages are above." >&2
    exit 1
  fi
  sleep 1
done

if ! tailscale funnel --bg "$port"; then
  cat >&2 <<EOF

Tailscale would not open the Funnel. If it said access was denied, run this once and try again:
  sudo tailscale set --operator=\$USER
EOF
  exit 1
fi
funnel=1
echo "Serving until Ctrl+C (uploads up to ${MAX_UPLOAD_MB} MB)."
wait "$server"
