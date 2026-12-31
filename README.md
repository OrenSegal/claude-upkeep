# claude-upkeep

Tools that keep a Mac usable while many coding agents run on it.

Agents start builds at the same time, leave dev servers behind, get stuck without telling you, and fill the disk. I wrote these for my own Mac. They are new (December 2026) and have run on that one machine. Each works by itself, so take only what you need.

| Tool | What it does | Runs |
|---|---|---|
| [heavy](tools/heavy) | Queues builds and test suites, so one runs at a time | when called |
| [agent-reaper](tools/agent-reaper) | Stops dev servers, headless browsers and test runners that ended sessions left running | every 15 min |
| [session-watch](tools/session-watch) | Notifies you when a Claude Code or Codex session looks stuck | every 10 min |
| [disk-alarm](tools/disk-alarm) | Warns you when a Claude or Codex file or folder grows out of control, and names it | every 5 min |
| [load-guard](tools/load-guard) | Closes Claude desktop sessions idle for 5 hours, only when the Mac is swapping heavily | every 5 min |
| [nightly-cleanup](tools/nightly-cleanup) | Finds merged worktrees, old test folders and caches. Deletes only the types you approve | 3:00 |
| [transcript-keeper](tools/transcript-keeper) | Keeps Claude Code conversations after Claude deletes them, and compresses old transcripts in place | 4:00 |
| [nightly-backup](tools/nightly-backup) | Copies `.env` files, unpushed commits and session logs to an encrypted drive, and tests a restore weekly | 2:00 |

## Install

You need a Mac with the Xcode Command Line Tools and Claude Code.

As a Claude Code plugin:

    /plugin marketplace add OrenSegal/claude-upkeep
    /plugin install upkeep@upkeep

Then ask Claude to "set up upkeep" and choose tools from the list. The plugin also adds a short note at the start of each
session when the Mac is overloaded or a job has failed, and tells Claude to use `heavy` if you installed it.

Or from a terminal, without the plugin:

    git clone https://github.com/OrenSegal/claude-upkeep
    cd claude-upkeep
    ./upkeep install

This shows a menu. Installing the plugin alone puts nothing in the background: jobs start only for the tools you pick.

## Check and remove

    ./upkeep                     # what is installed, and whether each job's last run worked
    ./upkeep uninstall <tool>    # stops the job and removes its files; logs and settings stay

Plugin users can ask Claude to do either. Remove the tools before you remove the plugin: removing the plugin leaves the jobs
running.

`install` won't overwrite a file you edited unless you add `--force`.

## What to know before you install

- `agent-reaper` and `load-guard` stop processes. `nightly-cleanup` deletes files, but only after you approve a type. `load-guard`
  acts as soon as it is installed, so preview it from a clone first: `tools/load-guard/load-guard.sh --dry-run`.
- `transcript-keeper` rewrites transcripts unused for a week as compressed files with the same contents. It keeps conversations
  you delete too, so read [how to remove one](tools/transcript-keeper) first.
- `nightly-backup` copies secrets. It refuses a drive that isn't encrypted.
- Nothing is sent anywhere. `nightly-cleanup` asks GitHub, through your own `gh` login, which branches were merged.
- The tools read Claude Code's own session files, which can change between versions. If `session-watch` can't read them, it
  tells you. If `agent-reaper` can't, it stops nothing.

## Notifications

**"... can run in the background"** is macOS telling you a job was added. Expect one for each job you install. You can dismiss
it. If you switch the job off in System Settings > General > Login Items & Extensions, it stops running. Jobs written in Python
are listed there as `python3`.

Alerts from the tools themselves name the problem: a stuck session, a job waiting in the queue, low disk space, a file growing fast, a backup that
didn't run. "Backup works" and "Nightly cleanup" are reports and need nothing from you.

## Tests

    ./test.sh        # the installer, the menu and the session note
    ./upkeep test    # every tool, in throwaway folders

## License

MIT
