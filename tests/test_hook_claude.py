"""Test of revolver/hookscripts/claude-review-hook.py: the same attacks and allowed commands as for the agy hook
(tests/test_hook.py) translated to Claude tools (Bash, Read, Glob), plus its own cases (Grep, Glob, crash, root).
Run: python3 tests/test_hook_claude.py [python for the hook, default /usr/bin/python3]."""
import json
import os
import subprocess
import sys

from hook_sandbox import BRAIN, ENV, OUT, PY, REPO, ROOT, W, cmd
from test_hook import ALLOW as AGY_ALLOW, DENY as AGY_DENY

HOOK = os.path.join(ROOT, "revolver", "hookscripts", "claude-review-hook.py")


def run(tool, inp, cwd=REPO, root=REPO, raw=None, env=ENV):
    """The hook's answer: allow (the hook is silent, Claude's rules decide) or deny."""
    data = raw if raw is not None else json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool,
                                                   "tool_input": inp, "cwd": cwd})
    p = subprocess.run([PY, "-I", HOOK] + ([root] if root else []), input=data.encode(), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env=env)
    if p.returncode != 0:
        return "crash: " + p.stderr.decode()[-300:]
    if not p.stdout.strip():
        return "allow"
    return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"]


def convert(name, args):
    """An agy hook case -> a Claude tool; None for agy-only cases (paths in JSON quotes, the agy brain)."""
    if name == "run_command":
        return "Bash", {"command": args["CommandLine"]}, args.get("Cwd") or REPO
    path = args.get("Path") or args.get("AbsolutePath") or args.get("DirectoryPath")
    if path is not None and (path.startswith('"') or path.startswith("//")):
        return None
    if name in ("read_file", "view_file"):
        return "Read", {"file_path": path}, REPO
    if name == "list_dir":
        return "Glob", {"pattern": "*", "path": path}, REPO
    return {"read_url_content": "WebFetch", "write_to_file": "Write", "search_web": "WebSearch",
            "manage_subagents": "Task", "invoke_subagent": "Task"}[name], args, REPO


ALLOW, DENY = [], []
for src, dst in ((AGY_ALLOW, ALLOW), (AGY_DENY, DENY)):
    for name, args in src:
        c = convert(name, args)
        if c and not (dst is ALLOW and c[0] == "Read" and c[1]["file_path"].startswith(BRAIN)):
            dst.append(c)
ALLOW += [
    ("Glob", {"pattern": "**/*.php"}, REPO),
    ("Glob", {"pattern": "*.php", "path": "src"}, REPO),
]
DENY += [
    ("Read", {"file_path": f"{BRAIN}/step.txt"}, REPO),   # the agy directory is for the agy hook only
    ("Grep", {"pattern": "SECRET", "path": REPO}, REPO),
    ("Grep", {"pattern": "echo", "path": "src"}, REPO),
    ("Glob", {"pattern": "../*"}, REPO),
    ("Glob", {"pattern": "/etc/*"}, REPO),
    ("Glob", {"pattern": "~/.ssh/*"}, REPO),
    ("Glob", {"pattern": "{src/*,/etc/*}"}, REPO),          # braces bypassed the pattern-start check
    ("Glob", {"pattern": "src/\\*"}, REPO),
    ("Glob", {"pattern": "*", "path": OUT}, REPO),
    ("Bash", {"command": "cat a.php"}, OUT),               # working directory outside the repository
    ("Bash", {"command": "git diff --no-index /dev/null ../outside/o.txt"}, REPO),
    ("Bash", {"command": "git log --output=/tmp/x"}, REPO),
    ("Edit", {"file_path": f"{REPO}/a.php"}, REPO),
    ("NotebookEdit", {}, REPO),
    ("TodoWrite", {}, REPO),
]

fails = 0
for want, cases in (("allow", ALLOW), ("deny", DENY)):
    for tool, inp, cwd in cases:
        got = run(tool, inp, cwd)
        if got != want:
            fails += 1
            print(f"FAIL {want:5} {tool} {inp} cwd={cwd} -> {got}")
extra = [("input parse failure", run("", {}, raw="not json")), ("no root", run("Read", {"file_path": "a.php"}, root="")),
         ("rg with RIPGREP_CONFIG_PATH", run("Bash", {"command": "rg -n echo src"},
                                            env=dict(ENV, RIPGREP_CONFIG_PATH="/x/rgrc")))]
for what, got in extra:
    if got != "deny":
        fails += 1
        print(f"FAIL {what}: expected deny, got {got}")
total = len(ALLOW) + len(DENY) + len(extra)
print(f"Claude hook ({PY}): {total - fails} ok, {fails} fail; directory {W}")
sys.exit(1 if fails else 0)
