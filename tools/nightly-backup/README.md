# nightly-backup

Copies .env files, unpushed commits and session logs to an encrypted drive, and tests a restore weekly.

Runs at 2:00. Stashes are included, and the session logs are those of Claude Code and OpenCode. OpenCode's whole data folder is
copied, sign-in keys included. Other uncommitted files and Codex logs are not copied.

It refuses a drive that isn't encrypted, and never deletes
anything from your home folder.

Set it up once with an encrypted APFS drive plugged in:

    ~/.local/bin/nightly-backup.sh enroll /Volumes/NAME

Until you do, it shows "Backup did not run" every night. If it reports that macOS blocked a folder, give `/bin/zsh`
Full Disk Access in System Settings > Privacy & Security.

Each week it restores one random item and compares it with the original. To restore something yourself, see the top of
`nightly-backup.sh`.
