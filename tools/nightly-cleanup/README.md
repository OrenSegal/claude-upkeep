# nightly-cleanup

Finds merged worktrees, old test folders and package caches. Deletes only the types you approve.

Runs at 3:00, or at the next login if the Mac was off. Until you approve a type it only lists what it would delete,
in `~/.local/state/nightly-cleanup/`. Read a report first, then put the types you accept in
`~/.config/nightly-cleanup/approved`, one per line: `worktrees`, `test-folders`, `caches`.

It keeps a worktree that has unsaved changes, unmerged commits, an `.env` file, or any ignored file it doesn't recognise as
rebuildable. Finding squash-merged branches needs `gh auth login`.

Optional files in `~/.config/nightly-cleanup/`:

- `repos`: the folder that holds your repos. Default `~/Documents/GitHub`.
- `keep`: name prefixes of temp folders to leave alone, one per line.
