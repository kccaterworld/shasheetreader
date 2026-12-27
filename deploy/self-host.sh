#!/usr/bin/env bash
# Serve shasheetreader from this computer to the internet through Tailscale Funnel until Ctrl+C:
# builds the page, starts the server with an upload limit, opens the Funnel, and closes both on
# the way out. On a computer not set up yet it first fetches what the server needs (Audiveris,
# its OCR languages and the libraries its Java needs, after asking), then installs Tailscale
# (after asking), signs it in, and lets your Linux user open Funnels. Installing asks for your
# Linux password. uv and Node.js must be installed first: see deploy/self-hosting.md.
#
# Usage: deploy/self-host.sh [port]
#   port            where the server listens on this computer (default 8000)
#   MAX_UPLOAD_MB   largest upload in MB (default 500)
#   ALLOWED_ORIGINS the page's site allowed to use this server (default: the GitHub Pages site
#                   of this repository's owner, such as https://kccaterworld.github.io)
#   LOG_FILE        where the server's log is also kept, each line with its time (default
#                   logs/server.log; empty for none). It holds links to people's scores.
# Each may be set in the environment or in .env, as may the server's other settings.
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

# --- What the server needs, set up once per computer ------------------------------------------

arch=$(uname -m)
[[ $arch == x86_64 ]] || fail "Audiveris, which reads the scores, runs only on Intel or AMD (x86_64)
processors, and this computer's is $arch, so it can't host. See deploy/self-hosting.md."
command -v uv >/dev/null || fail "uv is not installed: see step 3 of deploy/self-hosting.md."
command -v node >/dev/null || fail "Node.js is not installed: see step 3 of deploy/self-hosting.md."
node -e 'const [a, b] = process.versions.node.split(".").map(Number);
         process.exit(a > 22 || (a === 22 && b >= 12) || (a === 20 && b >= 19) ? 0 : 1)' ||
  fail "Node.js $(node -v) is too old to build the page: see step 3 of deploy/self-hosting.md."

# Audiveris reads the scores. These are the Dockerfile's version and checksums.
AUDIVERIS_VERSION=5.11.0
AUDIVERIS_SHA256=f20113aaa33b3149ec8d6a09b2a7963360e65fafd92d69389987a85bbc3ec7a3
TESSDATA_SHA256=(
  "daa0c97d651c19fba3b25e81317cd697e9908c8208090c94c3905381c23fc047  eng.traineddata"
  "790fc854bc28655aa70a776e3e014548bd42e8811847b84a61c9e53ef0b0ea2c  lat.traineddata"
  "896b3b4956503ab9daa10285db330881b2d74b70d889b79262cc534b9ec699a4  deu.traineddata"
)
tessdata="$HOME/.config/AudiverisLtd/audiveris/tessdata"

# Where the server looks: AUDIVERIS_BIN, then tools/, then the PATH.
have_audiveris() {
  [[ -n ${AUDIVERIS_BIN:-} ]] || grep -qs '^AUDIVERIS_BIN=' .env ||
    [[ -x tools/audiveris/opt/audiveris/bin/Audiveris ]] ||
    command -v Audiveris >/dev/null || command -v audiveris >/dev/null
}
# Without its OCR languages Audiveris reads no part names and no lyrics.
have_ocr() { [[ -s $tessdata/eng.traineddata && -s $tessdata/lat.traineddata && -s $tessdata/deu.traineddata ]]; }

