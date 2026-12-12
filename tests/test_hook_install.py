#!/usr/bin/env python3
"""revo doctor and revo hook install: the agy hook registry in a temporary HOME, nothing live.
The test deletes nothing: every scenario has its own HOME."""
import hashlib
import atexit
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile

W = tempfile.mkdtemp(prefix="revo-hookinst.")
# the test directory is removed on exit, even after a failure
atexit.register(shutil.rmtree, W, True)
# revo doctor checks the agy hook only while agy is allowed: a copy with the kill switch off (tests/tree_copy.sh)
ROOT = os.path.join(W, "src")
subprocess.run(["bash", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tree_copy.sh"),
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ROOT], check=True)
REVO = os.path.join(ROOT, "revo")
SRC = os.path.join(ROOT, "revolver", "hookscripts", "agy-review-hook.py")
Q = shlex.quote(SRC)   # in registry commands as install writes them: a checkout path may contain spaces
STUB = os.path.join(W, "stub")
os.makedirs(STUB)
for name in ("codex", "agy", "claude"):
    with open(os.path.join(STUB, name), "w") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(os.path.join(STUB, name), 0o755)
PASS = FAIL = 0
N = 0


def ok(name, cond, info=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"ok   {name}")
    else:
        FAIL += 1
        print(f"FAIL {name}\n     | {str(info)[-700:]}")


def home(agy_on=True):
    """A new HOME with XDG inside; returns (env, registry path, where the hook goes)."""
    global N
    N += 1
    h = os.path.join(W, f"h{N}")
    os.makedirs(h)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_", "AGY_", "REVO_", "XDG_"))}
    env.update(HOME=h, PATH=f"{STUB}:/usr/bin:/bin", XDG_CONFIG_HOME=os.path.join(h, "cfg"),
               XDG_STATE_HOME=os.path.join(h, "st"), XDG_DATA_HOME=os.path.join(h, "data"),
               REVO_LANG="ru")   # text checks are in Russian whatever the machine locale
    # agy is off in the built-in defaults; doctor checks its hook only for an enabled agy block
    if agy_on:
        subprocess.run([REVO, "on", "3"], capture_output=True, cwd="/", env=env, check=True)
    return env, os.path.join(h, ".gemini", "config", "hooks.json"), os.path.join(h, "data", "revolver",
                                                                                   "agy-review-hook.py")


def revo(env, *args):
    p = subprocess.run([REVO, *args], capture_output=True, text=True, cwd="/", env=env)
    return p.returncode, p.stdout + p.stderr


def doctor(env):
    p = subprocess.run([REVO, "doctor", "--json"], capture_output=True, text=True, cwd="/", env=env)
    try:
        d = json.loads(p.stdout)
    except ValueError:
        d = {}
    return p.returncode, d, {c["name"]: c for c in d.get("checks", [])}


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def write(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj))


# 1. no registry: doctor reports hook:agy (exit 1), the rest is ok
env, reg, dest = home()
rc, d, c = doctor(env)
ok("1 no registry: doctor exit 1, hook_missing", rc == 1 and d.get("ok") is True and d.get("healthy") is False
   and c["hook:agy"]["code"] == "hook_missing" and c["cli:codex"]["ok"] and c["config"]["ok"]
   and c["hook:claude"]["ok"], d)

# 2. hook install without --yes: preview only
rc, out = revo(env, "hook", "install")
ok("2 nothing written without --yes", rc == 0 and "--yes" in out and not os.path.exists(reg)
   and not os.path.exists(dest), out)

# 3. --yes: hook copy, registry entry, doctor is healthy; no backup needed
rc, out = revo(env, "hook", "install", "--yes")
data = json.load(open(reg)) if os.path.exists(reg) else {}
ok("3 installed: the copy matches, an entry with matcher .*", rc == 0 and sha(dest) == sha(SRC)
   and data["revolver-agy-review"]["PreToolUse"][0]["matcher"] == ".*"
   and dest in data["revolver-agy-review"]["PreToolUse"][0]["hooks"][0]["command"], (out, data))
ok("3 no backup: there was no registry", "не нужен" in out
   and not [f for f in os.listdir(os.path.dirname(reg)) if ".bak-revo-" in f], out)
rc, d, c = doctor(env)
ok("3 doctor healthy", rc == 0 and d.get("healthy") is True and c["hook:agy"]["ok"], d)
rc, out = revo(env, "hook", "install", "--yes")
ok("3 repeated install: \"already installed\"", rc == 0 and "уже установлен" in out, out)

# 4. an edited installed copy: the hook does not count
with open(dest, "a") as f:
    f.write("# правка\n")
