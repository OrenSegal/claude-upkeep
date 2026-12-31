#!/usr/bin/python3
"""Stop headless browsers, dev servers and test runners left behind by coding agents.

Run by launchd (com.orensegal.agent-reaper) every 15 minutes.
  agent-reaper.py            stop leftovers, write the report, check free disk
  agent-reaper.py --dry-run  print what it sees; change nothing
  agent-reaper.py --test     self-check of the decision rules
"""
import ctypes
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

GRACE = 2 * 3600        # after the session ends
QUIET = 30 * 60         # also unused for this long: two checks in a row
CPU_BUSY = 0.01         # share of one core between checks that counts as use
DISK_LOW = 20 * 10**9
DISK_REARM = 22 * 10**9  # why: free space hovering at 20 GB must not notify every run

STATE_DIR = Path(os.environ.get("AGENT_REAPER_STATE", Path.home() / ".local/state/agent-reaper"))
SESSIONS = Path.home() / ".claude/sessions"

AGENTS = {"claude", "codex", "opencode", "gemini", "agy", "cursor-agent"}
CI = re.compile(r"gh-runner|actions-runner|Runner\.(Listener|Worker)")
INTERPRETERS = re.compile(r"^(node|bun|deno|python[\d.]*|ruby|php)$", re.I)
BROWSERS = re.compile(r"chrome|chromium|headless_shell|firefox|msedge|microsoft edge|webkit|playwright", re.I)
SERVER = re.compile(
    r"(^|[\s/])("
    r"vite(\.js)?(?!\s+(build|optimize))|next-server|next(\.js)?\s+(dev|start)|nuxt\s+dev|astro\s+(dev|preview)|"
    r"webpack-dev-server|webpack(\.js)?\s+serve|react-scripts(\.js)?\s+start|ng\s+serve|storybook\s+dev|"
    r"expo\s+start|wrangler(\.js)?\s+dev|http-server|live-server|browser-sync|nodemon|"
    r"(npm|pnpm|yarn|bun)\s+(run\s+)?(dev|start|serve|preview)|"
    r"uvicorn|gunicorn|hypercorn|flask\s+run|streamlit\s+run|mkdocs\s+serve|manage\.py\s+runserver"
    r")(?=[\s:]|$)|\s-m\s+(http\.server|uvicorn|flask\s.*run)\b|^\S*php\s+-S\s|^\S*hugo\s+server")
RUNNER = re.compile(
    r"(^|[\s/(])("
    r"vitest(\.mjs)?|jest(\.js)?|mocha(\.js)?|ava|karma|playwright(\.js)?\s+test|cli\.js\s+test|cypress\s+run|"
    r"(npm|pnpm|yarn|bun)\s+(run\s+)?test\S*|pytest|py\.test"
    r")(?=[\s:)]|$)|\s-m\s+(pytest|unittest)\b|^\S*node\s.*--test\b|^\S*(go|cargo|swift)\s+test\b|"
    r"^\S*xcodebuild\s.*\btest(-without-building)?\b")
TOOLS = re.compile(r"^(node|bun|deno|python[\d.]*|npm|pnpm|yarn|go|cargo|swift|xcodebuild|ruby|php|hugo|"
                   r"next-server.*|vite.*|vitest.*)$", re.I)


class Proc:
    def __init__(self, pid, ppid, start, exe, cmd, cpu=0.0, tty="??", stat="S", sid=None, cpid=None):
        self.pid, self.ppid, self.start, self.exe, self.cmd = pid, ppid, start, exe, cmd
        self.cpu, self.tty, self.stat, self.sid, self.cpid = cpu, tty, stat, sid, cpid
        self.key = "%d:%d" % (pid, start)
        self.name = os.path.basename(exe)


def is_agent(p):
    return p.name in AGENTS or "/claude/versions/" in p.exe


def kind(p, listening):
    if BROWSERS.search(p.name):
        return "headless browser" if re.search(r"\s--?headless\b", p.cmd) and "--type=" not in p.cmd else None
    if not TOOLS.match(p.name):
        return None
    if RUNNER.search(p.cmd):
        return "test runner"
    if SERVER.search(p.cmd):
        return "dev server"
    if listening and (p.sid or p.cpid) and INTERPRETERS.match(p.name) and not re.search(r"\bmcp\b", p.cmd):
        return "unknown server"
    return None


