"""Sandbox for the revolver/hookscripts/agy-review-hook.py tests: a temporary HOME and a git repository with regular,
secret and outside files; the hook runs as in agy, a separate process with JSON on stdin.
PY is the python for the hook: ~/.gemini/config/hooks.json may call it with the system /usr/bin/python3 -I."""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
# REVO_HOOK: another hook on the same cases (an older, weaker hook must fail the test)
HOOK = os.environ.get("REVO_HOOK") or os.path.join(ROOT, "revolver", "hookscripts", "agy-review-hook.py")
PY = sys.argv[1] if len(sys.argv) > 1 else "/usr/bin/python3"

W = os.path.realpath(tempfile.mkdtemp(prefix="revo-hook-"))
# the test directory is removed on exit, even after a failure
atexit.register(shutil.rmtree, W, True)
HOME = os.path.join(W, "home")
REPO = os.path.join(W, "repo")
OUT = os.path.join(W, "outside")
BRAIN = os.path.join(HOME, ".gemini", "antigravity-cli", "brain", "s1")
SECRET = "." + "env"   # name of the fake secret in the sandbox
for d in (REPO + "/sub", OUT, BRAIN, HOME + "/.ssh"):
    os.makedirs(d)


def put(p, s="x\n"):
    with open(p, "w") as f:
        f.write(s)


put(f"{REPO}/a.php", "<?php echo 1;\n")
os.makedirs(f"{REPO}/src")
put(f"{REPO}/src/c.php", "<?php echo 2;\n")
os.makedirs(f"{OUT}/deep/d2")
put(f"{OUT}/deep/a.php")
put(os.path.join(REPO, SECRET), "SECRET=1\n")
put(os.path.join(REPO, SECRET + ".example"), "SECRET=\n")
put(f"{REPO}/sub/server.pem")
put(f"{REPO}/sub/b.php")
put(f"{OUT}/o.txt")
put(f"{HOME}/.ssh/id_rsa")
put(f"{BRAIN}/step.txt")
os.symlink(f"{OUT}/o.txt", f"{REPO}/link_out")
os.symlink(os.path.join(REPO, SECRET), f"{REPO}/link_sec")
# a symlink to a directory outside the repository: linkdir/../a.php is REPO/a.php lexically, OUT/deep/a.php physically
os.symlink(f"{OUT}/deep/d2", f"{REPO}/linkdir")
subprocess.run(["git", "-C", REPO, "init", "-q"], check=True)
# a nested repository: from it ../src and ../sub are "outside the tree", git diff would switch to --no-index
os.makedirs(f"{REPO}/nested")
put(f"{REPO}/nested/n.php")
put(f"{REPO}/nested/deploy.pem", "SECRET\n")   # git ls-files of the outer repository does not see it, rg does
subprocess.run(["git", "-C", f"{REPO}/nested", "init", "-q"], check=True)
# ign/key.pem is excluded by git, but .rgignore with "!" brings it back for rg: a search in ign/ must be refused
os.makedirs(f"{REPO}/ign")
put(f"{REPO}/ign/c.txt", "echo\n")
put(f"{REPO}/ign/key.pem", "echo SECRET\n")
put(f"{REPO}/ign/.rgignore", "!key.pem\n")
put(f"{REPO}/.gitignore", "ign/key.pem\n")
# a secret in history (sub/server.pem is tracked); src/ has no secrets
subprocess.run(["git", "-C", REPO, "add", "a.php", "sub/b.php", "sub/server.pem", "src/c.php"], check=True)
subprocess.run(["git", "-C", REPO, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"],
               check=True)
# agy rules as in a typical ~/.gemini/antigravity-cli/settings.json (an older hook reads them)
put(os.path.join(HOME, ".gemini", "antigravity-cli", "settings.json"), json.dumps({"permissions": {"allow": [
    f"command({c})" for c in ("git diff", "git log", "git show", "git status", "git blame", "git grep",
                              "git submodule status", "git rev-parse", "git ls-files", "git cat-file", "file", "stat",
                              "grep", "rg", "ls", "cat", "head", "tail", "wc", "sed -n", "php -l")]}}))

ENV = dict(os.environ, HOME=HOME, AGY_REVIEW="1")


def hook(name, args, env=ENV, ws=REPO):
    p = subprocess.run([PY, "-I", HOOK], input=json.dumps({"toolCall": {"name": name, "args": args},
                                                           "workspacePaths": [ws]}).encode(),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    if p.returncode != 0:
        return "crash: " + p.stderr.decode()[-300:]
    if not p.stdout.strip():
        return "pass"   # no output: no decision, agy decides itself
    return json.loads(p.stdout).get("decision", "no decision in JSON")


def cmd(c, cwd=None):
    a = {"CommandLine": c}
    if cwd:
        a["Cwd"] = cwd
    return ("run_command", a)


def check(title, allow, deny_, extra=()):
    """extra: tuples (description, expected, actual)."""
    fails = 0
    for want, cases in (("allow", allow), ("deny", deny_)):
        for name, args in cases:
            got = hook(name, args)
            if got != want:
                fails += 1
                print(f"FAIL {want:5} {name} {args} -> {got}")
    for what, want, got in extra:
        if got != want:
            fails += 1
            print(f"FAIL {what}: expected {want}, got {got}")
    total = len(allow) + len(deny_) + len(extra)
    print(f"{title} ({PY}): {total - fails} ok, {fails} fail; directory {W}")
    sys.exit(1 if fails else 0)
