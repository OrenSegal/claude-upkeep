#!/bin/bash
# When this Mac swaps heavily, close Claude desktop sessions that sit idle, and stop old git fsmonitor daemons.
# Each idle session holds 150-200 MB. The app resumes a closed one from its transcript when you open it.
#   load-guard.sh             act, only if swap is above the limit
#   load-guard.sh --dry-run   print what it would do
# why swap: memory_pressure read 31% free, and the kernel level read normal, with 14.8 GB swapped.
set -uo pipefail

IDLE_MIN="${LOAD_GUARD_IDLE_MIN:-300}"
SESSIONS_DIR="${LOAD_GUARD_SESSIONS_DIR:-$HOME/.claude/sessions}"
DRY=0

log() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
act() { if ((DRY)); then log "dry-run: $*"; else "$@"; fi; }
swap_used_mb() { sysctl -n vm.swapusage | sed -n 's/.*used = \([0-9]*\).*/\1/p'; }
swap_limit_mb() { echo "${LOAD_GUARD_SWAP_MB:-$(($(sysctl -n hw.memsize) / 2097152))}"; }  # half of the RAM
process_tree() { ps -Axww -o pid=,ppid=,command=; }

stop_old_git_daemons() {
  local pids
  pids="$(ps -Axww -o pid=,etime=,command= | awk '/git fsmonitor--daemon run/ && !/awk/ {
    n = split($2, t, /[-:]/); if (n == 4 || (n == 3 && t[1] + 0 >= 6)) print $1 }')"
  [[ -n "$pids" ]] || return 0
  log "git daemons older than 6 h: $(wc -l <<<"$pids" | tr -d ' ')"
  # shellcheck disable=SC2086
  act kill $pids
}

# why: a child that is not a known helper counts as work, so an unknown child keeps its session open.
session_is_free() {
  awk -v root="$1" '
    { pid = $1; parent[pid] = $2; $1 = ""; $2 = ""; cmd[pid] = $0 }
    END {
      if (cmd[root] !~ /\/claude( |$)/) exit 1
      for (p in parent) {
        for (q = parent[p]; q != root && q in parent && q != parent[q]; q = parent[q]) {}
        if (q != root) continue
        if (cmd[p] ~ /shell-snapshots/) exit 1
        if (cmd[p] !~ /browse mcp|[-\/]mcp([@ ]|$)|protocol\.ext\.allow=never/) exit 1
      }
    }' <<<"$2"
}

stop_idle_sessions() {
  local file pid state since tree cutoff
  tree="$(process_tree)"
  cutoff=$((($(date +%s) - IDLE_MIN * 60) * 1000))
  for file in "$SESSIONS_DIR"/*.json; do
    [[ -e "$file" ]] || continue
    [[ "$(plutil -extract entrypoint raw "$file" 2>/dev/null)" == claude-desktop ]] || continue
    state="$(plutil -extract status raw "$file" 2>/dev/null)"
    since="$(plutil -extract statusUpdatedAt raw "$file" 2>/dev/null)"
    pid="$(plutil -extract pid raw "$file" 2>/dev/null)"
    [[ "$state" == idle && "$since" =~ ^[0-9]+$ && "$pid" =~ ^[0-9]+$ ]] || continue
    ((since < cutoff)) || continue
    session_is_free "$pid" "$tree" || continue
    log "idle Claude session: $(plutil -extract name raw "$file" 2>/dev/null) ($pid)"
    act kill "$pid"
  done
}

main() {
  case "${1:-}" in '') ;; --dry-run) DRY=1 ;; *) echo "usage: load-guard.sh [--dry-run]" >&2; return 64 ;; esac
  local used limit; used="$(swap_used_mb)" limit="$(swap_limit_mb)"
  [[ "$used" =~ ^[0-9]+$ && "$limit" =~ ^[0-9]+$ ]] || { log "cannot read swap use"; return 1; }
  ((DRY)) && log "swap $used MB, limit $limit MB"
  ((used > limit)) || return 0
  stop_old_git_daemons
  stop_idle_sessions
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
