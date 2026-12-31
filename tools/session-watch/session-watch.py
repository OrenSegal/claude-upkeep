#!/usr/bin/env python3
"""Notify when a running Claude Code or Codex session looks stuck. Reads logs only, never touches a session.

Stuck = the same error 3 times in a row, or mid-turn with no file changed for 30 minutes.
Run by launchd (com.orensegal.session-watch) every 10 minutes.
  --dry-run   print what it would send, send and record nothing
  --test      self-check on fake logs
"""
import json, os, re, subprocess, sys, tempfile, time, traceback
from datetime import datetime
from pathlib import Path

HOME = Path.home()
STATE = HOME / ".local/state/session-watch.json"
REPEATS = 3
NO_CHANGE = 30 * 60
REPEAT_GAP = 30 * 60   # a repeat later than this starts a new streak
FRESH = 20 * 60        # two runs: older errors were already seen or no longer matter

EDIT_TOOL = re.compile(r"^(Edit|Write|MultiEdit|NotebookEdit)$|^mcp__xcode.*(Write|Update|MV|RM|MakeDir)", re.I)
# shortcut: spots shell writes by pattern, so a program that writes files itself (codegen, a formatter)
# is missed. Upgrade to watching the working tree if that causes false alarms.
SHELL_WRITE = re.compile(
    r"""(?<![-=<\d&>])>>?\s*["']?(?!/dev/|/tmp/|/private/tmp/|&|\d|=)[\w$~./{]"""
    r"|\bsed\s+(-\w+\s+)*-i|\bperl\s+-\w*i|\btee\b|\bpatch\b|apply_patch|\b(cp|mv|rm|trash|touch|mkdir)\s"
    r"|\bgit\s+(-C\s+\S+\s+)?(apply|commit|merge|rebase|cherry-pick|checkout|switch|restore|pull|stash)\b"
    r"""|write_text|write_bytes|writeFile|open\([^)\n]*,\s*["'][wax]""")
ERROR_LINE = re.compile(r"error|fail|exception|denied|blocked|not found|no such|invalid|cannot|refused|timed? ?out", re.I)
CODEX_FAILED = re.compile(r"^\s*(Script (failed|error)|Exit code: [1-9]|(.*\n){0,4}Process exited with code [1-9])", re.I)


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict))


def error_line(text):
    lines = [l.strip() for l in text.splitlines()]
    lines = [l for l in lines if l and not re.match(r"(Exit code:? \d+|Script (failed|error)|Wall time.*|Output:)$", l, re.I)]
    return next((l for l in lines if ERROR_LINE.search(l)), lines[-1] if lines else "")[:300]


def squash(s):
    return re.sub(r"\b\d[\d.:]*(ms|s)?\b", "#", re.sub(r"\b[0-9a-f]{7,}\b", "#", s))


class Log:
    """What one log file says: last file change, last step, current error streak."""

    def __init__(self):
        self.changed = self.turn_start = 0
        self.open_turn = False
        self.cwd = ""
        self.calls = {}          # id -> (time, step, is_edit, repeat key, batch)
        self.last = None         # id of the latest call
        self.done = set()
        self.streak = []         # [(time, signature, line, step, repeat key, batch)]

    def call(self, id, t, name, arg, step, batch):
        self.calls[id] = (t, step, bool(EDIT_TOOL.search(name)), name + squash(arg), batch)
        self.last = id
        # counted even when the command fails: "write the file, then run the tests" did change a file
        if name in ("Bash", "exec", "shell", "exec_command") and SHELL_WRITE.search(arg):
            self.changed = max(self.changed, t)

    def result(self, id, t, failed, text):
        self.done.add(id)
        _, step, is_edit, key, batch = self.calls.get(id, (t, "", False, "", id))
        if failed:
            line = error_line(text)
            self.error(t, squash(line) or key, line or "failed with no message", step, key, batch)
            return
        if is_edit:
            self.changed = max(self.changed, t)
        if self.streak and self.streak[-1][4] == key:
            self.streak = []     # the call that kept failing now works

    def error(self, t, sig, line, step, key, batch):
        prev = self.streak[-1] if self.streak else None
        if prev and prev[1] == sig and t - prev[0] <= REPEAT_GAP:
            if prev[5] == batch:
                return           # parallel calls failing together are one attempt
        else:
            self.streak = []
        self.streak.append((t, sig, line, step, key, batch))


def records(path, wanted):
    with open(path, errors="replace") as f:
        for line in f:
            if any(w in line for w in wanted):   # most of the log is bulk we never need to parse
                try:
                    d = json.loads(line)
                except ValueError:
                    continue                      # last line still being written
                if d.get("timestamp"):
                    yield d, ts(d["timestamp"])


