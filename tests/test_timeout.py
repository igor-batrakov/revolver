#!/usr/bin/env python3
"""The reviewer time limit (review_timeout_min): a codex or claude run that does not finish in time has its whole
process group killed and counts as a plain failure (never a limit); revo killed by SIGTERM takes its reviewers with
it; the setting is validated and editable. Stub CLIs, no network."""
import atexit
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVO = os.path.join(ROOT, "revo")
sys.path.insert(0, ROOT)
from revolver import chain  # noqa: E402
from revolver.config import Block  # noqa: E402
from revolver.engines import base, claude, codex  # noqa: E402
from revolver.target import Target  # noqa: E402

W = tempfile.mkdtemp(prefix="revo-timeout.")
atexit.register(shutil.rmtree, W, True)
PASS = FAIL = 0


def ok(name, cond, out=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"ok   {name}")
    else:
        FAIL += 1
        print(f"FAIL {name}")
        for line in str(out).splitlines()[-6:]:
            print(f"     | {line}")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a zombie still answers kill(0): ask ps for its state
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], stdout=subprocess.PIPE).stdout.decode().strip()
    return bool(st) and not st.startswith("Z")


def wait_gone(pid: int, t: float = 3.0) -> bool:
    end = time.monotonic() + t
    while time.monotonic() < end:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return not alive(pid)


BIN = os.path.join(W, "bin")
os.makedirs(BIN)


def stub(name: str, body: str) -> None:
    p = os.path.join(BIN, name)
    with open(p, "w") as f:
        f.write("#!/bin/sh\n" + body)
    os.chmod(p, 0o755)


PIDS = os.path.join(W, "pids")

# 1. capture_reviewer: a child that holds stdout and outlives the CLI is killed with it; the call returns promptly
stub("hang", f'sleep 300 &\necho $! > {PIDS}\necho partial\nsleep 300\n')
t0 = time.monotonic()
rc, out, stopped = base.capture_reviewer([os.path.join(BIN, "hang")], timeout=1)
took = time.monotonic() - t0
child = int(open(PIDS).read().strip())
ok("1 timed out, partial output kept, returned within the grace period",
   stopped == "timeout" and "partial" in out and took < 1 + base.TERM_GRACE + 2, f"{stopped} {took:.1f} {out!r}")
ok("1 the child holding stdout is killed too", wait_gone(child))
ok("1 no reviewer left registered", not base._ACTIVE)
rc, out, stopped = base.capture_reviewer(["/bin/echo", "fine"], timeout=5)
ok("1 a quick CLI: output, no timeout", rc == 0 and out == "fine" and not stopped)
rc, out, stopped = base.capture_reviewer([os.path.join(W, "missing")], timeout=5)
ok("1 a missing CLI: 127, no timeout", rc == 127 and not stopped)

# 1b. a member that ignores SIGTERM outlives the CLI that obeyed it: it is killed too
stub("stubborn", f"sh -c 'trap \"\" TERM; echo $$ > {PIDS}; exec sleep 300' >/dev/null 2>&1 &\nsleep 300\n")
rc, out, stopped = base.capture_reviewer([os.path.join(BIN, "stubborn")], timeout=1)
time.sleep(0.2)
ok("1b a member ignoring SIGTERM is killed after the timeout",
   stopped == "timeout" and wait_gone(int(open(PIDS).read().strip())), stopped)

# 1c. a helper that left the group (its own session) and holds the output: the call still returns
stub("escaped", f"python3 -c 'import os, time; os.setsid(); open(\"{PIDS}\", \"w\").write(str(os.getpid())); "
                "time.sleep(60)' &\nsleep 300\n")
t0 = time.monotonic()
rc, out, stopped = base.capture_reviewer([os.path.join(BIN, "escaped")], timeout=1)
took = time.monotonic() - t0
ok("1c an escaped helper holding stdout: returns within the grace periods",
   stopped == "timeout" and took < 1 + 2 * base.TERM_GRACE + 2, f"{stopped} {took:.1f}")
try:
    os.kill(int(open(PIDS).read().strip()), signal.SIGKILL)
except (ProcessLookupError, ValueError):
    pass

# 2. engines: a timeout is a plain failure; codex with "usage limit" in its partial log is still not a limit
REPO = os.path.join(W, "repo")
os.makedirs(REPO)
for a in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"],
          ["commit", "-q", "--allow-empty", "-m", "init"]):
    subprocess.run(["git", *a], cwd=REPO, check=True)
