#!/usr/bin/python3
"""Keep Claude Code conversations after Claude deletes them, and shrink the old ones in place.

Run by launchd (com.orensegal.transcript-keeper) at 4:00.
  transcript-keeper.py                 compress transcripts unused for 7 days, then update the kept copies
  transcript-keeper.py --dry-run       print what it would do
  transcript-keeper.py restore <id>    put a deleted conversation back, so `claude --resume <id>` finds it

Compression is the file system's own: every program reads the file as before, and its dates stay the same.
Kept copies are APFS clones, which share disk space with the original for as long as it exists.
"""
import ctypes
import fcntl
import filecmp
import gzip
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

PROJECTS = Path.home() / ".claude/projects"
KEPT = Path.home() / ".local/share/transcript-keeper"
IDLE_DAYS = 7
MIN_SIZE = 16 * 1024
TEXT = {".jsonl", ".json", ".txt"}  # not .md: those are Claude's memory notes
UF_COMPRESSED = 0x20
TMP = ".transcript-keeper.tmp"


def log(*text):
    print(time.strftime("%F %T"), *text, flush=True)


def same(a, b):
    return (a.st_ino, a.st_size, a.st_mtime_ns) == (b.st_ino, b.st_size, b.st_mtime_ns)


def open_files(cache={"at": 0.0, "names": set()}):
    """Files any of my programs has open. Asked again after 30 seconds: one lsof call can take a second."""
    if time.time() - cache["at"] > 30:
        out = subprocess.run(["/usr/sbin/lsof", "-a", "-u", str(os.getuid()), "-F", "n"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
        if not out:
            raise OSError("lsof listed no files, so use cannot be checked")
        cache.update(at=time.time(), names={l[1:] for l in out.splitlines() if l.startswith("n/")})
    return cache["names"]


def compress(path):
    """Swap path for a compressed file with the same contents. Returns bytes saved."""
    tmp = path.with_name(path.name + TMP)
    before = path.lstat()
    if os.path.realpath(str(path)) in open_files():
        return 0
    try:
        subprocess.run(["/usr/bin/ditto", "--noclone", "--hfsCompression", str(path), str(tmp)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        after = tmp.stat()
        if after.st_blocks >= before.st_blocks or not filecmp.cmp(str(path), str(tmp), shallow=False):
            return 0
        os.utime(str(tmp), ns=(before.st_atime_ns, before.st_mtime_ns))
        # why: a session resumed meanwhile must not lose what it wrote.
        if not same(before, path.lstat()):
            return 0
        os.replace(str(tmp), str(path))
        return (before.st_blocks - after.st_blocks) * 512
    finally:
        if tmp.exists():
            tmp.unlink()


def compressible(now):
    for path in sorted(PROJECTS.rglob("*")):
        try:
            s = path.lstat()
        except FileNotFoundError:
            continue
        if (path.suffix in TEXT and path.is_file() and not path.is_symlink() and s.st_nlink == 1 and s.st_size >= MIN_SIZE
                and now - s.st_mtime > IDLE_DAYS * 86400 and not s.st_flags & UF_COMPRESSED):
            yield path, s.st_blocks * 512


def clone(src, dst):
    """Copy src to dst without using space where the disk allows it. dst is complete or untouched."""
    tmp = dst.with_name(dst.name + TMP)
    if tmp.exists():
        tmp.unlink()
    s = src.stat()
    if ctypes.CDLL(None).clonefile(os.fsencode(str(src)), os.fsencode(str(tmp)), 0) != 0:
        shutil.copyfile(str(src), str(tmp))  # another disk, or not APFS
    os.utime(str(tmp), ns=(s.st_atime_ns, s.st_mtime_ns))
    os.replace(str(tmp), str(dst))


def pack(path):
    """The original is gone, so this copy now uses real space: store it as small as possible."""
    out = path.with_name(path.name + ".gz")
    if out.exists():
        out = path.with_name("%s.%d.gz" % (path.name, time.time()))
    tmp = path.with_name(path.name + TMP)
    s = path.stat()
    with path.open("rb") as i, gzip.open(str(tmp), "wb") as o:
        shutil.copyfileobj(i, o, 1 << 20)
    with path.open("rb") as a, gzip.open(str(tmp), "rb") as b:
        while True:
            x = a.read(1 << 20)
            if x != b.read(1 << 20):
                tmp.unlink()
                raise OSError("packed copy of %s does not match" % path)
            if not x:
                break
    os.utime(str(tmp), ns=(s.st_atime_ns, s.st_mtime_ns))
    os.replace(str(tmp), str(out))
    path.unlink()


def keep(dry):
    """Main conversations only: subagent logs and tool results are most of the bytes, and resuming needs neither."""
    new = gone = 0
    for src in PROJECTS.glob("*/*.jsonl"):
        dst = KEPT / src.parent.name / src.name
        try:
            s = src.stat()
            old = dst.stat() if dst.exists() else None
            if old and (old.st_size, old.st_mtime_ns, old.st_flags & UF_COMPRESSED) == (s.st_size, s.st_mtime_ns, s.st_flags & UF_COMPRESSED):
                continue
            new += 1
            if dry:
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            if old and s.st_size < old.st_size:  # transcripts only grow, so a shorter one lost something
                os.replace(str(dst), str(dst.with_name("%s.%d.jsonl" % (dst.stem, old.st_mtime))))
            clone(src, dst)
        except FileNotFoundError:
            continue  # deleted while we looked
    for dst in list(KEPT.glob("*/*.jsonl")):
        if not (PROJECTS / dst.parent.name / dst.name).exists():
            gone += 1
            if not dry:
                pack(dst)
    return new, gone


def restore(sid):
    found = sorted((p for p in KEPT.glob("*/*") if p.name.startswith(sid) and p.name.endswith((".jsonl", ".jsonl.gz"))),
                   key=lambda p: p.stat().st_mtime)
    ids = {(p.parent.name, p.name.split(".")[0]) for p in found}
    if not sid or len(ids) != 1:
        sys.exit("No kept conversation starts with '%s'" % sid if not ids else
                 "More than one match:\n" + "\n".join("  %s  %s" % (i, d) for d, i in sorted(ids)))
    (folder, full), kept = ids.pop(), found[-1]
    dst = PROJECTS / folder / (full + ".jsonl")
    if dst.exists():
        sys.exit("Still there, nothing to restore: %s" % dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + TMP)
    with (gzip.open(str(kept), "rb") if kept.suffix == ".gz" else kept.open("rb")) as i, tmp.open("wb") as o:
        shutil.copyfileobj(i, o, 1 << 20)
    os.replace(str(tmp), str(dst))  # its date is now, so Claude's own cleanup starts counting again
    print("Restored. In its project folder, run: claude --resume %s" % full)


def main(dry):
    if not PROJECTS.is_dir():
        sys.exit("No Claude Code transcripts at %s" % PROJECTS)
    if not dry:
        KEPT.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = open(str(KEPT / ".lock"), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("Already running")
    # Copies first: they are the part that cannot be made up later.
    new, gone = keep(dry)
    if dry:
        files = [size for _, size in compressible(time.time())]
        print("Would copy %d new or changed conversation(s) and pack %d that Claude deleted." % (new, gone))
        print("Would compress %d file(s) that use %.1f GB." % (len(files), sum(files) / 1e9))
        return
    count = saved = failed = 0
    for path, _ in compressible(time.time()):
        try:
            got = compress(path)
            count, saved = count + bool(got), saved + got
        except FileNotFoundError:
            continue
        except (OSError, subprocess.CalledProcessError) as e:
            failed += 1
            log("could not compress %s: %s" % (path, e))
    if count:
        keep(dry)  # clone the compressed files, or the kept copies hold on to the space just saved
    log("kept %d new or changed, packed %d deleted, compressed %d and saved %.2f GB, %d failed" % (new, gone, count, saved / 1e9, failed))
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) == 2 and args[0] == "restore":
        restore(args[1])
    elif args in ([], ["--dry-run"]):
        main(bool(args))
    else:
        sys.exit(__doc__)
