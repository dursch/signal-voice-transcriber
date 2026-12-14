#!/command/with-contenv bash
# Replacement for the upstream 0.102 S6 signal-api run script.
# Preserve the original invocation and PID; detect loss of the internal
# JSON-RPC connection before the stale manual subscription can stay cached.
set -eu
state="${SIGNAL_WATCHDOG_DIR:-/tmp/signal-watchdog}"
mkdir -p "$state"
filter() {
    awk -v marker="$state/rpc-disconnected" '
        { print; fflush() }
        /level=error msg="Lost connection to signal-cli/ {
            print "internal RPC disconnected" > marker
            close(marker)
        }
    '
}
if [ "${1:-}" = "--filter" ]; then
    filter
    exit 0
fi
rm -f "$state/rpc-disconnected" "$state/probe-count"
date +%s > "$state/started"
exec signal-cli-rest-api -signal-cli-config="${SIGNAL_CLI_CONFIG_DIR}" > >(filter) 2>&1
