#!/bin/zsh
# Copy .env files, repos with unpushed commits and agent session logs to an encrypted drive.
#   nightly-backup.sh enroll /Volumes/NAME   remember which drive to use (once)
#   nightly-backup.sh                        back up; on Sundays also restore one random file and compare
#   nightly-backup.sh verify                 only the restore test
# Nothing is ever deleted from ~ and nothing is written to a drive that is not encrypted.
# Restore a repo: git clone <drive>/nightly-backup/repos/<path>.mirror
# Restore a .bundle: clone the project from its remote, then git fetch <file>.bundle 'refs/heads/*:refs/heads/*'
setopt extended_glob null_glob pipe_fail
zmodload zsh/system
umask 077
unset GIT_DIR GIT_WORK_TREE

STATE="$HOME/.local/state/nightly-backup"
mkdir -p "$STATE"; touch "$STATE/lock"
LOG="$STATE/backup.log"
LOG_DIRS=(
  "$HOME/.claude/projects"
  "$HOME/Library/Application Support/Claude/claude-code-sessions"
  "$HOME/Library/Application Support/Claude/local-agent-mode-sessions"
  "$HOME/.local/share/opencode"
)
problems=()

log() { print -r -- "$(date '+%F %T') $*" >> "$LOG"; [[ -t 1 ]] && print -r -- "$*"; return 0; }

# Stays on screen until dismissed (20 h at most), because this runs while nobody is looking.
# System Events shows it in front; a plain osascript alert opens hidden behind full-screen apps, so it is only the fallback.
tell() {
  log "$1: $2"
  local show='display alert (item 1 of argv) message (item 2 of argv) giving up after 72000'
  { osascript -e 'on run argv' -e 'with timeout of 73000 seconds' -e 'tell application "System Events"' -e activate \
      -e "$show" -e 'end tell' -e 'end timeout' -e 'end run' "$1" "$2" ||
    osascript -e 'on run argv' -e "$show" -e 'end run' "$1" "$2" } >/dev/null 2>>"$LOG" &!
}

field() { print -r -- "$info" | plutil -extract "$1" raw -o - - 2>/dev/null; }

# Sets $drive to the mount point, or $why to the reason it cannot be used.
find_drive() {
  local uuid; uuid=$(cat "$STATE/drive-uuid" 2>/dev/null)
  [[ -n $uuid ]] || { why="No backup drive is set up yet. Plug it in and run: nightly-backup.sh enroll /Volumes/NAME"; return 1; }
  info=$(diskutil info -plist "$uuid" 2>/dev/null) && [[ $(field VolumeUUID) == $uuid ]] || { why="The backup drive is not plugged in."; return 1; }
  drive=$(field MountPoint)
  [[ -n $drive ]] || { why="The backup drive is plugged in but locked or not mounted. Unlock it in Finder or Disk Utility."; return 1; }
  [[ $(field FileVault) == true ]] || { why="The backup drive is no longer encrypted, so nothing was copied."; return 1; }
}

