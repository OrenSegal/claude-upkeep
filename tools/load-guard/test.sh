#!/bin/bash
# Self-check for load-guard.sh: fake sessions, fake process list and a fake kill. Stops nothing real.
T=$(mktemp -d); trap 'rm -r -f "$T"' EXIT; fails=0
export LOAD_GUARD_SESSIONS_DIR="$T" LOAD_GUARD_SWAP_MB=100
# shellcheck source=/dev/null
source "$(dirname "$0")/load-guard.sh"
swap=200; swap_used_mb() { echo "$swap"; }
kill() { echo "$*" >>"$T/killed"; }
stop_old_git_daemons() { :; }
c=/x/MacOS/claude
process_tree() { printf '%s\n' "11 1 $c" "12 1 $c" "13 1 $c" "14 1 $c" "15 1 $c" "16 1 /bin/ls" "111 11 node my-mcp" "121 12 node build.js"; }
now=$(date +%s)
session() { printf '{"pid":%s,"status":"%s","statusUpdatedAt":%s000,"entrypoint":"%s","name":"s"}' "$1" "$2" $((now - $3 * 60)) "$4" >"$T/$1.json"; }
session 11 idle 400 claude-desktop   # free: only an MCP helper below it
session 12 idle 400 claude-desktop   # a build runs below it
session 13 busy 400 claude-desktop
session 14 idle 10 claude-desktop
session 15 idle 400 cli
session 16 idle 400 claude-desktop   # the pid now belongs to another program
check() { if [[ "$(cat "$T/killed" 2>/dev/null)" == "$2" ]]; then echo "ok   $1"; else echo "FAIL $1"; fails=1; fi; }
main --dry-run >/dev/null; check "dry run stops nothing" ""
DRY=0 swap=50; main; check "low swap stops nothing" ""
swap=200; main >/dev/null; check "stops only the long idle, free desktop session" 11
exit $fails
