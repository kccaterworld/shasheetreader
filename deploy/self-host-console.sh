#!/usr/bin/env bash
# Run self-host.sh under a small interactive supervisor. The original script remains responsible
# for setup, building, starting the server, and opening Funnel; this script controls its lifetime.
#
# Usage: deploy/self-host-console.sh [port]
#   start    start self-host.sh and its Funnel
#   stop     close Funnel and stop self-host.sh
#   pause    close Funnel but leave self-host.sh and the server running
#   restart  stop, then start again
#   status   show the supervisor and child status
#   logs     print the command for watching the child output in another terminal
#   help     show the commands
#   quit     stop everything and exit
set -euo pipefail
cd "$(dirname "$0")/.."

port=${1:-8000}
script="$PWD/deploy/self-host.sh"
console_log="$PWD/logs/self-host-console.log"
child=""
funnel=0

[[ -x $script ]] || {
  printf 'Cannot run %s: it is missing or not executable.\n' "$script" >&2
  exit 1
}

child_alive() {
  [[ -n $child ]] && kill -0 "$child" 2>/dev/null
}

close_funnel() {
  ((funnel)) || return 0

  tailscale funnel --https=443 off >/dev/null 2>&1 ||
    tailscale funnel reset >/dev/null 2>&1 ||
    true
  funnel=0
  echo "Funnel closed."
}

open_funnel() {
  ((funnel)) && return 0

  tailscale funnel --bg "$port"
  funnel=1
  echo "Funnel opened."
}

stop_child() {
  if child_alive; then
    kill "$child" 2>/dev/null || true
    wait "$child" 2>/dev/null || true
  fi
  child=""
}

stop_all() {
  close_funnel
  stop_child
}

start_child() {
  if child_alive; then
    if ((funnel)); then
      echo "self-host.sh is already running (PID $child)."
    else
      open_funnel
    fi
    return 0
  fi

  mkdir -p "$(dirname "$console_log")"
  echo "Starting self-host.sh; output is being appended to $console_log."
  # The normal setup should be completed by running self-host.sh once in a terminal. Redirecting
  # stdin prevents a background setup prompt from stealing commands from this console.
  "$script" "$port" >>"$console_log" 2>&1 < /dev/null &
  child=$!
  funnel=1
  echo "Started self-host.sh (PID $child)."
}

status() {
  if child_alive; then
    echo "self-host.sh: running (PID $child)"
  else
    echo "self-host.sh: stopped"
  fi
  if ((funnel)); then
    echo "Funnel: enabled by this console"
  else
    echo "Funnel: closed by this console"
  fi
  echo "Console log: $console_log"
}

help() {
  printf '%s\n' \
    'start    start self-host.sh and its Funnel' \
    'stop     close Funnel and stop self-host.sh' \
    'pause    close Funnel but leave the server running locally' \
    'restart  stop, then start again' \
    'status   show the supervisor and child status' \
    'logs     print the command for watching output in another terminal' \
    'help     show these commands' \
    'quit     stop everything and exit'
}

cleanup() {
  stop_all
}
trap cleanup EXIT
trap 'exit 130' INT TERM

echo "shasheetreader control console (port $port)"
echo "The existing setup must be complete; run deploy/self-host.sh once interactively if needed."
echo "Type 'help' for commands."

while true; do
  if ! read -r -p 'shasheetreader> ' command; then
    echo
    break
  fi

  case ${command,,} in
    start)
      start_child
      ;;
    stop)
      stop_all
      echo "Stopped."
      ;;
    pause)
      close_funnel
      echo "Paused: the server remains running locally."
      ;;
    restart)
      stop_all
      start_child
      ;;
    status)
      status
      ;;
    logs)
      printf 'In another terminal, run:\n  tail -F %s %s\n' "$console_log" "$PWD/logs/server.log"
      ;;
    help|\?)
      help
      ;;
    quit|exit)
      break
      ;;
    '')
      ;;
    *)
      echo "Unknown command: $command (try 'help')."
      ;;
  esac
done