if ! have_audiveris || ! have_ocr; then
  what=()
  have_audiveris || what+=("Audiveris, which reads the scores (75 MB, into tools/)")
  have_ocr || what+=("its OCR languages (50 MB, into ~/.config/AudiverisLtd)")
  list=$(printf '%s and ' "${what[@]}")
  have_audiveris || command -v dpkg-deb >/dev/null ||
    fail "Unpacking Audiveris needs dpkg-deb: install your distribution's dpkg package and run this again."
  interactive || fail "Missing: ${list% and }. Run deploy/self-host.sh in a terminal to download it."
  echo "Missing: ${list% and }."
  [[ $(ask "Download now? [y/N]") == [yY]* ]] || fail "Nothing downloaded."
  if ! have_audiveris; then
    deb=tools/downloads/audiveris/Audiveris-$AUDIVERIS_VERSION-ubuntu24.04-x86_64.deb
    mkdir -p "$(dirname "$deb")"
    curl -fL --progress-bar -o "$deb.part" \
      "https://github.com/Audiveris/audiveris/releases/download/$AUDIVERIS_VERSION/${deb##*/}"
    echo "$AUDIVERIS_SHA256  $deb.part" | sha256sum -c --quiet - ||
      fail "The Audiveris download is not the expected file; nothing was installed."
    mv "$deb.part" "$deb"
    dpkg-deb -x "$deb" tools/audiveris
  fi
  if ! have_ocr; then
    mkdir -p "$tessdata"
    for line in "${TESSDATA_SHA256[@]}"; do
      sum=${line%% *} file=${line##* }
      curl -fL --progress-bar -o "$tessdata/$file.part" \
        "https://github.com/tesseract-ocr/tessdata/raw/4.1.0/$file"
      echo "$sum  $tessdata/$file.part" | sha256sum -c --quiet - ||
        fail "The OCR download $file is not the expected file; it was not installed."
      mv "$tessdata/$file.part" "$tessdata/$file"
    done
  fi
fi

# Audiveris's Java needs these even with no screen (the Dockerfile installs the same).
JAVA_PACKAGES="fontconfig fonts-dejavu-core libasound2t64 libx11-6 libxext6 libxi6 libxrender1 libxtst6"
missing=()
libs=$("$(command -v ldconfig || echo /sbin/ldconfig)" -p)
for lib in libX11.so.6 libXext.so.6 libXi.so.6 libXrender.so.1 libXtst.so.6 libasound.so.2 \
  libfontconfig.so.1; do
  grep -q "[[:space:]]$lib " <<<"$libs" || missing+=("$lib")
done
[[ -n $(fc-list 2>/dev/null | head -1) ]] || missing+=("a font")
if ((${#missing[@]})); then
  command -v apt-get >/dev/null || fail "Audiveris needs what this computer lacks (${missing[*]}).
Install your distribution's packages for them (on Ubuntu: $JAVA_PACKAGES) and run this again."
  interactive || fail "Audiveris needs what this computer lacks (${missing[*]}). Install it with:
  sudo apt-get install -y $JAVA_PACKAGES"
  echo "Audiveris needs what this computer lacks: ${missing[*]}."
  [[ $(ask "Install it now? It asks for your Linux password. [y/N]") == [yY]* ]] ||
    fail "Nothing installed."
  sudo apt-get update -qq
  # shellcheck disable=SC2086 # a list of package names
  sudo apt-get install -y $JAVA_PACKAGES
fi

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

# npm notes what it installed in node_modules/.package-lock.json; a newer lock file means new
# packages (after a git pull), and none means a fresh clone.
if [[ frontend/package-lock.json -nt frontend/node_modules/.package-lock.json ]]; then
  echo "Installing the page's packages..."
  (cd frontend && npm ci --no-audit --no-fund --loglevel=error)
fi
echo "Building the page..."
# Vite warns on every build that Verovio's import for Node is left out of the page: harmless.
(cd frontend && npm run --silent build 2>&1 >/dev/null |
  { grep -v "externalized for browser compatibility" || true; } >&2)
[[ -d .venv ]] || echo "Installing the server's Python and packages (the first time takes a few minutes)..."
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
# The terminal keeps only its last lines, and none once closed: this keeps the rest.
default LOG_FILE "$PWD/logs/server.log"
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
address=$(tailscale status --json 2>/dev/null |
  python3 -c "import sys, json; print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))" \
    2>/dev/null || true)
[[ -n $address ]] && echo "This computer's address, for the page's list of computers: https://$address"
echo "Serving until Ctrl+C."
wait "$server"