os.chdir(REPO)
os.environ["PATH"] = BIN + os.pathsep + os.environ["PATH"]
stub("codex", "echo \"ERROR: You've hit your usage limit. Try again at 12:20 PM.\"\nsleep 300\n")
ctx = chain.Ctx("revo", 1800, review_timeout=1)
res = codex.run(Block("sol", "codex", "gpt-x", "medium", role="required"), Target("commit", "HEAD"), ctx)
ok("2 codex timeout: fail, not limit, no reset time", not res.ok and res.kind == "fail" and not res.until, res.kind)
stub("claude", "sleep 300\n")
res = claude.run(Block("cl", "claude", "fable", "medium", role="required"), Target("commit", "HEAD"), ctx)
ok("2 claude timeout: fail", not res.ok and res.kind == "fail")
stub("codex", "echo \"ERROR: You've hit your usage limit. Try again at 12:20 PM.\"\nexit 1\n")
base._CANCEL_SIG[0] = signal.SIGTERM
try:
    # in a worker thread, as for parallel required blocks: there a cancel returns instead of raising
    box = []
    t = threading.Thread(target=lambda: box.append(codex.run(Block("sol", "codex", "gpt-x", "medium", role="required"),
                                                             Target("commit", "HEAD"), ctx)))
    t.start()
    t.join()
    res = box[0]
finally:
    base._CANCEL_SIG[0] = 0
ok("2 a cancelled run: codex is not started and records no limit", res.kind == "fail" and not res.until, res.kind)
res = codex.run(Block("sol", "codex", "gpt-x", "medium", role="required"), Target("commit", "HEAD"), ctx)
ok("2 control: the same output without a cancel is a limit", res.kind == "limit", res.kind)
base._CANCEL_SIG[0] = signal.SIGTERM
try:
    r = []
    t = threading.Thread(target=lambda: r.append(base.capture_reviewer([os.path.join(W, "missing")], timeout=5)))
    t.start()
    t.join()
    try:
        base.capture_reviewer([os.path.join(W, "missing")], timeout=5)
        raised = None
    except SystemExit as e:
        raised = e.code
finally:
    base._CANCEL_SIG[0] = 0
ok("2 a cancel is not lost: a worker gets \"cancel\", the main thread exits with 143",
   r and r[0][2] == "cancel" and raised == 143, (r, raised))
ok("2 the message names the time", base.timeout_message("m", 1800).endswith("за 30 мин (review_timeout_min), процесс остановлен")
   or base.timeout_message("m", 1800).endswith("in 30 min (review_timeout_min), the process was stopped"))

# 3. revo killed by SIGTERM: the reviewer (in its own process group) dies with it
CFG = os.path.join(W, "cfg", "revolver")
os.makedirs(CFG)
with open(os.path.join(CFG, "chain.json"), "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "cl", "engine": "claude", "model": "fable", "effort": "medium", "role": "required", "takes_over": "-"},
        {"id": "sol", "engine": "codex", "model": "gpt-x", "effort": "medium", "role": "required", "takes_over": "-"}]}, f)
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_", "AGY_", "REVO_", "GEMINI_"))}
ENV.update(HOME=os.path.join(W, "home"), XDG_CONFIG_HOME=os.path.join(W, "cfg"), XDG_STATE_HOME=os.path.join(W, "st"),
           REVO_LANG="ru", TMPDIR=W + "/")
os.makedirs(ENV["HOME"])
for name in ("claude", "codex"):
    stub(name, f"echo $$ >> {PIDS}\nsleep 300\n")
if os.path.exists(PIDS):
    os.remove(PIDS)