def decide(procs, conns, live_sids, old, now):
    """Pure. Returns (new state, trees to stop, report rows)."""
    kids = {}
    for p in procs.values():
        kids.setdefault(p.ppid, []).append(p)

    def ancestors(p):
        seen = {p.pid}
        while p.ppid > 1 and p.ppid in procs and p.ppid not in seen:
            p = procs[p.ppid]
            seen.add(p.pid)
            yield p

    def tree(p):
        out, todo = {}, [p]
        while todo:
            q = todo.pop()
            if q.pid not in out:
                out[q.pid] = q
                todo += kids.get(q.pid, [])
        return out

    listening = {c["pid"] for c in conns if c["peer"] is None}
    matched = {p.pid: k for p in procs.values() for k in [kind(p, p.pid in listening)] if k}
    state, stop, rows = {}, [], []
    for pid, what in matched.items():
        p, up = procs[pid], list(ancestors(procs[pid]))
        if any(CI.search(q.cmd) for q in [p] + up):
            continue
        rec = dict(old.get(p.key, {}))
        sid = next((q.sid for q in [p] + up if q.sid), None)
        cpid = next((q.pid if is_agent(q) else q.cpid for q in [p] + up if q.cpid or is_agent(q)), None)
        rec["sid"], rec["cpid"] = sid or rec.get("sid"), cpid or rec.get("cpid")

        mine = tree(p)
        cpu = sum(q.cpu for q in mine.values()) + sum(q.cpu for q in up if not is_agent(q))
        ports = {c["port"] for c in conns if c["peer"] is None and c["pid"] in mine}
        inside = {c["port"] for c in conns if c["peer"] is not None and c["pid"] in mine}
        use = None
        if any(c["peer"] is not None and c["pid"] in mine and c["port"] in ports and c["peer"] not in inside
               for c in conns):
            use = "a client is connected"
        elif any(is_agent(q) for q in mine.values()):
            use = "an agent runs inside it"
        elif "+" in p.stat and p.tty != "??":
            use = "open in a terminal"
        elif "t" in rec:
            spent = cpu - rec["cpu"]  # why: negative means a child came and went, which is activity
            if spent < 0 or spent > max(0.5, CPU_BUSY * (now - rec["t"])):
                use = "using CPU"
        if use or "busy" not in rec:
            rec["busy"] = now
        rec["cpu"], rec["t"] = cpu, now
        state[p.key] = rec

        root = not any(q.pid in matched for q in up)
        row = {"proc": p, "what": what}
        if not (rec.get("sid") or rec.get("cpid")):
            # A terminal on an untagged process means a person started it.
            if p.tty == "??" and root and any(q.exe.endswith("/Claude.app/Contents/MacOS/Claude") for q in up):
                rows.append(dict(row, group="app", why="the app does not record which session"))
            elif p.tty == "??" and root:
                parent = up[-1].name if up else "nothing, its parent is gone"
                rows.append(dict(row, group="unknown", why="no agent tag; started under: " + parent))
            continue
        claude = procs.get(rec.get("cpid"))
        alive = (claude is not None and is_agent(claude)) or any(is_agent(q) for q in up) or rec.get("sid") in live_sids
        if alive:
            rec.pop("ended", None)
            rec.pop("termed", None)
            if root:
                rows.append(dict(row, group="open", why="session still open"))
            continue
        rec.setdefault("ended", now)
        if not root:
            continue
        ended = "session " + (rec.get("sid") or "?")[:8]
        due = max(rec["ended"] + GRACE, rec["busy"] + QUIET)
        if what == "unknown server":
            rows.append(dict(row, group="unknown", why=ended + " ended, but this is not a known dev server"))
        elif use:
            rows.append(dict(row, group="use", why="%s ended; %s" % (ended, use)))
        elif now >= due:
            stop.append((p, list(mine.values()), "termed" in rec))
            rec.setdefault("termed", now)
            rows.append(dict(row, group="stopped", why=ended + " ended"))
        else:
            rows.append(dict(row, group="waiting", why="%s ended; stops after %s" % (
                ended, time.strftime("%H:%M", time.localtime(due)))))
    return state, stop, rows


