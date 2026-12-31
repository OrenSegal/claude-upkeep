#!/bin/bash
# Self-check for heavy. Uses its own lock directory and a fake osascript, never the real queue.
set -u
T=$(mktemp -d); export HEAVY_DIR="$T/q" HEAVY_DISK_POLL_S=1 HEAVY_MIN_GB=0
heavy="$(cd "$(dirname "$0")" && pwd)/heavy"; fails=0
mkdir "$T/bin"; printf '#!/bin/sh\necho hit >>"%s/banner"\n' "$T" >"$T/bin/osascript"; chmod +x "$T/bin/osascript"
export PATH="$T/bin:$PATH"
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi; }
job() { "$heavy" sh -c "echo start$1 >>$T/log; sleep .3; echo end$1 >>$T/log" 2>/dev/null; }

"$heavy" sleep 6 & sleep .7; for i in 1 2 3 4 5 6; do job $i & sleep .7; done; wait
want=$(for i in 1 2 3 4 5 6; do echo "start$i"; echo "end$i"; done)
check "one at a time, in arrival order" '[ "$(cat "$T/log")" = "$want" ]'

"$heavy" sh -c 'exit 7'; rc=$?
check "exit code passes through" '[ $rc = 7 ]'
check "arguments with spaces survive" '[ "$("$heavy" printf "%s|" "a b" "*")" = "a b|*|" ]'
check "stdin reaches the job" '[ "$(echo hi | "$heavy" cat)" = hi ]'
check "nested call does not deadlock" '[ "$("$heavy" "$heavy" echo in)" = in ]'

HEAVY_ALERT_S=1 "$heavy" sleep 3 2>"$T/err"
check "no alert once the job runs" '! grep -q ALERT "$T/err" && [ ! -e "$T/banner" ]'

HEAVY_MIN_GB=9999999 HEAVY_ALERT_S=1 "$heavy" touch "$T/ran" 2>"$T/err" & w=$!
sleep 4; kill $w; wait $w 2>/dev/null
check "low disk holds the job" '[ ! -e "$T/ran" ]'
check "long disk wait alerts once, with banner" '[ "$(grep -c ALERT "$T/err")" = 1 ] && [ -e "$T/banner" ]'

"$heavy" sleep 4 & h=$!; sleep .5
HEAVY_ALERT_S=1 "$heavy" true 2>"$T/err"; wait $h
check "long queue wait alerts and names the running job" 'grep -q "ALERT.*sleep 4" "$T/err"'

"$heavy" sleep 31.7 & h=$!; sleep .5; kill $h; wait $h 2>/dev/null
check "TERM stops the job too" '! pgrep -f "sleep 31.7" >/dev/null'
"$heavy" sleep 5.3 & h=$!; sleep .5; "$heavy" touch "$T/after" 2>/dev/null & w=$!
sleep .3; kill -9 $h; wait $h 2>/dev/null; sleep 1
check "kill -9 on the holder frees the queue" '[ -e "$T/after" ]'
"$heavy" sleep 3 & h=$!; sleep .3; "$heavy" touch "$T/ghost" 2>/dev/null & w=$!
sleep .3; kill $w; wait $w 2>/dev/null; "$heavy" true 2>/dev/null; wait $h
check "a cancelled waiter neither runs nor blocks" '[ ! -e "$T/ghost" ]'
"$heavy" sh -c "sleep 3; echo first >>$T/mid" & h=$!; sleep .5
"$heavy" true 2>/dev/null & w=$!; sleep .5; "$heavy" sh -c "echo third >>$T/mid" 2>/dev/null & n=$!
sleep .5; kill -9 $w; wait $w 2>/dev/null; pkill -P $w; wait $h $n
check "killing a middle waiter causes no overlap" '[ "$(tr "\n" " " <"$T/mid")" = "first third " ]'
echo "$fails failed"; exit $((fails > 0))