p = subprocess.Popen([REVO, "HEAD"], cwd=REPO, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
end = time.monotonic() + 10
while time.monotonic() < end and (not os.path.exists(PIDS) or len(open(PIDS).read().split()) < 2):
    time.sleep(0.05)
reviewers = [int(x) for x in open(PIDS).read().split()] if os.path.exists(PIDS) else []
p.send_signal(signal.SIGTERM)
try:
    p.wait(timeout=10)
    exited = True
except subprocess.TimeoutExpired:
    p.kill()
    exited = False
ok("3 both parallel reviewers started", len(reviewers) == 2, reviewers)
ok("3 SIGTERM: revo exits promptly with 143", exited and p.returncode == 143, p.returncode)
ok("3 SIGTERM: the reviewers are killed", all(wait_gone(x) for x in reviewers), reviewers)

# 3b. Ctrl+C (SIGINT to revo alone: the reviewers' groups no longer get it from the terminal)
os.remove(PIDS)
p = subprocess.Popen([REVO, "HEAD"], cwd=REPO, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
end = time.monotonic() + 10
while time.monotonic() < end and (not os.path.exists(PIDS) or len(open(PIDS).read().split()) < 2):
    time.sleep(0.05)
reviewers = [int(x) for x in open(PIDS).read().split()] if os.path.exists(PIDS) else []
p.send_signal(signal.SIGINT)
try:
    p.wait(timeout=10)
    exited = True
except subprocess.TimeoutExpired:
    p.kill()
    exited = False
ok("3b SIGINT: revo exits promptly, the reviewers are killed",
   exited and len(reviewers) == 2 and all(wait_gone(x) for x in reviewers), (p.returncode, reviewers))

# 3c. a gemini request in flight next to a reviewer CLI: SIGTERM still ends revo at once (as before the time limit)
import http.server  # noqa: E402
import threading  # noqa: E402


POSTED = threading.Event()


class Slow(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        POSTED.set()
        time.sleep(30)

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
threading.Thread(target=srv.serve_forever, daemon=True).start()
with open(os.path.join(CFG, "chain.json"), "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "cl", "engine": "claude", "model": "fable", "effort": "medium", "role": "required", "takes_over": "-"},
        {"id": "gem", "engine": "gemini", "model": "gemini-3.8-flash", "effort": "high", "role": "required",
         "takes_over": "-"}]}, f)
os.remove(PIDS)
# a real change: an empty commit gives gemini nothing to send, and no request would be in flight
with open(os.path.join(REPO, "a.py"), "w") as f:
    f.write("x = 1\n")
subprocess.run(["git", "add", "a.py"], cwd=REPO, check=True)
subprocess.run(["git", "commit", "-qm", "a"], cwd=REPO, check=True)
env = dict(ENV, GEMINI_API_KEY="k", REVO_GEMINI_TEST_URL=f"http://127.0.0.1:{srv.server_address[1]}")
p = subprocess.Popen([REVO, "HEAD"], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
end = time.monotonic() + 10
while time.monotonic() < end and not (os.path.exists(PIDS) and POSTED.is_set()):
    time.sleep(0.05)
posted = POSTED.is_set()
t0 = time.monotonic()
p.send_signal(signal.SIGTERM)
try:
    p.wait(timeout=10)
    exited = True
except subprocess.TimeoutExpired:
    p.kill()
    exited = False
reviewers = [int(x) for x in open(PIDS).read().split()] if os.path.exists(PIDS) else []
ok("3c SIGTERM with a gemini request in flight: exit 143 at once, the CLI killed",
   posted and exited and p.returncode == 143 and time.monotonic() - t0 < 3 and reviewers and all(wait_gone(x) for x in reviewers),
   (p.returncode, reviewers))

# 4. the setting: default 30, validated, editable through apply
def revo(*args, stdin=None):
    r = subprocess.run([REVO, *args], cwd=REPO, env=ENV, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return r.returncode, r.stdout.decode()


rc, out = revo("ls", "--json")
d = json.loads(out)
ok("4 default review_timeout_min 30", d.get("effective_settings", {}).get("review_timeout_min") == 30, out[:300])
for bad in (0, 241, True, "30"):
    with open(os.path.join(CFG, "chain.json")) as f:
        c = json.load(f)
    c["review_timeout_min"] = bad
    with open(os.path.join(CFG, "chain.json"), "w") as f:
        json.dump(c, f)
    rc, out = revo("ls", "--json")
    ok(f"4 review_timeout_min {bad!r} refused", rc != 0 and '"invalid_value"' in out, out[:300])
c.pop("review_timeout_min")
with open(os.path.join(CFG, "chain.json"), "w") as f:
    json.dump(c, f)
rc, out = revo("ls", "--json")
rev = json.loads(out)["config_rev"]
rc, out = revo("apply", stdin=json.dumps({"schema": 2, "base": rev, "settings": {"review_timeout_min": 45}}).encode())
with open(os.path.join(CFG, "chain.json")) as f:
    saved = json.load(f)
ok("4 apply sets review_timeout_min", rc == 0 and saved.get("review_timeout_min") == 45, out[:300])

print(f"total: {PASS} ok, {FAIL} fail (test directory: {W})")
sys.exit(1 if FAIL else 0)
