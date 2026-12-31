#!/bin/zsh
# Self-test for nightly-backup.sh. Uses a fake home folder and a throwaway disk image, never real files.
set -u
script="${0:A:h}/nightly-backup.sh"
t=${$(mktemp -d):A}; export TMPDIR="$t"; fails=0; dev=""
export HOME="$t/home" ALERTS="$t/alerts" PATH="$t/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
trap '[[ -n $dev ]] && hdiutil detach -quiet -force $dev; rm -r -f "$t"' EXIT
mkdir -p "$t/bin" "$HOME"; : > "$ALERTS"
# Fake osascript records the alert; fake date lets the test pick the weekday.
print '#!/bin/zsh\nprint -r -- "${@[-2]} | ${@[-1]}" >> "$ALERTS"' > "$t/bin/osascript"
print '#!/bin/zsh\n[[ "$*" == +%u ]] && { print ${DOW:-3}; exit; }\nexec /bin/date "$@"' > "$t/bin/date"
chmod +x "$t/bin/"*

ok() { if eval "$2"; then print "ok    $1"; else print "FAIL  $1"; (( fails++ )); fi; }
run() { : > "$ALERTS"; "$script" "$@" > "$t/out" 2>&1; rc=$?; sleep 0.3; }
alert() { grep -q "$1" "$ALERTS"; }
state="$HOME/.local/state/nightly-backup"

# --- fake home
work="$HOME/code/my app"; mkdir -p "$work" "$HOME/.claude/projects/p one"
print 'KEY=fake' > "$work/.env"; print 'KEY=fake2' > "$HOME/code/.env.local"
print '{"a":1}' > "$HOME/.claude/projects/p one/s.jsonl"
git init -q -b main "$work"; (cd "$work"; print hi > a; git add a; git commit -qm one
  print stash1 > a; git stash -q; print stash2 > a; git stash -q
  git worktree add -q -b side "$HOME/code/wt"; git worktree add -q --detach "$HOME/code/det"
  cd "$HOME/code/det"; print d > d; git add d; git commit -qm detached)
git init -q "$HOME/code/empty"
git init -q --bare "$t/remote.git"; git -C "$t/remote.git" config uploadpack.allowFilter true
(cd "$work"; for i in 1 2 3; do git commit -q --allow-empty -m "r$i"; done; git push -q "$t/remote.git" main)
git -C "$t/remote.git" symbolic-ref HEAD refs/heads/main
git clone -q "file://$t/remote.git" "$HOME/code/pushed"
git clone -q --depth 2 "file://$t/remote.git" "$HOME/code/shallow"
git clone -q --filter=blob:none "file://$t/remote.git" "$HOME/code/partial"
for r in shallow partial; do (cd "$HOME/code/$r"; print $r > n; git add n; git commit -qm $r); done

# --- drive states
run;             ok "not enrolled: tells me"          '(( rc )) && alert "No backup drive is set up"'
hdiutil create -quiet -size 2g -type SPARSE -fs APFS -volname nbtest-plain-$$ "$t/d"
dev=$(hdiutil attach -nobrowse "$t/d.sparseimage" 2>/dev/null | awk '/GUID_partition/ {print $1; exit}')
plain=$(hdiutil info | awk -F'\t' '/nbtest-plain-'$$'/ {print $NF; exit}')
cont=$(diskutil info "$plain" | awk '/Part of Whole/ {print $NF}')
diskutil quiet apfs addVolume $cont APFS nbtest-enc-$$ -passphrase test-only
enc=/Volumes/nbtest-enc-$$; B="$enc/nightly-backup"
run enroll "$plain"; ok "unencrypted drive refused"   '(( rc )) && grep -q "not an encrypted" "$t/out" && [[ ! -e "$state/drive-uuid" ]]'
run enroll "$enc";   ok "encrypted drive accepted"    '(( rc == 0 ))'
diskutil quiet apfs lockVolume "$enc"
run;             ok "locked drive: tells me"          '(( rc )) && alert "locked"'
DOW=7 run;       ok "Sunday, no drive: says test did not run" '(( rc )) && alert "restore test did not run"'
diskutil quiet apfs unlockVolume nbtest-enc-$$ -passphrase test-only
[[ -d "$enc" ]] || { print "SETUP FAILED: macOS did not unlock the test image, rerun"; exit 1; }

