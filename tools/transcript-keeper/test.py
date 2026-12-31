"""Run: python3 test.py   Uses a throwaway folder only, never real transcripts."""
import contextlib
import gzip
import importlib.util
import io
import json
import os
import tempfile
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location("tk", str(Path(__file__).with_name("transcript-keeper.py")))
tk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tk)
T = tempfile.TemporaryDirectory()
root = Path(T.name).resolve()
tk.PROJECTS, tk.KEPT = root / "projects", root / "kept"
OLD = time.time() - 30 * 86400


def write(name, days=30, lines=4000):
    p = tk.PROJECTS / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps({"n": i, "file": name, "text": "some words that repeat"}) + "\n" for i in range(lines)))
    t = time.time() - days * 86400
    os.utime(str(p), (t, t))
    return p


def run(dry=False):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        tk.main(dry)
    return out.getvalue()


squeezed = lambda p: bool(p.stat().st_flags & tk.UF_COMPRESSED)
old, fresh, tiny = write("-a b/old.jsonl"), write("-a b/fresh.jsonl", days=1), write("-a b/tiny.jsonl", lines=2)
sub, busy, note = write("-a b/old/subagents/agent-1.jsonl"), write("-a b/busy.jsonl"), write("-a b/memory/note.md")
want = {p: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_blocks) for p in (old, fresh, tiny, sub, busy, note)}
kept = lambda p: tk.KEPT / p.relative_to(tk.PROJECTS)

assert "copy 4 new" in run(dry=True) and not tk.KEPT.exists() and not squeezed(old)

with busy.open("rb"):
    run()
for p, (data, mtime, blocks) in want.items():
    assert p.read_bytes() == data and p.stat().st_mtime_ns == mtime, "%s changed" % p
assert squeezed(old) and old.stat().st_blocks < want[old][2] and squeezed(sub)
assert not squeezed(fresh) and not squeezed(tiny) and not squeezed(busy) and not squeezed(note), "recent, small, open and memory files stay as they are"
assert kept(old).read_bytes() == want[old][0] and squeezed(kept(old)) and kept(fresh).exists() and not kept(sub).exists()
assert oct(tk.KEPT.stat().st_mode)[-3:] == "700", "transcripts can hold secrets"
assert not list(root.rglob("*" + tk.TMP))

# A session that writes while its file is being compressed loses nothing.
race, real_cmp = write("-a b/race.jsonl"), tk.filecmp.cmp
def late(a, b, shallow):
    ok = real_cmp(a, b, shallow=shallow)
    with race.open("a") as f:
        f.write("late\n")
    return ok
tk.filecmp.cmp = late
assert tk.compress(race) == 0 and race.read_text().endswith("late\n") and not squeezed(race)
# Nor is a file swapped for a copy that differs.
tk.filecmp.cmp = lambda *a, **k: False
assert tk.compress(busy) == 0 and busy.read_bytes() == want[busy][0]
tk.filecmp.cmp = real_cmp

# A resumed session appends to a compressed file, and the kept copy follows.
with old.open("a") as f:
    f.write("more\n")
grown = old.read_bytes()
assert grown == want[old][0] + b"more\n"
run()
assert kept(old).read_bytes() == grown

# Claude deletes one: the copy is packed, stays, and can come back.
old.unlink()
run(); run()
packed = kept(old).with_name("old.jsonl.gz")
assert gzip.open(str(packed)).read() == grown and not kept(old).exists()
with contextlib.redirect_stdout(io.StringIO()):
    tk.restore("ol")
assert old.read_bytes() == grown and time.time() - old.stat().st_mtime < 60
for bad in ("ol", "nope", ""):
    try:
        tk.restore(bad)
    except SystemExit as e:
        assert e.code
    else:
        raise AssertionError("restore %r should refuse" % bad)
assert old.read_bytes() == grown

# A transcript that got shorter does not overwrite the longer copy.
fresh.write_text("short\n")
run()
assert kept(fresh).read_text() == "short\n"
assert any(gzip.open(str(p)).read() == want[fresh][0] for p in tk.KEPT.glob("*/fresh.*.gz")), list(tk.KEPT.glob("*/*"))
T.cleanup()
print("all checks passed")
