#!/usr/bin/python3
"""Warn when a coding agent's files grow out of control. Names the file and who writes it, deletes nothing.

Run by launchd (com.orensegal.disk-alarm) every 5 minutes. Reading every size is slow, so it does that only when free
disk fell by 1 GB since the last time, or once an hour.
  disk-alarm.py            check, notify, remember sizes for the next check
  disk-alarm.py --dry-run  print the sizes and what it would send
  disk-alarm.py --test     self-check of the rules
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

GB = 10**9
TRACK = GB // 10       # smaller files are only counted in the folder total
FILE_SIZE = 5 * GB     # a file this big ...
FILE_GROWTH = GB       # ... that grew this much since the last check
FOLDER_GROWTH = 10 * GB  # or a whole folder that grew this much within 90 minutes
HOUR = 3600
WINDOW = 1.5 * HOUR      # longer than RESCAN, so there is always an earlier size to compare with
RESCAN = 50 * 60

HOME = Path.home()
STATE = HOME / ".local/state/disk-alarm/state.json"
ROOTS = [Path("/private/tmp/claude-%d" % os.getuid()), HOME / ".claude", HOME / ".codex",
         HOME / "Library/Application Support/Claude"]


def measure(root):
    """(bytes on disk, {big file: bytes on disk}). Files that vanish or cannot be read are skipped."""
    total, big, todo = 0, {}, [str(root)]
    while todo:
        try:
            with os.scandir(todo.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            todo.append(e.path)
                            continue
                        size = e.stat(follow_symlinks=False).st_blocks * 512  # why: a sparse file claims more than it uses
                    except OSError:
                        continue
                    total += size
                    if size >= TRACK:
                        big[e.path] = size
        except OSError:
            continue
    return total, big


def decide(now, seen, old):
    """Pure. seen = {root: (total, big)}. Returns (new state, [(key, size, title, text, path)])."""
    told, alerts = dict(old.get("told", {})), []
    state = {"files": {}, "totals": {}, "told": told}

    def alert(key, size, title, text, path):
        if size >= 2 * told.get(key, 0):  # once, then again each time it doubles
            alerts.append((key, size, title, text, path))

    for root, (total, big) in seen.items():
        history = [h for h in old.get("totals", {}).get(root, []) if now - h[0] <= WINDOW]
        known = root in old.get("totals", {})
        for path, size in big.items():
            grew = size - old.get("files", {}).get(path, 0 if known else size)  # first check: nothing to compare with
            if size >= FILE_SIZE and grew >= FILE_GROWTH:
                alert(path, size, "File growing fast", "%.1f GB, up %.1f GB since the last check" % (size / GB, grew / GB), path)
        grew = total - min((h[1] for h in history), default=total)
        if grew >= FOLDER_GROWTH:
            alert(root, total, "Folder growing fast", "%.1f GB, up %.1f GB within 90 minutes" % (total / GB, grew / GB), root)
        state["files"].update(big)
        state["totals"][root] = history + [[now, total]]
    for key in list(told):  # a file that is gone or shrank may alert again
        size = seen[key][0] if key in seen else state["files"].get(key, 0)
        if size < told[key] / 2:
            del told[key]
    return state, alerts


def due(now, free, old):
    return not old or now - old.get("scanned", 0) >= RESCAN or old.get("free", 0) - free >= FILE_GROWTH


def writer(path):
    out = subprocess.run(["/usr/sbin/lsof", "-F", "pca", "--", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
    pid = name = ""
    for line in out.decode("utf-8", "replace").splitlines():
        if line[0] == "p":
            pid = line[1:]
        elif line[0] == "c":
            name = line[1:]
        elif line[0] == "a" and line[1:] in ("w", "u"):
            return ", written by %s (%s)" % (name, pid)
    return ""


def notify(title, text):
    return subprocess.run(["/usr/bin/osascript", "-e", "on run argv", "-e",
                           'display notification (item 1 of argv) with title (item 2 of argv) sound name "Basso"',
                           "-e", "end run", text, title], stdout=subprocess.DEVNULL).returncode == 0


def main(dry):
    try:
        old = json.loads(STATE.read_text())
    except (FileNotFoundError, ValueError):
        old = {}
    now, free = time.time(), shutil.disk_usage(str(HOME)).free
    if not dry and not due(now, free, old):
        return
    seen = {str(r): measure(r) for r in ROOTS if r.is_dir()}
    state, alerts = decide(now, seen, old)
    if dry:
        for root, (total, big) in seen.items():
            print("%7.1f GB  %s" % (total / GB, root))
            for path, size in sorted(big.items(), key=lambda b: -b[1])[:3]:
                print("  %5.1f GB  %s" % (size / GB, os.path.relpath(path, root)))
    for key, size, title, text, path in alerts:
        who = writer(path) if os.path.isfile(path) else ""
        print(time.strftime("%F %T"), "%s: %s%s: %s" % (title, text, who, path), flush=True)
        short = path if len(path) < 60 else "..." + path[-57:]
        if not dry and notify(title, "%s%s: %s" % (text, who, short)):
            state["told"][key] = size
    if dry:
        print("%d alert(s)" % len(alerts))
        return
    state.update(scanned=now, free=free)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)


def self_test():
    import tempfile

    def step(old, now, total, **files):
        state, alerts = decide(now, {"/r": (total * GB, {k: v * GB for k, v in files.items()})}, old)
        state["told"].update({a[0]: a[1] for a in alerts})
        return state, [a[0] for a in alerts]

    s, a = step({}, 0, 50, a=20)
    assert a == [], "the first check has nothing to compare with"
    s, a = step(s, 300, 50, a=20.5)
    assert a == [], "big but hardly growing"
    s, a = step(s, 600, 53, a=23)
    assert a == ["a"], a
    s, a = step(s, 900, 56, a=26)
    assert a == [], "told once"
    s, a = step(s, 1200, 58, a=46)
    assert a == ["a"], "told again once it doubled"
    s, a = step(s, 1500, 54, b=4)
    assert a == [] and "a" not in s["told"], "a is gone, b is still small"
    s, a = step(s, 1800, 56, b=6)
    assert a == ["b"], a
    s, a = step({"totals": {"/r": [[0, 10 * GB]]}}, 300, 16, new=6)
    assert a == ["new"], "a file that appeared since the last check"
    s = {}
    for i, total in enumerate((10, 14, 18, 21)):
        s, a = step(s, i * 300, total)
        assert a == (["/r"] if total == 21 else []), (total, a)
    s, a = step({"totals": {"/r": [[0, 1 * GB]]}}, 2 * HOUR, 30)
    assert a == [], "slow growth, or a Mac that was asleep"

    last = {"scanned": 1000, "free": 50 * GB}
    assert due(1300, 50 * GB, {}) and due(1300, 48 * GB, last) and due(1000 + HOUR, 50 * GB, last)
    assert not due(1300, 49.5 * GB, last) and not due(1300, 60 * GB, last)

    with tempfile.TemporaryDirectory() as d:
        real, sparse = Path(d, "sub dir/real"), Path(d, "sparse")
        real.parent.mkdir()
        real.write_bytes(b"x" * 300_000)
        with sparse.open("wb") as f:
            f.truncate(50 * GB)
        Path(d, "link").symlink_to("/")
        total, big = measure(d)
        assert 300_000 <= total < GB and big == {}, (total, big)
        with real.open("ab"):
            assert "(%d)" % os.getpid() in writer(str(real)), writer(str(real))

        # The whole run, with small limits: baseline, growth, silence.
        sent, g = [], globals()
        g.update(STATE=Path(d, "state/s.json"), ROOTS=[real.parent], TRACK=1000, FILE_SIZE=400_000, FILE_GROWTH=100_000, RESCAN=0,
                 notify=lambda title, text: sent.append((title, text)) or True)
        main(False)
        assert sent == []
        real.write_bytes(b"x" * 900_000)
        main(False)
        main(False)
        assert len(sent) == 1 and sent[0][0] == "File growing fast" and "real" in sent[0][1], sent
    print("self-test passed")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--test"]:
        self_test()
    elif args in ([], ["--dry-run"]):
        main(bool(args))
    else:
        sys.exit(__doc__)