rc, d, c = doctor(env)
ok("4 copy edited: hook_stale, exit 1", rc == 1 and c["hook:agy"]["code"] == "hook_stale", d)
rc, out = revo(env, "hook", "install", "--yes")
rc2, d, c = doctor(env)
ok("4 reinstall fixes it", rc == 0 and rc2 == 0 and sha(dest) == sha(SRC), (out, d))

# 5. other entries are kept, the old registry is backed up byte for byte
env, reg, dest = home()
other = {"mine": {"PreToolUse": [{"matcher": "shell", "hooks": [{"type": "command", "command": "/bin/true"}]}]}}
write(reg, other)
before = open(reg, "rb").read()
rc, out = revo(env, "hook", "install", "--yes")
data = json.load(open(reg))
baks = [f for f in os.listdir(os.path.dirname(reg)) if ".bak-revo-" in f]
ok("5 the other entry intact, ours added", rc == 0 and data["mine"] == other["mine"] and "revolver-agy-review" in data,
   (out, data))
ok("5 the backup is the old file byte for byte", len(baks) == 1
   and open(os.path.join(os.path.dirname(reg), baks[0]), "rb").read() == before, baks)

# 6. an entry with a matcher other than ".*" does not count
env, reg, dest = home()
write(reg, {"x": {"PreToolUse": [{"matcher": "run_command", "hooks": [{"type": "command",
                                                                        "command": f"python3 -I {Q}"}]}]}})
rc, d, c = doctor(env)
ok("6 matcher other than .*: hook_stale", rc == 1 and c["hook:agy"]["code"] == "hook_stale", d)

# 7. a file with the same sha is already registered (a hand-made copy elsewhere): installed, install writes nothing
env, reg, dest = home()
write(reg, {"agy-review-outside-repo": {"PreToolUse": [{"matcher": ".*", "hooks": [
    {"type": "command", "command": f"/usr/bin/python3 -I {Q}", "timeout": 10}]}]}})
before = open(reg, "rb").read()
rc, d, c = doctor(env)
rc2, out = revo(env, "hook", "install", "--yes")
ok("7 our sha in another entry: healthy, install changes nothing", rc == 0 and rc2 == 0 and "уже установлен" in out
   and open(reg, "rb").read() == before and not os.path.exists(dest), (d, out))

# 8. an unreadable registry: install refuses and leaves the file alone
env, reg, dest = home()
write(reg, "{not json")
rc, out = revo(env, "hook", "install", "--yes")
ok("8 broken registry: exit 2, the file unchanged, no copy", rc == 2 and open(reg).read() == "{not json"
   and not os.path.exists(dest), out)
rc, d, c = doctor(env)
ok("8 doctor: registry_invalid", rc == 1 and c["hook:agy"]["code"] == "registry_invalid", d)
rc, out = revo(env, "hook", "install")
ok("8 without --yes on a broken registry: an error right away, not \"repeat with --yes\"", rc == 2 and "--yes" not in out, out)

# 9. agy is off in the chain: doctor does not check its hook; a missing CLI is a problem
env, reg, dest = home()
write(os.path.join(env["XDG_CONFIG_HOME"], "revolver", "chain.json"),
      {"chain": [{"id": "c", "engine": "claude", "model": "m", "effort": "low", "takes_over": "-"},
                 {"id": "g", "engine": "agy", "model": "m", "effort": "low", "on": False}]})
rc, d, c = doctor(env)
ok("9 claude only: healthy without the agy hook", rc == 0 and "hook:agy" not in c and "cli:agy" not in c, d)
# doctor looks for CLIs only via PATH, as the review itself does: fixed directories (/opt/homebrew/bin…) do not
# count, without them in PATH the review would get "command not found"
env["PATH"] = "/usr/bin:/bin"
rc, d, c = doctor(env)
ok("9 claude not in PATH: cli_missing", rc == 1 and c["cli:claude"]["code"] == "cli_missing", d)

# 10. a broken config: doctor reports it rather than crashing
env, reg, dest = home()
write(os.path.join(env["XDG_CONFIG_HOME"], "revolver", "chain.json"), "{")
rc, d, c = doctor(env)
ok("10 broken chain.json: config: invalid_json", rc == 1 and c["config"]["code"] == "invalid_json", d)

# 12. the interpreter in the hook command is gone: the hook does not work; install writes its own entry with a live python
env, reg, dest = home()
write(reg, {"old": {"PreToolUse": [{"matcher": ".*", "hooks": [
    {"type": "command", "command": f"/нет/python3 -I {Q}"}]}]}})