def read_claude(path):
    log = Log()
    for d, t in records(path, ('"type":"assistant"', '"type":"user"')):
        m = d.get("message") or {}
        if d.get("type") not in ("assistant", "user") or not isinstance(m.get("content"), list):
            continue
        if d.get("isApiErrorMessage"):
            line = error_line(text_of(m["content"]))
            log.error(t, squash(line), line, "calling the API", "api", d.get("uuid"))
            continue
        for b in m["content"]:
            if b.get("type") == "tool_use":
                i = b.get("input") or {}
                arg = i.get("command") or json.dumps(i, sort_keys=True)
                step = i.get("description") or i.get("command") or i.get("file_path") or b["name"]
                log.call(b["id"], t, b["name"], arg, str(step), m.get("id"))
            elif b.get("type") == "tool_result":
                log.result(b.get("tool_use_id"), t, b.get("is_error"), text_of(b.get("content")))
    return log


def read_codex(path):
    log = Log()
    for d, t in records(path, ('"session_meta"', '"event_msg"', '"response_item"')):
        p = d.get("payload") or {}
        kind = p.get("type")
        if d["type"] == "session_meta":
            log.cwd = p.get("cwd") or ""
        elif kind == "task_started":
            log.open_turn, log.turn_start = True, t
        elif kind in ("task_complete", "turn_aborted"):
            log.open_turn = False
        elif kind == "patch_apply_end" and p.get("success"):
            log.changed = max(log.changed, t)
        elif kind in ("function_call", "custom_tool_call"):
            arg = str(p.get("arguments") or p.get("input") or "")
            log.call(p.get("call_id"), t, p.get("name", ""), arg, f"{p.get('name')}: {arg}", p.get("call_id"))
        elif kind in ("function_call_output", "custom_tool_call_output"):
            out = text_of(p.get("output"))
            log.result(p.get("call_id"), t, CODEX_FAILED.search(out), out)
    return log


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def project(cwd, name=""):
    if "/scratch-workspaces/" in cwd:
        return name or "scratch session"
    path = Path(re.split(r"/\.claude/worktrees/", cwd)[0])
    path = next((p for p in (path, *path.parents) if (p / ".git").exists()), path)
    folder = path.name or cwd
    return f"{folder}: {name}" if name else folder


def claude_sessions(home, now):
    """(id, title, busy since or 0, what it waits for, logs) per running session."""
    for f in (home / ".claude/sessions").glob("*.json"):
        try:
            s = json.loads(f.read_text())
        except (ValueError, FileNotFoundError):
            continue                              # being rewritten, or just ended
        if not alive(s["pid"]):
            continue
        busy = 0 if s["status"] == "idle" else s["statusUpdatedAt"] / 1000
        logs = [*(home / ".claude/projects").glob(f"*/{s['sessionId']}.jsonl"),
                *(home / ".claude/projects").glob(f"*/{s['sessionId']}/subagents/**/*.jsonl")]
        since = min(busy or now, now - 3600)
        logs = [read_claude(p) for p in logs if p.stat().st_mtime >= since]
        waiting = (s.get("waitingFor") or "your answer") if s["status"] == "waiting" else ""
        yield s["sessionId"], "Claude, " + project(s["cwd"], s.get("name") or ""), busy, waiting, logs


def codex_sessions(home, now):
    # shortcut: Codex keeps no list of running sessions, so a turn left open by a crash counts as running
    # for up to a day while any other Codex process is up.
    if subprocess.run(["pgrep", "-i", "codex"], capture_output=True).returncode:
        return
    for root in (home / ".codex/sessions", home / "Library/Developer/Xcode/CodingAssistant/codex/sessions"):
        for p in root.glob("**/rollout-*.jsonl"):
            if p.stat().st_mtime >= now - 86400:
                log = read_codex(p)
                yield p.stem, "Codex, " + project(log.cwd), log.turn_start if log.open_turn else 0, "", [log]


def problems(sid, title, busy, waiting, logs, now):
    """[(key, title, message)]. The key is stable, so each problem is sent once."""
    found = []
    for log in logs:
        if len(log.streak) >= REPEATS and now - log.streak[-1][0] <= FRESH:
            _, _, line, step, *_ = log.streak[-1]
            msg = f"Same error {len(log.streak)} times: {line[:140]}" + (f" (while: {step[:60]})" if step else "")
            found.append((f"{sid}:error:{log.streak[0][0]}", title, msg))
    since = max([busy, *(l.changed for l in logs)])
    if busy and now - since >= NO_CHANGE:
        steps = [(l.calls[l.last][0], l.calls[l.last][1], l.last in l.done) for l in logs if l.last]
        if waiting:
            on = f"waiting for {waiting}"
        elif steps:
            _, step, finished = max(steps)
            on = ("last step: " if finished else "still running: ") + step
        else:
            on = "no steps logged"
        on = " ".join(on.split())[:150]
        found.append((f"{sid}:quiet:{since}", title, f"No file changed for {int(now - since) // 60} min, {on}"))
    return found


def notify(title, msg):
    # log text goes in as arguments, never into the script source
    script = ["on run argv", "display notification (item 2 of argv) with title (item 1 of argv)", "end run"]
    subprocess.run(["osascript", *(x for l in script for x in ("-e", l)), title, msg], check=True, timeout=30)


