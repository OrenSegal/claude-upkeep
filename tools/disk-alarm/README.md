# disk-alarm

Warns you when a Claude or Codex file or folder grows out of control, and names it.

People have reported a single Claude Code temp file reaching [1.4 TB](https://github.com/anthropics/claude-code/issues/35121)
and a temp folder reaching [771 GB](https://github.com/anthropics/claude-code/issues/46479). A low disk warning tells you too late, and
not where to look.

You get a notification when a file over 5 GB grew by 1 GB since the last check, or a folder grew by 10 GB within 90 minutes. A
file alert names the file, and the program writing it if one has it open. A folder alert names only the watched folder. You hear about the same file again only when it doubles.
It never deletes or stops anything. The full path is in `~/.local/state/disk-alarm/disk-alarm.log`.

It watches Claude's temp folder in `/private/tmp`, `~/.claude`, `~/.codex` and the Claude app's data. Every 5 minutes it looks at
free disk space. It reads the file sizes only if that fell by 1 GB, or once an hour.

See the sizes now, from a clone: `tools/disk-alarm/disk-alarm.py --dry-run`