def tags(pid):
    """Session tags from the process's start-up environment.
    why: `ps -E` loses them once Node retitles itself, as next-server and vitest do."""
    mib, size = (ctypes.c_int * 3)(1, 49, pid), ctypes.c_size_t(1 << 20)  # CTL_KERN, KERN_PROCARGS2
    buf = ctypes.create_string_buffer(size.value)
    if ctypes.CDLL(None).sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return None, None
    raw = buf.raw[:size.value]
    sid = re.search(rb"\0CLAUDE_CODE_SESSION_ID=([0-9A-Za-z-]+)\0", raw)
    cpid = re.search(rb"\0CLAUDE_PID=(\d+)\0", raw)
    return sid and sid.group(1).decode(), cpid and int(cpid.group(1))


def ps(*columns):
    args = ["/bin/ps", "-axww"] + [a for c in columns for a in ("-o", c + "=")]
    return subprocess.run(args, stdout=subprocess.PIPE, check=True, env={"LC_ALL": "C"}).stdout.decode(
        "utf-8", "replace").splitlines()


def seconds(text):
    days, _, clock = text.rpartition("-")
    total = 0.0
    for part in clock.split(":"):
        total = total * 60 + float(part)
    return total + 86400 * int(days or 0)


def snapshot(with_tags=True):
    exes = dict((int(a), b.strip()) for a, b in (l.strip().split(None, 1) for l in ps("pid", "comm") if len(l.split()) > 1))
    procs = {}
    for line in ps("pid", "ppid", "stat", "tty", "time", "lstart", "command"):
        f = line.split(None, 10)
        if len(f) < 11:
            continue
        pid = int(f[0])
        start = int(time.mktime(time.strptime(" ".join(f[5:10]), "%a %b %d %H:%M:%S %Y")))
        sid, cpid = tags(pid) if with_tags else (None, None)
        procs[pid] = Proc(pid, int(f[1]), start, exes.get(pid, ""), f[10].strip(), seconds(f[4]), f[3], f[2], sid, cpid)
    return procs


