"""Run: python3 test.py   Uses throwaway folders only, never real ones."""
import datetime as dt
import os
import subprocess
import tempfile
import time
from pathlib import Path

import nightly_cleanup as nc

OLD = time.time() - 30 * 86400
T = Path(tempfile.mkdtemp(prefix="nightly-cleanup-check.")).resolve()
nc.REPOS, nc.APPROVED, nc.TEMP_ROOTS = T / "repos", T / "approved", [T / "tmp"]
nc.APP_WORKTREES = T / "none.json"
nc.KEEP = ("mine-",)
nc.TOOL_CACHES, nc.IDLE_CACHES = [], [T / "cache"]
real_run, merged_prs = nc.run, {}


def fake_run(*cmd, **kw):
    if cmd[0] == "gh":  # squash merges: GitHub is the only one that knows
        return merged_prs.get(cmd[cmd.index("--head") + 1], "[]")
    return real_run(*cmd, **kw)


nc.run = fake_run


def git(cwd, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def age(root):
    for d, dirs, files in os.walk(root, topdown=False):
        for n in files + dirs:
            os.utime(os.path.join(d, n), (OLD, OLD), follow_symlinks=False)
    os.utime(root, (OLD, OLD))


nc.REPOS.mkdir()
git(T, "init", "-q", "--bare", "-b", "main", "origin.git")
git(T, "clone", "-q", str(T / "origin.git"), "repos/app")
app = nc.REPOS / "app"
(app / ".gitignore").write_text(".env\n.scratch/\ncv.md\nnode_modules/\n")
(app / ".env.example").write_text("KEY=\n")
git(app, "add", "-A")
git(app, "commit", "-qm", "init")
git(app, "push", "-q", "origin", "main")
git(app, "remote", "set-head", "origin", "main")


def tree(name, commit=True, merge=True, squash=False):
    wt = T / "wt" / name
    git(app, "worktree", "add", "-q", "-b", name, str(wt))
    if commit:
        (wt / f"{name}.txt").write_text(name)
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", name)
        if merge:
            git(app, "merge", "-q", "--no-ff", "-m", f"merge {name}", name)
        if squash:
            merged_prs[name] = '[{"headRefOid": "%s"}]' % git(wt, "rev-parse", "HEAD")
    return wt


gone = [tree("merged"), tree("squashed", merge=False, squash=True)]
keep = {n: tree(n) for n in ("dirty", "untracked", "envfile", "notes", "locked", "fresh", "busy", "nested", "personal")}
keep["unmerged"] = tree("unmerged", merge=False)
keep["empty"] = tree("empty", commit=False)
keep["ahead"] = tree("ahead", merge=False, squash=True)
(keep["ahead"] / "more.txt").write_text("after the merge")
git(keep["ahead"], "add", "-A")
git(keep["ahead"], "commit", "-qm", "unpushed")
git(app, "push", "-q", "origin", "main")
(keep["dirty"] / "dirty.txt").write_text("edited")
(keep["untracked"] / "new.txt").write_text("new")
(keep["envfile"] / ".env").write_text("FAKE=1")
(keep["notes"] / ".scratch").mkdir()
(keep["notes"] / ".scratch/handoff.md").write_text("status: open")
(keep["personal"] / "cv.md").write_text("only copy")
(gone[0] / "node_modules/x").mkdir(parents=True)
(gone[0] / "node_modules/x/index.js").write_text("rebuildable")
git(app, "worktree", "lock", str(keep["locked"]))
git(keep["nested"], "init", "-q", "inner")
(app / ".git/info/exclude").write_text("inner/\n")
for d in (T / "wt").iterdir():
    if d.name != "fresh":
        age(d)

tmp = T / "tmp"
for n in ("old-test.1", "test-one-fresh-file", "test-env", "test-dirty-repo", "documents", "mine-test.1"):
    (tmp / n / "sub").mkdir(parents=True)
    (tmp / n / "sub/f").write_text("x")
(tmp / "test-env/sub/.env").write_text("FAKE=1")
git(tmp / "test-dirty-repo", "init", "-q")
for d in tmp.iterdir():
    age(d)
(tmp / "test-one-fresh-file/sub/f").write_text("y")
os.utime(tmp / "test-one-fresh-file/sub", (OLD, OLD))
(tmp / "test-link").symlink_to(tmp / "documents")

for n in ("stale", "used"):
    (T / "cache" / n).mkdir(parents=True)
    (T / "cache" / n / "f").write_text("x" * 100_000)
age(T / "cache/stale")

sleeper = subprocess.Popen(["sleep", "300"], cwd=keep["busy"])
try:
    before = sorted(map(str, T.glob("*/*")))
    lines = []
    nc.clean(lines.append)
    assert sorted(map(str, T.glob("*/*"))) == before, "deleted without approval"
    would = {l.split()[-1] for l in lines if "would delete" in l}
    assert would == {*map(str, gone), str(tmp / "old-test.1"), str(T / "cache/stale")}, "\n".join(lines)

    nc.APPROVED.write_text("caches\n")
    nc.clean(lines.append)
    assert not (T / "cache/stale").exists() and gone[0].exists() and (tmp / "old-test.1").exists()

    nc.APPROVED.write_text("caches\nworktrees\ntest-folders\nnonsense\n")
    lines.clear()
    print(nc.clean(lines.append))
finally:
    sleeper.kill()

out = "\n".join(lines)
assert not any(g.exists() for g in gone), out
assert "merged" in git(app, "branch", "--list", "merged"), "the branch itself must stay"
for n, wt in keep.items():
    assert wt.exists(), f"{n} was deleted"
for n, why in {"dirty": "unsaved", "untracked": "unsaved", "envfile": "env file", "notes": ".scratch",
               "locked": "locked", "fresh": "last 6 hours", "busy": "in use", "unmerged": "not merged",
               "empty": "not merged", "ahead": "not merged", "nested": "another repo", "personal": "cv.md"}.items():
    assert any(f"/wt/{n} " in l and why in l for l in lines), f"{n}: wrong reason\n{out}"
assert {p.name for p in tmp.iterdir()} == {"test-one-fresh-file", "test-env", "test-dirty-repo", "documents",
                                           "mine-test.1", "test-link"}, out
assert (T / "cache/used").exists()

D = dt.datetime
assert nc.due(D(2027, 1, 5, 3, 0), D(2027, 1, 4, 3, 1))          # normal night
assert not nc.due(D(2027, 1, 5, 9, 0), D(2027, 1, 5, 3, 1))      # login after the 3:00 run
assert nc.due(D(2027, 1, 5, 9, 0), D(2027, 1, 4, 3, 1))          # off at 3:00: runs at login
assert not nc.due(D(2027, 1, 5, 1, 0), D(2027, 1, 4, 9, 0))      # login before 3:00
assert nc.due(D(2027, 1, 5, 3, 0), D(2027, 1, 5, 1, 0))
nc.shutil.rmtree(T)
print("all checks passed")