rc, d, c = doctor(env)
rc2, out = revo(env, "hook", "install", "--yes")
rc3, d3, c3 = doctor(env)
ok("12 no interpreter: hook_stale; install fixes it with its own entry", rc == 1 and c["hook:agy"]["code"] == "hook_stale"
   and rc2 == 0 and rc3 == 0 and c3["hook:agy"]["ok"], (d, out, d3))

# 12e. the interpreter is there but does not start (same sha): the test call fails — doctor hook_probe_failed;
# install does not answer "already installed" but writes its own entry with a live python
env, reg, dest = home()
badpy = os.path.join(env["HOME"], "bin", "python3")
write(badpy, "#!/bin/sh\nexit 1\n")
os.chmod(badpy, 0o755)
write(reg, {"old": {"PreToolUse": [{"matcher": ".*", "hooks": [
    {"type": "command", "command": f"{shlex.quote(badpy)} -I {Q}", "timeout": 10}]}]}})
rc, d, c = doctor(env)
rc2, out = revo(env, "hook", "install", "--yes")
rc3, d3, c3 = doctor(env)
ok("12e interpreter does not start: hook_probe_failed; install fixes it", rc == 1
   and c["hook:agy"]["code"] == "hook_probe_failed" and rc2 == 0 and "уже установлен" not in out and rc3 == 0
   and c3["hook:agy"]["ok"], (d, out, d3))

