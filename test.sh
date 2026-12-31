#!/bin/bash
# Self-check for ./upkeep and the session-start hook: throwaway home folder and a fake launchctl.
# The tools have their own tests: ./upkeep test
cd "$(dirname "$0")" || exit 1
T=$(mktemp -d); trap 'rm -r -f "$T"' EXIT; fails=0
export T HOME="$T/home dir"; mkdir -p "$T/bin" "$HOME"
cat >"$T/bin/launchctl" <<'F'
#!/bin/bash
echo "$*" >>"$T/calls"
name=$(basename "${!#}" .plist)
case $1 in
  print) [[ -e "$T/loaded.$name" ]] && echo "	last exit code = $(cat "$T/loaded.$name")" ;;
  bootout) rm "$T/loaded.$name" ;;
  bootstrap) echo 0 >"$T/loaded.$name" ;;
esac
F
chmod +x "$T/bin/launchctl"; export PATH="$T/bin:$PATH"
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; cat "$T/out"; fails=$((fails + 1)); fi; }
run() { : >"$T/calls"; ./upkeep "$@" >"$T/out" 2>&1 </dev/null; rc=$?; }
pick() { : >"$T/calls"; expect -c 'log_user 1; spawn ./upkeep install; expect "none: "; send "'"$1"'\r"; expect eof; exit [lindex [wait] 3]' >"$T/out" 2>&1; rc=$?; }
boots() { grep -c '^boot' "$T/calls"; }
bin="$HOME/.local/bin" jobs="$HOME/Library/LaunchAgents" reaper="$HOME/Library/LaunchAgents/com.orensegal.agent-reaper.plist"

run install; check "no names and no terminal: asks for names" '[ $rc = 64 ] && [ ! -e "$bin" ]'
run install nope; check "unknown tool refused" '[ $rc = 64 ] && grep -q "No tool called" "$T/out"'
pick ""; check "menu: Enter installs nothing" '[ $rc = 0 ] && [ ! -e "$bin" ]'
pick "2 99"; check "menu: a wrong number installs nothing" '[ $rc = 64 ] && [ ! -e "$bin" ]'
pick "2"; check "menu: installs only the picked tool" '[ $rc = 0 ] && [ "$(ls "$bin")" = heavy ] && [ ! -e "$jobs" ]'
run install agent-reaper; check "one job installed and loaded" '[ $rc = 0 ] && [ "$(ls "$jobs")" = com.orensegal.agent-reaper.plist ] && [ "$(boots)" = 1 ]'
check "home path filled in, log folder made" '! grep -q @HOME@ "$reaper" && grep -q "$HOME/.local" "$reaper" && [ -d "$HOME/.local/state/agent-reaper" ]'
run install agent-reaper; check "same version again: job not reloaded" '[ $rc = 0 ] && [ "$(boots)" = 0 ]'
run status; check "status: all well" '[ $rc = 0 ] && grep -q "agent-reaper *ok" "$T/out" && grep -q "load-guard *not installed" "$T/out"'
echo 1 >"$T/loaded.com.orensegal.agent-reaper"
run status; check "status: a failed job" '[ $rc = 1 ] && grep -q "FAILED, exit code 1" "$T/out"'
hooks/session-start.sh >"$T/out"; check "hook reports it and mentions heavy" 'grep -q "needs attention.*agent-reaper" "$T/out" && grep -q "Build queue" "$T/out"'
echo '# mine' >>"$bin/heavy"
run install heavy; check "an edited file is not overwritten" '[ $rc != 0 ] && grep -q "# mine" "$bin/heavy"'
run uninstall heavy; check "nor removed" '[ $rc = 0 ] && [ -e "$bin/heavy" ]'
run install --force heavy; check "--force replaces it and keeps .bak" '[ $rc = 0 ] && ! grep -q "# mine" "$bin/heavy" && grep -q "# mine" "$bin/heavy.bak"'
echo '<!-- x -->' >>"$reaper"
run install --force agent-reaper; check "changed job definition is reloaded" '[ $rc = 0 ] && [ "$(boots)" = 2 ]'
run install all; check "all" '[ $rc = 0 ] && [ "$(ls "$jobs" | grep -vc bak)" = 5 ]'
run uninstall all; check "uninstall removes jobs and files" '[ $rc = 0 ] && [ -z "$(find "$jobs" "$bin" "$HOME/.local/share" -type f ! -name "*.bak")" ] && [ -z "$(ls "$T" | grep loaded)" ]'
echo "$fails failed"; exit $((fails > 0))
