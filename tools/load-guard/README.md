# load-guard

Closes Claude desktop sessions idle for 5 hours, but only when the Mac is swapping heavily.

Checks every 5 minutes and does nothing until swap passes half of your RAM. A session with anything still running under it is
left open. The app resumes a closed session from its transcript when you open it. It also stops git fsmonitor daemons older
than 6 hours, which git starts again when needed.

See what it would do: `~/.local/bin/load-guard.sh --dry-run`