# --- backup
run
ok "first run is clean and proves a restore"   '(( rc == 0 )) && alert "Backup works" && ! alert "problems"'
ok "env files copied, spaces in path"          'cmp -s "$work/.env" "$B/env$work/.env" && [[ -f "$B/env$HOME/code/.env.local" ]]'
ok "logs copied"                               'cmp -s "$HOME/.claude/projects/p one/s.jsonl" "$B/logs$HOME/.claude/projects/p one/s.jsonl"'
m="$B/repos$work/.git.mirror"
ok "worktrees share one mirror"                '[[ $(find "$B/repos" -name "*.mirror" -prune -print | wc -l) -eq 2 ]]'
ok "all branches saved"                        'git -C "$m" rev-parse -q --verify side >/dev/null'
ok "both stashes and detached commit saved"    'for s in $(git -C "$work" rev-list -g refs/stash) $(git -C "$HOME/code/det" rev-parse HEAD); do git -C "$m" cat-file -e $s || return 1; done'
ok "fully pushed repo skipped"                 '[[ ! -e "$B/repos$HOME/code/pushed/.git.mirror" ]]'
ok "mirror clones with full history"           'git clone -q "$m" "$t/c1" && [[ $(git -C "$t/c1" log --oneline | wc -l) -eq 4 ]]'
ok "shallow repo restores"                     'git clone -q "file://$B/repos$HOME/code/shallow/.git.mirror" "$t/c2" && [[ $(cat "$t/c2/n") == shallow ]]'
ok "partial repo bundle restores"              'git clone -q "$t/remote.git" "$t/c3" && git -C "$t/c3" fetch -q "$B/repos$HOME/code/partial/.git.bundle" main:got && [[ $(git -C "$t/c3" show got:n) == partial ]]'

run;             ok "weekday after a good test: quiet" '(( rc == 0 )) && [[ ! -s "$ALERTS" ]]'
git config --global fetch.prune true; git -C "$HOME/code/wt" checkout -q --detach; git -C "$work" branch -qD side
run;             ok "branch deleted locally stays in backup" '(( rc == 0 )) && git -C "$m" rev-parse -q --verify side >/dev/null'
touch -t 202601010000 "$state/last-verified"
run;             ok "missed Sunday is made up"        'alert "Backup works"'

# --- restore test. Leaving one kind on the drive pins the random pick.
mkdir "$enc/aside"; only() { mv "$enc/aside/"* "$B/" 2>/dev/null; for k in env logs repos; do [[ $k == $1 ]] || mv "$B/$k" "$enc/aside/"; done; }
only repos
for i in {1..6}; do run verify; (( rc )) && break; done
ok "repo restores pass (6 random picks)"       '(( rc == 0 ))'
pack=$(find "$m" -name '*.pack' -o -path '*/objects/??/*' -type f | head -1); find "$B/repos" -name '*.bundle' -delete
mv "$B/repos$HOME/code/shallow" "$t/"
for f in $(find "$m/objects" -type f | sed 's/ /?/g'); do f=(${~f}); chmod u+w "$f"; printf 'XXXX' | dd of="$f" bs=1 seek=20 conv=notrunc 2>/dev/null; done
run verify;      ok "damaged repo backup: BROKEN"     '(( rc )) && alert "BROKEN"'
only logs; l="$B/logs$HOME/.claude/projects/p one/s.jsonl"
run verify;      ok "log restore passes"              '(( rc == 0 ))'
print '{"a":2}' > "$l"; touch -r "$HOME/.claude/projects/p one/s.jsonl" "$l"
run verify;      ok "one changed byte, same size and date: BROKEN" '(( rc )) && alert "BROKEN"'
print more >> "$HOME/.claude/projects/p one/s.jsonl"
run verify;      ok "original edited since: no false alarm" 'alert "NOT proven" && ! alert "BROKEN"'
ok "no restored copies left behind"            'grep -q "mktemp -d .*/nightly-backup.XXXXXX" "$script" && [[ -z $(print $t/nightly-backup.*(N)) ]]'
hdiutil detach -quiet -force $dev && dev=""
run;             ok "enrolled drive unplugged: tells me" '(( rc )) && alert "not plugged in"'

print; (( fails )) && { print "$fails FAILED"; cat "$state/backup.log"; exit 1; }; print "all passed"
