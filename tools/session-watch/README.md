# session-watch

Notifies you when a Claude Code or Codex session looks stuck.

Runs every 10 minutes. Stuck means the same error three times in a row, or 30 minutes into a turn with no file changed.
It only reads the session logs on this Mac. Each problem is reported once.

Check now: `~/.local/bin/session-watch.py --dry-run`
