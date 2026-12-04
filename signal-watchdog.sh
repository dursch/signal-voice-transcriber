#!/bin/sh
# This runs inside the non-root Signal API container. No Docker socket,
# host PID namespace or additional capabilities are required.
# The endpoint performs an actual signal-cli listAccounts RPC in JSON-RPC mode.
set -eu
state=/tmp/signal-rpc-watchdog-count
if curl --fail --silent --max-time 10 "http://127.0.0.1:8080/v1/accounts" >/dev/null; then
    rm -f "$state"
    exit 0
fi
count=0
if [ -f "$state" ]; then
    read -r count < "$state" || count=0
fi
case "$count" in ''|*[!0-9]*) count=0 ;; esac
count=$((count + 1))
printf '%s\n' "$count" > "$state"
echo "Signal RPC probe failed ($count/5)"
if [ "$count" -ge 5 ]; then
    rm -f "$state"
    echo "Requesting graceful Signal API shutdown for Docker restart"
    kill -TERM 1
fi
exit 1