def main(dry):
    now, count, found = time.time(), 0, []
    for source in (claude_sessions, codex_sessions):
        try:
            for s in source(HOME, now):
                count += 1
                found += problems(*s, now)
        except Exception:                         # a changed log format must not fail silently
            traceback.print_exc()
            found.append((f"broken:{source.__name__}:{time.strftime('%F')}", "session-watch is broken",
                          f"{source.__name__} failed, see ~/.local/state/session-watch.log"))
    if dry:
        print(f"{count} running sessions, {len(found)} stuck")
        for _, title, msg in found:
            print(f"- {title}\n  {msg}")
        return
    try:
        sent = json.loads(STATE.read_text())
    except (FileNotFoundError, ValueError):
        sent = {}
    sent = {k: t for k, t in sent.items() if now - t < 7 * 86400}
    try:
        for key, title, msg in found:
            if key not in sent:
                notify(title, msg)
                sent[key] = now
                print(time.strftime("%F %T"), title, "|", msg, flush=True)
    finally:
        STATE.write_text(json.dumps(sent))        # its modified time also shows the last run


def test():
    now = int(time.time())  # whole seconds: a rounded microsecond turned 35 min into 34
    iso = lambda ago: datetime.fromtimestamp(now - ago * 60).astimezone().isoformat()
    n = iter(range(10**6))

    def step(ago, cmd, err=None, name="Bash", batch=None):
        i = f"t{next(n)}"
        arg = {"command": cmd} if name == "Bash" else {"file_path": cmd}
        return [{"type": "assistant", "timestamp": iso(ago), "message": {"id": batch or i, "content": [
                    {"type": "tool_use", "id": i, "name": name, "input": arg}]}},
                {"type": "user", "timestamp": iso(ago), "message": {"content": [
                    {"type": "tool_result", "tool_use_id": i, "is_error": err is not None, "content": err or "ok"}]}}]

    def check(rows, busy=0, waiting="", reader=read_claude):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as f:
            f.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)
            f.flush()
            log = reader(f.name)
        busy = now - busy * 60 if busy else log.turn_start if log.open_turn else 0
        return [m for _, _, m in problems("s", "t", busy, waiting, [log], now)]

    fail = lambda ago, err="Exit code 1\nran in 1.2s\nError: no module foo", **k: step(ago, "make test", err, **k)
    fix = step(4, "a.py", name="Edit")
    out = check(fail(6) + fix + fail(4, "Exit code 1\nran in 3.4s\nError: no module foo") + fail(2), busy=10)
    assert len(out) == 1 and "3 times: Error: no module foo" in out[0], out
    assert not check(fail(6) + fail(4))                                             # only twice
    assert not check(fail(6) + fail(5, "Error: other") + fail(4) + fail(2))         # not in a row
    assert not check(fail(6) + fail(4) + step(3, "make test") + fail(2))            # passed in between
    assert not check(fail(3, batch="b") + fail(3, batch="b") + fail(3, batch="b"))  # one parallel batch
    assert not check(fail(90) + fail(88) + fail(86))                                # old news

    assert "last step: make test" in check(step(40, "make test"), busy=45)[0]
    assert "No file changed for 35 min" in check(step(35, "a.py", name="Edit") + step(5, "ls"), busy=60)[0]
    assert not check(step(10, "a.py", name="Edit"), busy=60)
    assert check(step(10, "a.py", "Error: bad match", name="Edit"), busy=60)        # failed edit changed nothing
    assert not check(step(10, "cat > src/a.py <<X\nhi\nX"), busy=60)                # shell edit counts
    assert not check(step(90, "ls"), busy=5)                                        # new turn after a long idle
    assert not check(step(90, "ls"))                                                # idle, not stuck
    assert "waiting for permission" in check(step(40, "ls"), busy=40, waiting="permission")[0]
    for cmd in ("make 2>&1 | tail", "make >/dev/null", "make > /tmp/x.log", "awk '$1 > 5' f", "grep -- '->x' f"):
        assert not SHELL_WRITE.search(cmd), cmd
    for cmd in ("sed -i '' s/a/b/ f", "echo x >> notes.md", "git commit -m x", "python -c \"open('f', 'w')\""):
        assert SHELL_WRITE.search(cmd), cmd

    ev = lambda ago, **p: {"timestamp": iso(ago), "type": "event_msg", "payload": p}
    def cx(ago, i, out):
        item = lambda **p: {"timestamp": iso(ago), "type": "response_item", "payload": {"call_id": i, **p}}
        return [item(type="custom_tool_call", name="exec", input="run()"), item(type="custom_tool_call_output", output=[{"text": out}])]
    bad = "Script failed\nWall time 0.3 seconds\nOutput:\nError: boom"
    loop = [ev(40, type="task_started"), *cx(9, "a", bad), *cx(8, "b", bad), *cx(7, "c", bad)]
    out = check(loop, reader=read_codex)
    assert len(out) == 2 and "Error: boom" in out[0] and "No file changed for 40" in out[1], out
    assert not check([ev(40, type="task_started"), ev(9, type="patch_apply_end", success=True)], reader=read_codex)
    assert not check([ev(40, type="task_started"), ev(5, type="task_complete")], reader=read_codex)
    print("ok")


if __name__ == "__main__":
    test() if "--test" in sys.argv else main("--dry-run" in sys.argv)
