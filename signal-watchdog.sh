#!/bin/sh
# Runs inside the unprivileged API container; no Docker socket or host access.
set -eu
state="${SIGNAL_WATCHDOG_DIR:-/tmp/signal-watchdog}"
mkdir -p "$state"
request_restart() {
    echo "Signal API recovery: $1"
    if [ "${1:-}" = "" ]; then exit 1; fi
    if [ "$dry_run" != "yes" ]; then
        # S6 PID 1 gracefully terminates both Go API and signal-cli.
        kill -TERM 1
    fi
    exit 1
}
dry_run=no
[ "${1:-}" != "--dry-run" ] || dry_run=yes
if [ -f "$state/rpc-disconnected" ]; then
    request_restart "internal JSON-RPC connection lost (upstream #910)"
fi
if curl --fail --silent --max-time 10 "http://127.0.0.1:8080/v1/accounts" >/dev/null; then
    rm -f "$state/probe-count"
else
    count=0
    if [ -f "$state/probe-count" ]; then
        read -r count < "$state/probe-count" || count=0
    fi
    case "$count" in ''|*[!0-9]*) count=0 ;; esac
    count=$((count + 1))
    printf '%s\n' "$count" > "$state/probe-count"
    echo "Signal RPC probe failed ($count/5)"
    if [ "$count" -ge 5 ]; then
        request_restart "five failed RPC probes"
    fi
    exit 1
fi

# Optional fallback for silent upstream failures that produce no error log.
# Quiet accounts are normal; this is preventive recovery, not proof of failure.
# Only use fresh bot status, an empty queue, and a minimum API uptime.
interval="${SIGNAL_IDLE_RECOVERY_SECONDS:-21600}"
status="${SIGNAL_RECOVERY_FILE:-/recovery/receive-health}"
case "$interval" in ''|*[!0-9]*) interval=0 ;; esac
if [ "$interval" -gt 0 ] && [ -f "$status" ] && [ -f "$state/started" ]; then
    now=$(date +%s)
    read -r started < "$state/started" || started=0
    stamp=0 event=0 idle=0
    read -r stamp event idle < "$status" || idle=0
    case "$started:$stamp:$event:$idle" in *[!0-9:]*) exit 0 ;; esac
    if [ -n "$started" ] && [ -n "$stamp" ] && [ -n "$event" ] &&
       [ "$started" -gt 0 ] && [ "$idle" = 1 ] &&
       [ "$stamp" -le "$now" ] && [ "$((now - stamp))" -le 45 ] &&
       [ "$((now - started))" -ge "$interval" ] &&
       [ "$((now - event))" -ge "$interval" ]; then
        request_restart "preventive idle receive recovery"
    fi
fi
exit 0
