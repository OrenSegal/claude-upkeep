# transcript-keeper

Keeps Claude Code conversations after Claude deletes them, and compresses old transcripts in place.

Claude Code deletes old transcripts by itself. The `cleanupPeriodDays` setting controls when, and
[some people lost theirs in spite of it](https://github.com/anthropics/claude-code/issues/41458). Runs at 4:00 and does two things:

- **Keeps a copy** of every conversation in `~/.local/share/transcript-keeper`. On APFS a copy takes no extra space while the
  original exists. Once Claude deletes the original, the copy is packed with gzip.
- **Compresses** transcripts and saved tool results not changed for 7 days, with the compression built into macOS. Claude and every other program read them
  as before, and their dates don't change, so Claude's own cleanup is not affected. On a sample of 12 of my transcripts it
  saved 48%.

A compressed file replaces the original only if every byte matches and nothing wrote to the original meanwhile.

## Get a conversation back

    ~/.local/bin/transcript-keeper.py restore <session id>

Then run `claude --resume <session id>` in that project's folder. To find an id by its text:
`zgrep -l "some words" ~/.local/share/transcript-keeper/*/*`

## Limits

- It keeps the main conversations, not subagent logs or saved tool results. Those are compressed but not copied.
- Copies are never deleted, also not when you delete the conversation yourself. To remove one for good, delete it from
  `~/.local/share/transcript-keeper` too.
- The copies are on the same disk. [nightly-backup](../nightly-backup) saves the live
  transcripts to a second disk, not these copies.
- Uninstalling keeps the copies but removes the `restore` command. You can still run it from a clone.
- A conversation that was created and deleted between two nightly runs is not kept.

Nothing is copied before the first 4:00 run. Preview it from a clone: `tools/transcript-keeper/transcript-keeper.py --dry-run`
