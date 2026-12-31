#!/bin/bash
# SessionStart hook: tell Claude about this Mac's load, failed upkeep jobs and the build queue. Silent when all is well.
[[ "$(uname)" == Darwin ]] || exit 0
root="$(cd "$(dirname "$0")/.." && pwd)"
swap=$(sysctl -n vm.swapusage | sed -n 's/.*used = \([0-9]*\).*/\1/p')
half=$(($(sysctl -n hw.memsize) / 2097152))
if [[ "$swap" =~ ^[0-9]+$ ]] && ((swap > half)); then
  echo "Machine load: $swap MB swapped. Until it drops, start no simulators, run no builds in parallel and keep to 2 subagents."
fi
if [[ -x "$HOME/.local/bin/heavy" ]]; then
  echo "Build queue: prefix app builds, full test suites and renders with ~/.local/bin/heavy, for example '~/.local/bin/heavy npm run build'. Run it in the background with no timeout: it waits its turn. Run quick checks directly."
fi
"$root/upkeep" status 2>/dev/null | grep -E 'FAILED|NOT LOADED' | sed 's/^/Upkeep job needs attention, tell the user: /'
exit 0
