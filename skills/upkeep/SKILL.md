---
name: upkeep
description: Install, check, set up or remove the claude-upkeep tools for this Mac (build queue, leftover process cleanup, stuck-session alerts, runaway file alarm, transcript keeping, nightly cleanup, backup, load guard). Use when the user asks to set up upkeep, asks why the Mac is slow or full with agents running, wants a deleted Claude Code conversation back, or a session-start notice says an upkeep job needs attention.
---

The command is `"${CLAUDE_PLUGIN_ROOT}/upkeep"`. Start with `status`.

## Install

1. Read line 3 of each `${CLAUDE_PLUGIN_ROOT}/tools/*/README.md`: that is the tool's one-line description.
2. Let the user pick. Use AskUserQuestion with `multiSelect: true`, one option per tool that is not installed. A question holds
   four options, so split them over two questions: load (heavy, session-watch, agent-reaper, load-guard), and
   disk and data (disk-alarm, transcript-keeper, nightly-cleanup, nightly-backup). Preselect nothing. Say which ones stop processes or can delete files.
   If they pick load-guard, first show the output of `${CLAUDE_PLUGIN_ROOT}/tools/load-guard/load-guard.sh --dry-run`: it acts on install.
3. Run `upkeep install <the picked tools>` and nothing else. Installing copies files into the home folder and loads launchd jobs.
4. Tell the user macOS will show "can run in the background" for each new job, and that this is expected.
5. Read the README of each installed tool and walk the user through the setup it asks for.

If install says a file differs, show the user the diff. Use `--force` only after they agree.

## A job needs attention

Run `status`, read the log it names, find the cause, and explain it. `nightly-backup` fails every night until a drive is
enrolled. Never enroll a drive or write `~/.config/nightly-cleanup/approved` for the user without a clear yes: the first receives
their secrets, the second turns on deletion.

## Mac slow or disk full

Run the dry runs of the installed tools (`agent-reaper.py --dry-run`, `load-guard.sh --dry-run`), read the newest report in
`~/.local/state/nightly-cleanup/`, and say what is using the machine. Suggest a tool that is not installed if it fits.

## Get a deleted conversation back

`~/.local/bin/transcript-keeper.py restore <session id>`. If the user does not know the id, search
`~/.local/share/transcript-keeper` with `zgrep -l`. It only has conversations that existed at a nightly run after it was installed.

## A file is growing fast

Read `~/.local/state/disk-alarm/disk-alarm.log` for the full path and the program writing it. Tell the user what it is. Stop the
program or delete the file only after they agree.

## Remove

`upkeep uninstall <tool>`. It keeps settings, logs and any file the user edited.
