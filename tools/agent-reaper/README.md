# agent-reaper

Stops dev servers, headless browsers and test runners that ended sessions left running.

Runs every 15 minutes. It stops a process only if all of this is true: a coding agent (Claude Code, Codex, OpenCode, Gemini or Cursor)
started it, its session ended at least 2 hours ago, and the process has been idle for 30 minutes with no client connected.
Anything it can't trace is left running and listed in `~/.local/state/agent-reaper/report.txt`.
It also warns you when free disk drops below 20 GB.

See what it would do: `~/.local/bin/agent-reaper.py --dry-run`
