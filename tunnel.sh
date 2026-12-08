#!/usr/bin/env bash
# Opens an ngrok tunnel to the dashboard and prints the public link.
#
#   ./tunnel.sh          start (or reuse) the tunnel and print its link
#   ./tunnel.sh stop     close it
#   ./tunnel.sh status   print the link if it is open
#
# From the laptop:  ssh user@your-server services/bambulab-capture-assistant/tunnel.sh
#
# The dashboard has no login of its own, and anyone with the link could change settings
# or delete jobs. Set TUNNEL_AUTH="user:password" (password 8+ characters) to make the
# link ask for a username and password:
#   TUNNEL_AUTH='me:a-long-password' ./tunnel.sh
set -euo pipefail

PORT="${PORT:-1060}"
TUNNEL_AUTH="${TUNNEL_AUTH:-}"
DIR="$(cd "$(dirname "$0")" && pwd)"
STATE="$DIR/.tunnel"
LOG="$STATE/ngrok.log"
PIDFILE="$STATE/ngrok.pid"
mkdir -p "$STATE"

running() { [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; }
link() { { grep -o '"url":"https://[^"]*"' "$LOG" 2>/dev/null || true; } | tail -1 | cut -d'"' -f4; }

case "${1:-start}" in
  stop)
    if running; then kill "$(cat "$PIDFILE")"; echo "Tunnel closed."; else echo "No tunnel running."; fi
    rm -f "$PIDFILE"
    exit 0 ;;
  status)
    if running && [ -n "$(link)" ]; then echo "$(link)"; else echo "No tunnel running."; exit 1; fi
    exit 0 ;;
  start) ;;
  *) echo "usage: $0 [start|stop|status]" >&2; exit 2 ;;
esac

if running && [ -n "$(link)" ]; then
  echo "Tunnel already open: $(link)"
  exit 0
fi

if ! curl -s -m 5 -o /dev/null "http://127.0.0.1:$PORT/"; then
  echo "The dashboard is not answering on port $PORT; start it first (docker-compose up -d)." >&2
  exit 1
fi

args=(http "$PORT" --log stdout --log-format json)
if [ -n "$TUNNEL_AUTH" ]; then
  pass="${TUNNEL_AUTH#*:}"
  if [ "$pass" = "$TUNNEL_AUTH" ] || [ "${#pass}" -lt 8 ]; then
    echo "TUNNEL_AUTH must be user:password, with a password of 8 or more characters (ngrok's rule)." >&2
    exit 2
  fi
  args+=(--basic-auth "$TUNNEL_AUTH")
else
  echo "Warning: no TUNNEL_AUTH set, so anyone with the link can use the dashboard." >&2
fi

: > "$LOG"
nohup setsid ngrok "${args[@]}" > "$LOG" 2>&1 < /dev/null &
echo $! > "$PIDFILE"

for _ in $(seq 1 30); do
  url="$(link)"
  if [ -n "$url" ]; then
    echo "Dashboard: $url"
    exit 0
  fi
  if ! running; then break; fi
  sleep 0.5
done

echo "ngrok did not start. Its log ($LOG):" >&2
tail -5 "$LOG" >&2
rm -f "$PIDFILE"
exit 1
