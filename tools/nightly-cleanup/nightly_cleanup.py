#!/usr/bin/env python3
"""Nightly cleanup: merged worktrees, week-old test folders, rebuildable caches.

A type is only listed until its name is a line in the approvals file:
    ~/.config/nightly-cleanup/approved     (worktrees, test-folders, caches)
Optional files in the same folder:
    repos    the folder that holds your repos (default ~/Documents/GitHub)
    keep     name prefixes of temp folders to leave alone, one per line
Xcode DerivedData and simulators are never touched: that needs a check for running builds.

    nightly_cleanup.py            run if there was no run since the last 3:00
    nightly_cleanup.py --now      run regardless
"""
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
CONFIG = HOME / ".config/nightly-cleanup"
APPROVED = CONFIG / "approved"


def setting(name):
    f = CONFIG / name
    return [l.strip() for l in f.read_text().splitlines() if l.strip()] if f.exists() else []


REPOS = Path((setting("repos") or ["~/Documents/GitHub"])[0]).expanduser()
KEEP = tuple(setting("keep"))
STATE = HOME / ".local/state/nightly-cleanup"
APP_WORKTREES = HOME / "Library/Application Support/Claude/git-worktrees.json"
TEMP_ROOTS = [Path("/private/tmp"), Path(os.confstr(65537))]  # _CS_DARWIN_USER_TEMP_DIR
HOUR = 3
TEST_DAYS = 7
WORKTREE_IDLE_HOURS = 6
TYPES = ("worktrees", "test-folders", "caches")
LONG_LIVED = {"main", "master", "dev", "develop", "staging", "production"}
TEST_NAME = re.compile(r"test|^tmp[._]|^TemporaryDirectory\.|^static-gates\.", re.I)
# (name, folder it empties, the tool's own cleanup command)
TOOL_CACHES = [
    ("uv", HOME / ".cache/uv", ["uv", "cache", "prune"]),
    ("pnpm", HOME / "Library/pnpm/store", ["pnpm", "store", "prune"]),
    ("npm", HOME / ".npm/_cacache", ["npm", "cache", "clean", "--force"]),
]
# No cleanup command: each entry goes once nothing in it changed for TEST_DAYS.
IDLE_CACHES = [HOME / "Library/Caches" / n for n in ("pip", "node-gyp", "deno", "SwiftLint", "virtualenv")]

# Git-ignored things a build, install or test run makes again. Any other ignored file keeps its worktree.
REBUILDABLE = {"node_modules", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
               ".import_linter_cache", ".next", ".astro", "dist", "build", "out", ".DS_Store",
               "next-env.d.ts", "tsconfig.tsbuildinfo"}

ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}


def run(*cmd, cwd=None, timeout=300):
    p = subprocess.run(cmd, cwd=cwd, env=ENV, capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError(f"{' '.join(cmd[:3])}: {(p.stderr or p.stdout).strip()[:200]}")
    return p.stdout


def size(path):
    """Bytes on disk. du exits 1 on one unreadable file but still prints the total."""
    out = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True).stdout.split()
    return int(out[0]) * 1024 if out else 0


def human(n):
    for unit in ("B", "KB", "MB"):
        if abs(n) < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def is_env(name):
    return name.startswith(".env")


def scan(root):
    """Newest change under root, plus what makes it unsafe to delete. Unreadable raises."""
    def fail(e):
        raise e
    newest, env, repos, sock = root.lstat().st_mtime, False, [], False
    for d, dirs, files in os.walk(root, onerror=fail):
        for n in dirs + files:
            st = os.lstat(os.path.join(d, n))
            newest = max(newest, st.st_mtime)
            env = env or is_env(n)
            sock = sock or stat.S_ISSOCK(st.st_mode)
            if n == ".git":
                repos.append(Path(d))
    return newest, env, repos, sock


def folder_keep_reason(path, days):
    try:
        newest, env, repos, sock = scan(path)
        if time.time() - newest < days * 86400:
            return "changed this week"
        if env:
            return "has an env file"
        if sock:
            return "has a live socket"
        for r in repos:
            if (r / ".git").is_file():
                return "holds a git worktree"
            if run("git", "status", "--porcelain", cwd=r).strip():
                return "unsaved changes"
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
        return f"could not check: {e}"
    return None