enroll() {
  info=$(diskutil info -plist "$1") || { print -u2 "Not a mounted volume: $1"; return 1; }
  [[ $(field MountPoint) == /Volumes/* ]] || { print -u2 "Not an external volume: $1"; return 1; }
  [[ $(field FileVault) == true ]] || { print -u2 "$1 is not an encrypted APFS volume. Refusing to put secrets on it."; return 1; }
  field VolumeUUID > "$STATE/drive-uuid"
  print "Using $1 for backups."
}

copy() { rsync "$@" 2>> "$LOG" || { sleep 5; rsync "$@" 2>> "$LOG"; }; }  # retry: live logs can vanish mid-copy

backup_repo() {  # $1 = the shared .git directory
  local common="$1" out="$dest/repos$1" sha n
  local -aU wip; local -a refs
  # Stashes and detached worktrees are commits no branch points to.
  wip=( ${(f)"$(git --git-dir="$common" worktree list --porcelain | awk '/^HEAD/ && $2 !~ /^0+$/ {print $2}'
                git --git-dir="$common" rev-list -g refs/stash -- 2>/dev/null)"} )
  n=$(git --git-dir="$common" rev-list --count --branches $wip --not --remotes --) || return 1
  (( n )) || return 0
  mkdir -p "${out:h}"
  if git --git-dir="$common" config --get-regexp '^remote\..*\.promisor$' true >/dev/null; then
    # shortcut: a partial clone lacks old files, so save only unpushed branches; restoring needs the remote too.
    (( $(git --git-dir="$common" rev-list --count $wip --not --branches --remotes --) )) &&
      problems+=("$common: stashes or detached commits not saved (partial clone)")
    (( $(git --git-dir="$common" rev-list --count --branches --not --remotes --) )) || return 0
    git --git-dir="$common" bundle create -q "$out.bundle.tmp" --branches --not --remotes && mv "$out.bundle.tmp" "$out.bundle"
    return
  fi
  if [[ ! -f "$out.mirror/HEAD" ]]; then
    git init -q --bare --template= "$out.mirror" || return 1
    git -C "$out.mirror" config gc.auto 0  # never drop commits from the backup
  fi
  for sha in $wip; do refs+=("+${sha}:refs/wip/${sha}"); done
  # shortcut: deleted branches stay in the backup, so replacing branch "a" with "a/b" fails with an alert; delete the old ref in the mirror then.
  git -C "$out.mirror" fetch -q --no-prune --no-tags --update-shallow --no-write-fetch-head "$common" '+refs/heads/*:refs/heads/*' $refs
}

backup() {
  local f common; local -a found envs; local -aU repos
  local errs="$STATE/find-errors"
  touch "$dest/last-start"
  log "backup started to $dest"

  found=( ${(0)"$(find "$HOME" \( -path "$HOME/Library" -o -path "$HOME/.Trash" -o -path "$HOME/.cache" -o -path "$HOME/.pub-cache" \
      -o -path "$HOME/Pictures" -o -path "$HOME/Music" -o -path "$HOME/Movies" \
      -o -name node_modules -o -name _work -o -name .build -o -name .venv \) -prune \
    -o -name .git -print0 -prune -o -type f -name '.env*' -print0 2> "$errs")"} )
  f=$(grep -m1 'Operation not permitted' "$errs") && problems+=("macOS blocked a folder ($f). Give /bin/zsh Full Disk Access.")

  for f in $found; do
    if [[ ${f:t} != .git ]]; then envs+=("$f"); continue; fi
    common=$(git -C "${f:h}" rev-parse --path-format=absolute --git-common-dir 2>> "$LOG") && repos+=("$common") || log "skipped, not a working repo: $f"
  done

  mkdir -p "$dest/env" "$dest/logs" "$dest/repos"
  if (( $#envs )); then
    print -rl -- $envs | copy_list || problems+=("some .env files were not copied")
  else problems+=("found no .env files at all"); fi

  (( $#repos )) || problems+=("found no git repos at all")
  for common in $repos; do backup_repo "$common" 2>> "$LOG" || problems+=("repo not saved: $common"); done

  for f in $LOG_DIRS; do
    [[ -d $f ]] || continue
    copy -aR "$f" "$dest/logs/" || problems+=("session logs not fully copied: $f")
  done
  [[ -d $LOG_DIRS[1] ]] || problems+=("no Claude session logs at $LOG_DIRS[1]")
  log "backup finished: $#envs env files, $#repos repos checked, $#problems problems"
}

copy_list() { local list="$STATE/env-list"; cat > "$list"; copy -a --files-from="$list" / "$dest/env/"; }

pick() { local i=$(jot -r 1 1 $#); REPLY="${@[i]}"; }

# Restore one random item. Returns 0 = matches, 1 = broken, 2 = original changed since, cannot compare.
try_restore() {
  local kind item src ref got
  local -a kinds items
  for kind in env logs repos; do [[ -n $(ls -A "$dest/$kind" 2>/dev/null) ]] && kinds+=($kind); done
  (( $#kinds )) || { what="nothing: the backup is empty"; return 1; }
  pick $kinds; kind=$REPLY  # by kind first, or the thousands of logs would always win

  if [[ $kind != repos ]]; then
    items=( ${(0)"$(find "$dest/$kind" -type f -print0)"} ); (( $#items )) || return 2
    pick $items; item=$REPLY; src="${item#$dest/$kind}"; what=$src
    [[ -f $src ]] || return 2
    cp "$item" "$tmp/file" 2>> "$LOG" || return 1
    cmp -s "$tmp/file" "$src" && return 0
    [[ $src -nt "$dest/last-start" || ! -f $src ]] && return 2
    return 1
  fi

  items=( ${(0)"$(find "$dest/repos" \( -name '*.mirror' -prune -o -name '*.bundle' \) -print0)"} ); (( $#items )) || return 2
  pick $items; item=$REPLY; src="${${item#$dest/repos}%.(mirror|bundle)}"
  [[ -d $src ]] || return 2
  rm -r -f "$tmp/repo"; git init -q --bare --template= "$tmp/repo" || return 1
  if [[ $item == *.bundle ]]; then
    what="unpushed commits of ${src:h}"
    print -r -- "$src/objects" > "$tmp/repo/objects/info/alternates"
    got=$(git -C "$tmp/repo" bundle unbundle "$item" 2>> "$LOG") || return 1
    pick ${(f)got}; ref=${REPLY#* }; got=${REPLY%% *}
  else
    items=( ${(f)"$(git -C "$item" for-each-ref --format='%(refname)' refs/heads)"} ); (( $#items )) || return 2
    pick $items; ref=$REPLY; what="branch ${ref#refs/heads/} of ${src:h}"
    # A fetch re-reads and re-hashes every object, so equal commit ids mean equal contents.
    git -C "$tmp/repo" fetch -q --no-tags --update-shallow "file://$item" "+${ref}:${ref}" 2>> "$LOG" || return 1
    got=$(git -C "$tmp/repo" rev-parse "$ref")
  fi
  [[ $got == $(git --git-dir="$src" rev-parse -q --verify "$ref") ]] || return 2
}

verify() {
  local i rc
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/nightly-backup.XXXXXX") || return 1
  trap 'rm -r -f "$tmp"' EXIT
  for i in {1..20}; do try_restore; rc=$?; (( rc == 2 )) || break; done
  case $rc in
    0) touch "$STATE/last-verified"; tell "Backup works" "Restored $what from the backup drive and it matches the original." ;;
    1) tell "BACKUP IS BROKEN" "Restored $what from the backup drive and it does not match the original or cannot be read. Details: $LOG" ;;
    *) tell "Backup NOT proven" "Tried 20 random items and every original had changed or gone since the backup. Details: $LOG" ;;
  esac
  return $rc
}

# Sunday, or any later night if the last good test is over a week old (drive missing, Mac off, test failed).
verify_due() { [[ $(date +%u) == 7 || -z "$STATE/last-verified"(#qNm-7) ]]; }

case "${1:-}" in
  enroll) enroll "${2:?usage: nightly-backup.sh enroll /Volumes/NAME}"; exit ;;
  ''|verify) ;;
  *) print -u2 "usage: nightly-backup.sh [enroll /Volumes/NAME | verify]"; exit 2 ;;
esac

zsystem flock -t 0 "$STATE/lock" 2>/dev/null || { log "another run is still going, skipped"; exit 0; }
caffeinate -i -w $$ &!

if ! find_drive; then
  verify_due && why+=" The weekly restore test did not run either."
  tell "Backup did not run" "$why"
  exit 1
fi
dest="$drive/nightly-backup"
mkdir -p "$dest" || { tell "Backup did not run" "Cannot write to $drive. If macOS asked for access to the drive, allow it."; exit 1; }

if [[ ${1:-} != verify ]]; then
  backup
  (( $#problems )) && tell "Backup has problems" "${(F)problems[1,8]}"$'\n'"$#problems in total. Details: $LOG"
  verify_due || exit $(( $#problems > 0 ))
fi
verify; rc=$?
exit $(( rc || $#problems > 0 ))