# 12f. the test call does not depend on the current repository and does not touch the hook's log: doctor and
# hook install from a repository whose .git/config links to a file inside the work tree
env, reg, dest = home()
rc0, _ = revo(env, "hook", "install", "--yes")
logdir = os.path.join(env["HOME"], ".gemini", "antigravity-cli")
os.makedirs(logdir, exist_ok=True)
repo = os.path.join(W, "repo-12f")
os.makedirs(os.path.join(repo, ".git"))
write(os.path.join(repo, "cfg"), "[core]\n")
os.symlink(os.path.join(repo, "cfg"), os.path.join(repo, ".git", "config"))
p = subprocess.run([REVO, "doctor", "--json"], cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
c = {x["name"]: x for x in json.loads(p.stdout).get("checks", [])}
p2 = subprocess.run([REVO, "hook", "install"], cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
ok("12f test call: independent of .git/config, log untouched", rc0 == 0 and c["hook:agy"]["ok"]
   and "уже установлен" in p2.stdout.decode() and os.listdir(logdir) == [], (c.get("hook:agy"), p2.stdout, os.listdir(logdir)))

# 12a. the hook is just an argument and something else runs (python3 -c …): does not count
for bad in (f"python3 -c 'print(1)' {Q}", f"/bin/sh -c true {Q}", f"python3 {Q}", f"python3 -I {Q} --x",
            'python3 -I "~/h.py"', "python3 -I h.py"):
    env, reg, dest = home()
    # for "~/h.py" a real hook sits where a wrongly expanded path would point: the check must not find it.
    # "h.py" (relative) is rejected by its form and needs no file: nothing is written outside the temporary directory
    write(os.path.join(env["HOME"], "h.py"), open(SRC).read())
    write(reg, {"x": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": bad}]}]}})
    rc, d, c = doctor(env)
    ok(f"12a «{bad[:28]}…»: not installed", rc == 1 and c["hook:agy"]["ok"] is False, d)

# 12a'. the interpreter is a directory named python3: X_OK on a directory is not execute
env, reg, dest = home()
dirpy = os.path.join(W, "dirpy", "python3")
os.makedirs(dirpy, exist_ok=True)
write(reg, {"x": {"PreToolUse": [{"matcher": ".*", "hooks": [
    {"type": "command", "command": f"{shlex.quote(dirpy)} -I {Q}"}]}]}})
rc, d, c = doctor(env)
ok("12a' a directory as the interpreter: not installed", rc == 1 and c["hook:agy"]["ok"] is False, d)

# 12b. NUL in an entry path: simply not a hook, no exception
env, reg, dest = home()
write(reg, {"x": {"PreToolUse": [{"matcher": ".*", "hooks": [
    {"type": "command", "command": "python3 -I /a\u0000b/agy-review-hook.py"}]}]}})
rc, d, c = doctor(env)
ok("12b NUL in the path: doctor exit 1, no traceback", rc == 1 and c["hook:agy"]["ok"] is False, d)

# 12c. the interpreter install writes itself (sys.executable of any name) is accepted
env, reg, dest = home()
odd = os.path.join(W, "bin", "pypy3")
os.makedirs(os.path.dirname(odd), exist_ok=True)
if not os.path.exists(odd):
    os.symlink(sys.executable, odd)
write(reg, {"x": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": f"{shlex.quote(odd)} -I {Q}"}]}]}})
rc, d, c = doctor(env)
ok("12c pypy3 -I hook: installed", rc == 0 and c["hook:agy"]["ok"], d)

# 13. no enabled blocks in the chain: doctor is not "all set"
env, reg, dest = home()
write(os.path.join(env["XDG_CONFIG_HOME"], "revolver", "chain.json"),
      {"chain": [{"id": "c", "engine": "claude", "model": "m", "effort": "low", "on": False}]})
rc, d, c = doctor(env)
ok("13 all blocks off: no_enabled_blocks, exit 1", rc == 1 and c["chain"]["code"] == "no_enabled_blocks", d)

# 15. revo init: a chain from CLIs in PATH (agy is never offered); without --yes a preview; an existing config is
# refused
env, reg, dest = home(agy_on=False)
cfg = os.path.join(env["XDG_CONFIG_HOME"], "revolver", "chain.json")
only = os.path.join(W, "only-codex-claude")
os.makedirs(only, exist_ok=True)
for name in ("codex", "claude"):
    if not os.path.exists(os.path.join(only, name)):
        os.symlink(os.path.join(STUB, name), os.path.join(only, name))
env["PATH"] = f"{only}:/usr/bin:/bin"
rc, out = revo(env, "init")
ok("15 init without --yes: preview, no file, agy not offered", rc == 0 and "--yes" in out and "agy" not in out
   and not os.path.exists(cfg), out)
rc, out = revo(env, "init", "--yes")
data = json.load(open(cfg)) if os.path.exists(cfg) else {}
ok("15 init --yes: codex first, claude after any failure, model default",
   rc == 0 and [(b["id"], b["model"], b["takes_over"]) for b in data.get("chain", [])]
   == [("codex", "default", "-"), ("claude", "default", "any_fail")], (out, data))
rc, out = revo(env, "init", "--yes")
ok("15 init with an existing config: config_exists, exit 2", rc == 2 and "уже есть" in out, out)
env, reg, dest = home(agy_on=False)
env["PATH"] = "/usr/bin:/bin"
rc, out = revo(env, "init", "--yes")
ok("15 init without CLIs: cli_missing, exit 2", rc == 2, out)
only = os.path.join(W, "only-agy")
os.makedirs(only, exist_ok=True)
if not os.path.exists(os.path.join(only, "agy")):
    os.symlink(os.path.join(STUB, "agy"), os.path.join(only, "agy"))
env["PATH"] = f"{only}:/usr/bin:/bin"
rc, out = revo(env, "init", "--yes")
ok("15 init with only agy in PATH: cli_missing, nothing written", rc == 2
   and not os.path.exists(os.path.join(env["XDG_CONFIG_HOME"], "revolver", "chain.json")), out)

# 11. the hook source file is missing: status hook_source_missing; install raises ConfigError, not a traceback
env, reg, dest = home()
os.environ.update(HOME=env["HOME"], XDG_DATA_HOME=env["XDG_DATA_HOME"])
sys.path.insert(0, ROOT)
from revolver import hooks  # noqa: E402
from revolver.config import ConfigError  # noqa: E402
hooks.SRC = os.path.join(W, "нет-такого", "agy-review-hook.py")
st = hooks.status()
try:
    hooks.install()
    err = None
except ConfigError as e:
    err = e
ok("11 no source: hook_source_missing, install raises ConfigError, nothing written",
   st["code"] == "hook_source_missing" and err is not None and not os.path.exists(reg) and not os.path.exists(dest),
   (st, err))

# 14. the registry changed between reading and writing: install does not overwrite someone else's edit
hooks.SRC = SRC
env, reg, dest = home()
os.environ.update(HOME=env["HOME"], XDG_DATA_HOME=env["XDG_DATA_HOME"])
write(reg, {"mine": {}})
orig, calls = hooks._registry, []


def racing():
    r = orig()
    calls.append(1)
    if len(calls) == 1:
        write(reg, {"mine": {}, "theirs": {}})   # another process got its write in
    return r


hooks._registry = racing
try:
    hooks.install()
    err = None
except ConfigError as e:
    err = e
hooks._registry = orig
ok("14 a race with another edit: registry_changed (exit 4), the other entry intact",
   err is not None and err.code == "registry_changed" and err.exit == 4
   and json.load(open(reg)) == {"mine": {}, "theirs": {}}, err)

print(f"total: {PASS} ok, {FAIL} fail (test directory: {W})")
sys.exit(1 if FAIL else 0)