def connections():
    out = subprocess.run(["/usr/sbin/lsof", "-nP", "-iTCP", "-sTCP:LISTEN,ESTABLISHED", "-F", "pn"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
    if not out:
        raise RuntimeError("lsof returned nothing, so use cannot be checked")
    conns, pid = [], None
    for line in out.splitlines():
        if line[0] == "p":
            pid = int(line[1:])
        elif line[0] == "n":
            here, _, peer = line[1:].partition("->")
            conns.append({"pid": pid, "port": here.rpartition(":")[2], "peer": peer.rpartition(":")[2] if peer else None})
    return conns


def live_sessions(procs):
    live = set()
    for f in os.listdir(SESSIONS):  # raises if the folder is gone: then nothing may be stopped
        if f.endswith(".json"):
            try:
                s = json.loads((SESSIONS / f).read_text())
                p = procs.get(int(s["pid"]))
                if p and is_agent(p):
                    live.add(s["sessionId"])
            except FileNotFoundError:
                pass  # the session closed while we were reading
    return live


def log(text):
    print(time.strftime("%F %T"), text, flush=True)


def notify(title, text):
    r = subprocess.run(["/usr/bin/osascript", "-e", "on run argv", "-e",
                        "display notification (item 1 of argv) with title (item 2 of argv)", "-e", "end run", text, title],
                       stdout=subprocess.DEVNULL)
    log("notified: %s. %s%s" % (title, text, "" if r.returncode == 0 else " (osascript failed)"))
    return r.returncode == 0


def stop_trees(stops):
    fresh = snapshot(with_tags=False)
    for root, members, again in stops:
        sig = signal.SIGKILL if again else signal.SIGTERM  # why: KILL only if TERM did nothing for a whole interval
        hit = []
        for p in members:
            q = fresh.get(p.pid)
            if q and q.start == p.start:
                try:
                    os.kill(p.pid, sig)
                    hit.append(p.pid)
                except ProcessLookupError:
                    pass
                except PermissionError as e:
                    log("cannot stop %d: %s" % (p.pid, e))
        log("%s %s: %s" % (sig.name, hit, root.cmd[:160]))


def report(rows, free):
    titles = [("unknown", "CAN'T TELL WHO STARTED IT, OR WHAT IT IS (left running)"),
              ("app", "STARTED FROM THE CLAUDE APP'S PREVIEW PANE (left running)"), ("stopped", "STOPPED THIS RUN"),
              ("waiting", "SESSION ENDED, WAITING"), ("use", "SESSION ENDED, STILL IN USE (left running)"),
              ("open", "SESSION STILL OPEN (left running)")]
    out = ["Checked %s. Free disk: %.0f GB." % (time.strftime("%F %H:%M"), free / 1e9)]
    for group, title in titles:
        out += ["", title]
        found = [r for r in rows if r["group"] == group]
        out += ["  %d  %s, since %s. %s\n      %s" % (
            r["proc"].pid, r["what"], time.strftime("%b %d %H:%M", time.localtime(r["proc"].start)), r["why"],
            r["proc"].cmd[:200]) for r in found] or ["  none"]
    return "\n".join(out) + "\n"


def main(dry):
    path = STATE_DIR / "state.json"
    try:
        saved = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        saved = {}  # every clock starts again, so a lost file can only delay a stop
    # Disk first: it must work even if the process checks below fail.
    free = shutil.disk_usage("/System/Volumes/Data").free
    low = saved.get("disk_low", False)
    if not dry:
        if free < DISK_LOW and not low:
            low = notify("Low disk space", "%.1f GB free." % (free / 1e9))
        elif free >= DISK_REARM:
            low = False
        saved["disk_low"] = low
        save(path, saved)

    procs = snapshot()
    state, stops, rows = decide(procs, connections(), live_sessions(procs), saved.get("procs", {}), time.time())
    text = report(rows, free)
    if dry:
        print(text.replace("STOPPED THIS RUN", "WOULD STOP NOW"))
        return
    unknown = {r["proc"].key for r in rows if r["group"] == "unknown"}
    # why: state is saved before the kill, so a crash here cannot repeat TERM forever.
    save(path, {"disk_low": low, "procs": state, "unknown": sorted(unknown)})
    if stops:
        stop_trees(stops)
    (STATE_DIR / "report.txt").write_text(text)
    new = unknown - set(saved.get("unknown", []))
    if new:
        notify("Agent cleanup", "%d process(es) with unclear origin. See ~/.local/state/agent-reaper/report.txt" % len(new))


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def self_test():
    H, T = 3600, 1_000_000
    shell = "/x/chrome-headless-shell"

    def run(p, *others, conns=(), live=(), ended=3 * H, busy=3 * H, cpu=0.0, old=None):
        if old is None:
            old = {p.key: {"sid": p.sid, "cpid": p.cpid, "ended": T - ended, "busy": T - busy, "cpu": cpu, "t": T - 900}}
        state, stop, rows = decide({q.pid: q for q in (p,) + others}, list(conns), set(live), old, T)
        return [q.pid for _, m, _ in stop for q in m], [r["group"] for r in rows], state

    def browser(**k):
        k = dict(dict(sid="s1", cpid=50), **k)
        return Proc(10, 1, 100, shell, shell + " --headless", **k)

    claude = Proc(50, 1, 90, "/a/claude", "claude")
    b = browser()
    assert run(b)[:2] == ([10], ["stopped"])
    assert run(b, ended=H)[:2] == ([], ["waiting"])
    assert run(b, old={})[:2] == ([], ["waiting"]), "the clock starts when the end is first seen"
    assert run(b, busy=600)[:2] == ([], ["waiting"]), "used at the last check"
    assert run(browser(cpu=60.0))[:2] == ([], ["use"])
    assert run(b, claude)[:2] == ([], ["open"])
    assert "ended" not in run(b, live=["s1"])[2][b.key], "a resumed session resets the clock"
    assert run(b, Proc(50, 1, 90, "/bin/ls", "ls"))[0] == [10], "a reused pid is not the session"
    assert run(browser(sid=None, cpid=None), old={})[:2] == ([], ["unknown"])
    assert run(browser(sid=None, cpid=None, tty="ttys001"), old={})[:2] == ([], [])
    assert run(browser(sid=None, cpid=None), old={b.key: {"sid": "s1", "cpid": 50, "ended": T - 3 * H, "busy": T - 3 * H,
                                                         "cpu": 0, "t": T - 900}})[0] == [10], "remembered owner"
    # An MCP server passes on a session ID (stale after /clear) without CLAUDE_PID.
    mcp = Proc(40, 50, 95, "/x/browse", "browse mcp", sid="s2")
    child = Proc(10, 40, 100, shell, shell + " --headless", sid="s2")
    groups, state = run(child, mcp, claude, old={})[1:]
    assert groups == ["open"], groups
    assert run(child, claude, old=state)[1] == ["open"], "the MCP server died, the session did not"
    app = Proc(30, 1, 90, "/Applications/Claude.app/Contents/MacOS/Claude", "Claude")
    preview = Proc(10, 30, 100, "/x/node", "node /p/.bin/vite")
    assert run(preview, app, old={})[:2] == ([], ["app"])
    helper = Proc(11, 10, 100, shell, shell + " --type=renderer --headless", sid="s1", cpid=50)
    assert sorted(run(b, helper)[0]) == [10, 11]

    listen = {"pid": 10, "port": "5173", "peer": None}
    assert run(b, conns=[listen])[0] == [10]
    assert run(b, conns=[listen, {"pid": 10, "port": "5173", "peer": "6000"}])[1] == ["use"]
    own = [listen, {"pid": 10, "port": "5173", "peer": "6000"}, {"pid": 11, "port": "6000", "peer": "5173"}]
    assert sorted(run(b, helper, conns=own)[0]) == [10, 11], "its own helper is not a client"

    chrome = Proc(10, 1, 100, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "Google Chrome", sid="s1")
    assert run(chrome)[:2] == ([], []), "a normal Chrome window is never touched"
    ci = Proc(9, 1, 100, "/bin/bash", "/bin/bash /Users/x/actions-runner/run.sh")
    job = Proc(10, 9, 100, "/x/xcodebuild", "xcodebuild -scheme A test", sid="s1", cpid=50)
    assert run(job, ci)[:2] == ([], [])

    def what(exe, cmd, listening=False):
        return kind(Proc(10, 1, 100, exe, cmd, sid="s1"), listening)

    for cmd in ("node /p/node_modules/.bin/vite", "node /p/node_modules/vite/bin/vite.js --port 3", "npm run dev",
                "node /p/.bin/next dev", "python3 -m http.server 80"):
        assert what(cmd.split()[0], cmd) == "dev server", cmd
    assert what("next-server (v15", "next-server (v15.1.0)") == "dev server"
    for cmd in ("node /p/node_modules/.bin/vitest", "node (vitest 1)", "node /p/jest.js", "python3 -m pytest -q", "npm test",
                "node /p/node_modules/.bin/playwright test"):
        assert what(cmd.split()[0], cmd) == "test runner", cmd
    for cmd in ("node /p/.bin/vite build", "bash merge-train.sh land", "zsh -c npm run dev", "browse serve", "rg vitest",
                "git fsmonitor--daemon run", "node /p/.bin/swift-mcp", "node build.js", "claude --headless"):
        assert what(cmd.split()[0], cmd) is None, cmd
    assert what("node", "node server.js", True) == "unknown server"
    assert what("node", "node my-mcp/index.js", True) is None
    assert seconds("1:02.50") == 62.5 and seconds("2-01:00:00") == 176400
    print("self-test passed")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--test"]:
        self_test()
    elif args in ([], ["--dry-run"]):
        main(bool(args))
    else:
        sys.exit(__doc__)
