# nightly-backup

Copies .env files, unpushed commits and session logs to an encrypted drive, and tests a restore weekly.

These are the files a `git push` does not cover. Runs at 2:00. It refuses a drive that isn't encrypted, and never deletes
anything from your home folder.

Set it up once with an encrypted APFS drive plugged in:

    ~/.local/bin/nightly-backup.sh enroll /Volumes/NAME

Until you do, it shows "Backup did not run" every night. If it reports that macOS blocked a folder, give `/bin/zsh`
Full Disk Access in System Settings > Privacy & Security.

Each week it restores one random item and compares it with the original. To restore something yourself, see the top of
`nightly-backup.sh`.
