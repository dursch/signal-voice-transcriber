#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export SIGNAL_WATCHDOG_DIR="$tmp/state"
export SIGNAL_RECOVERY_FILE="$tmp/status"
export SIGNAL_IDLE_RECOVERY_SECONDS=60
mkdir -p "$SIGNAL_WATCHDOG_DIR" "$tmp/bin"
cat > "$tmp/bin/curl" <<'EOF'
#!/bin/sh
exit "${MOCK_CURL_EXIT:-0}"
EOF
chmod +x "$tmp/bin/curl"
export PATH="$tmp/bin:$PATH"
probe() { sh signal-watchdog.sh --dry-run; }
expect_recovery() {
    if output=$(probe); then echo "Expected recovery: $1" >&2; exit 1; fi
    echo "$output" | grep -F "$1"
}
probe
printf '%s\n' 'time="example" level=warning msg="Unrelated warning"' |
    bash signal-api-run.sh --filter >/dev/null
probe
printf '%s\n' 'time="example" level=error msg="Lost connection to signal-cli...attempting to reconnect ( EOF )"' |
    bash signal-api-run.sh --filter >/dev/null
expect_recovery "internal JSON-RPC connection lost"
rm "$SIGNAL_WATCHDOG_DIR/rpc-disconnected"
now=$(date +%s)
echo "$((now - 120))" > "$SIGNAL_WATCHDOG_DIR/started"
echo "$now $((now - 120)) 0" > "$SIGNAL_RECOVERY_FILE"
probe
echo "$((now - 90)) $((now - 120)) 1" > "$SIGNAL_RECOVERY_FILE"
probe
echo "$now $((now - 120)) 1" > "$SIGNAL_RECOVERY_FILE"
expect_recovery "preventive idle receive recovery"
echo "$now" > "$SIGNAL_WATCHDOG_DIR/started"
probe
export SIGNAL_IDLE_RECOVERY_SECONDS=0 MOCK_CURL_EXIT=1
for n in 1 2 3 4; do
    if output=$(probe); then exit 1; fi
    echo "$output" | grep -F "($n/5)"
done
expect_recovery "five failed RPC probes"