# --- worktrees ---------------------------------------------------------------

def busy_dirs():
    out = subprocess.run(["lsof", "-a", "-u", str(os.getuid()), "-d", "cwd", "-Fn"],
                         capture_output=True, text=True, timeout=300).stdout
    dirs = {l[1:] for l in out.splitlines() if l.startswith("n/")}
    if not dirs:
        raise RuntimeError("lsof listed no folders")
    if APP_WORKTREES.exists():
        for w in json.loads(APP_WORKTREES.read_text())["worktrees"].values():
            if w.get("leasedBy"):
                dirs.add(w["path"])
    return dirs


def linked_worktrees():
    """(main checkout, [linked worktree fields]) once per repo."""
    seen = set()
    for d in sorted(REPOS.iterdir()):
        if not (d / ".git").exists():
            continue
        common = run("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=d).strip()
        if common in seen:
            continue
        seen.add(common)
        blocks = run("git", "worktree", "list", "--porcelain", cwd=d).strip().split("\n\n")
        trees = [dict((l.split(" ", 1) + [""])[:2] for l in b.splitlines()) for b in blocks]
        if len(trees) > 1:
            yield Path(trees[0]["worktree"]), trees[1:]


def is_merged(wt, head, branch, default):
    prs = json.loads(run("gh", "pr", "list", "--head", branch, "--state", "merged",
                         "--json", "headRefOid", cwd=wt))
    if any(p["headRefOid"] == head for p in prs):
        return True
    if subprocess.run(["git", "merge-base", "--is-ancestor", head, default], cwd=wt, env=ENV).returncode:
        return False
    # A new branch with no commits yet is also "in" the default branch: that is not merged work.
    return head not in run("git", "rev-list", "--first-parent", default, cwd=wt).split()


def worktree_keep_reason(t, default, busy):
    wt = Path(t["worktree"])
    try:
        if "locked" in t:
            return "locked"
        if "branch" not in t:
            return "no branch checked out"
        branch = t["branch"].removeprefix("refs/heads/")
        if branch in LONG_LIVED or f"origin/{branch}" == default:
            return "long-lived branch"
        if any(Path(b).is_relative_to(wt) for b in busy):
            return "in use by a session or program"
        if run("git", "status", "--porcelain", "--untracked-files=all", cwd=wt).strip():
            return "unsaved changes"
        head = run("git", "rev-parse", "HEAD", cwd=wt).strip()
        if not is_merged(wt, head, branch, default):
            return "not merged"
        # Ignored files never show in git status, but removal deletes them.
        others = run("git", "ls-files", "-z", "--others", cwd=wt).split("\0")
        if any(o.endswith("/") for o in others):
            return "holds another repo"
        if any(is_env(os.path.basename(o)) for o in others):
            return "has an env file"
        if any(o.startswith(".scratch/") for o in others):
            return "has notes in .scratch"
        only_here = [o for o in others if o and not any(
            part in REBUILDABLE or part.endswith(".egg-info") for part in o.split("/"))]
        if only_here:
            return f"has {len(only_here)} git-ignored file(s) git has no copy of, such as {only_here[0]}"
        if time.time() - scan(wt)[0] < WORKTREE_IDLE_HOURS * 3600:
            return f"changed in the last {WORKTREE_IDLE_HOURS} hours"
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        return f"could not check: {e}"
    return None


def worktrees(log):
    busy = busy_dirs()
    for main, trees in linked_worktrees():
        trees = [t for t in trees if Path(t["worktree"]).is_dir()]
        if not trees:
            continue
        try:
            run("git", "fetch", "--quiet", "origin", cwd=main)
            default = run("git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD", cwd=main).strip()
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            log(f"  keep  all of {main.name}: could not check: {e}")
            continue
        for t in trees:
            wt = Path(t["worktree"])
            why = worktree_keep_reason(t, default, busy)
            if why:
                log(f"  keep  {wt}  ({why})")
                continue
            # Never --force: git then refuses by itself if the tree is not clean.
            yield wt, size(wt), lambda wt=wt, main=main: run("git", "worktree", "remove", str(wt), cwd=main, timeout=1800)


# --- test folders and caches -------------------------------------------------

def test_folders(log):
    for root in dict.fromkeys(p.resolve() for p in TEMP_ROOTS):
        for d in [*sorted(root.iterdir()), *sorted(root.glob("pytest-of-*/*"))]:
            if d.name.startswith(("claude-", "com.apple.", "pytest-of-", *KEEP)) or "lock" in d.name:
                continue
            if d.is_symlink() or not d.is_dir() or d.stat().st_uid != os.getuid() or not TEST_NAME.search(d.name):
                continue
            why = folder_keep_reason(d, TEST_DAYS)
            if not why:
                yield d, size(d), lambda d=d: shutil.rmtree(d)
            elif why != "changed this week":
                log(f"  keep  {d}  ({why})")


def caches(log):
    for name, folder, cmd in TOOL_CACHES:
        if not folder.is_dir():
            continue
        if not shutil.which(cmd[0]):
            log(f"  keep  {folder}  ({cmd[0]} not found)")
            continue
        yield folder, size(folder), lambda cmd=cmd: run(*cmd, cwd=HOME, timeout=1800)
    for cache in IDLE_CACHES:
        for d in sorted(cache.iterdir()) if cache.is_dir() else []:
            if d.is_dir() and not d.is_symlink() and not folder_keep_reason(d, TEST_DAYS):
                yield d, size(d), lambda d=d: shutil.rmtree(d)


# --- run -----------------------------------------------------------------------

def approved():
    lines = APPROVED.read_text().split() if APPROVED.exists() else []
    return {l for l in lines if l in TYPES}


def clean(log):
    ok, freed, listed = approved(), 0, 0
    before = shutil.disk_usage(HOME).free
    for kind, find in zip(TYPES, (worktrees, test_folders, caches)):
        log(f"\n{kind}: {'APPROVED, deleting' if kind in ok else 'list only, nothing deleted'}")
        total = n = 0
        try:
            for path, was, delete in find(log):
                n += 1
                if kind not in ok:
                    total += was
                    upto = "up to " if kind == "caches" else ""
                    log(f"  would delete  {upto}{human(was)}  {path}")
                    continue
                try:
                    delete()
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
                    log(f"  FAILED  {path}: {e}")
                got = max(0, was - (size(path) if path.exists() else 0))
                total += got
                log(f"  freed  {human(got)}  {path}")
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            log(f"  STOPPED: {e}")
        log(f"  {kind}: {n} item(s), {human(total)}{'' if kind in ok else ' could come back'}")
        if kind in ok:
            freed += total
        else:
            listed += total
    after = shutil.disk_usage(HOME).free
    log(f"\nFree disk: {human(before)} before, {human(after)} after (other programs change this too)")
    return f"{human(freed)} came back. Waiting for your OK: up to {human(listed)}."


def due(now, last):
    slot = now.replace(hour=HOUR, minute=0, second=0, microsecond=0)
    if now < slot:
        slot -= dt.timedelta(days=1)
    return last is None or last < slot


def wait_for_network(minutes=5):
    """Wi-Fi is often not up yet right after wake or login."""
    for _ in range(minutes * 6):
        try:
            socket.create_connection(("github.com", 443), timeout=5).close()
            return
        except OSError:
            time.sleep(10)


def main():
    STATE.mkdir(parents=True, exist_ok=True)
    lock = open(STATE / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    stamp, now = STATE / "last-run", dt.datetime.now()
    last = dt.datetime.fromtimestamp(stamp.stat().st_mtime) if stamp.exists() else None
    if "--now" not in sys.argv and not due(now, last):
        return
    wait_for_network()
    report = STATE / f"{now:%Y-%m-%d_%H%M}.log"
    with report.open("w") as f:
        def log(line):
            print(line, file=f, flush=True)
        log(f"Nightly cleanup {now:%Y-%m-%d %H:%M}")
        summary = clean(log)
        log(f"\nTOTAL: {summary}")
    stamp.touch()
    for old in sorted(STATE.glob("20*.log"))[:-30]:
        old.unlink()
    print(report.read_text())
    subprocess.run(["osascript", "-e", "on run argv", "-e",
                    'display notification (item 1 of argv) with title "Nightly cleanup"', "-e", "end run", summary])


if __name__ == "__main__":
    main()
