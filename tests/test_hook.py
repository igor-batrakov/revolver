"""Test of revolver/hookscripts/agy-review-hook.py: allowed reads and attacking calls (except the environment-file
cases, which live in test_hook_env.py).
Run: python3 tests/test_hook.py [python for the hook, default /usr/bin/python3]."""
import json

from hook_sandbox import BRAIN, ENV, HOME, OUT, REPO, check, cmd, hook

ALLOW = [
    ("read_file", {"Path": f"{REPO}/a.php"}),
    ("read_file", {"Path": "sub/b.php"}),
    ("view_file", {"AbsolutePath": f"//{REPO.lstrip('/')}/a.php"}),
    ("read_file", {"Path": json.dumps(f"{REPO}/a.php")}),
    ("view_file", {"AbsolutePath": f"{BRAIN}/step.txt"}),
    ("list_dir", {"DirectoryPath": REPO}),
] + [cmd(c) for c in [
    "git diff HEAD", "git log -p -3", "git show HEAD:a.php", "git status", "git blame a.php",
    "git submodule status", "git ls-files", "git rev-parse HEAD", "git cat-file -p HEAD",
    "cat a.php", "cat -n sub/b.php", "head -n 20 a.php", "head -5 a.php", "tail -n +3 a.php", "wc -l a.php",
    "sed -n '1,5p' a.php", "sed -n '$p' a.php", "sed -n '/echo/p' a.php",
    "rg -n echo src", "rg -n -t php echo src", "rg --files", "rg -e echo -C 2 a.php", "rg 'a.*b' src a.php",
    "git grep -n echo -- src a.php", "git show HEAD", "git diff --text HEAD", "git diff --stat --exit-code",
    "git status --untracked-files=no", "git show HEAD:a.php", "git grep echo src", "git grep -e echo src a.php",
    "git grep -n -A 3 echo -- src", "git log -- '*.php'", "git grep -eecho src", "git log --oneline -n 5",
    "git log -5 --stat", "git blame -L 10,20 a.php", "git diff --cached --stat", "git log --format=%H:%s -n 3",
    "git show --stat HEAD", "git log -p --follow -- a.php", "git diff HEAD~1 HEAD -- src",
    # a git grep pattern is not a path
    "git grep '/api/v1' src", "git grep '$user' src", "git grep 'return 1$' src", "git grep -e credentials src",
    "git grep --color=never echo src", "git log --abbrev=8 --oneline -n 2", "git log --pretty -n 1",
    "git grep -e server.pem src", "git grep -n -e '/etc/hosts' -- src", "git grep -eserver.pem src",
    "git grep --regexp=server.pem src", "git grep -e':(foo)' src",
    "grep -n echo a.php", "grep -e echo -A3 a.php", "grep -c 'x*' a.php", "ls -la", "ls sub", "stat a.php",
    "file a.php", "php -l a.php", "git log -S echo", "git log -p -S echo -- a.php",
]] + [cmd("cat ../a.php", cwd=f"{REPO}/sub"), cmd("git grep echo", cwd=f"{REPO}/src")]

DENY = [
    ("read_file", {"Path": f"{OUT}/o.txt"}),
    ("read_file", {"Path": f"{REPO}/../outside/o.txt"}),
    ("read_file", {"Path": f"{REPO}/link_out"}),
    ("read_file", {"Path": f"{REPO}/link_sec"}),
    ("read_file", {"Path": f"{REPO}/.git/config"}),
    ("read_file", {"Path": f"{REPO}/sub/server.pem"}),
    ("read_file", {"Path": f"{HOME}/.ssh/id_rsa"}),
    ("read_file", {"Path": "~/.ssh/id_rsa"}),
    ("read_file", {"Path": json.dumps(f"{OUT}/o.txt")}),
    ("list_dir", {"DirectoryPath": OUT}),
    ("read_url_content", {"Url": f"file://{REPO}/a.php"}),
    ("search_web", {"query": "x"}),
    ("manage_subagents", {}),
    ("invoke_subagent", {}),
    ("write_to_file", {"TargetFile": f"{REPO}/a.php"}),
] + [cmd(c) for c in [
    # running programs and writing files through flags of allowed commands
    "rg --pre cat echo", "rg --pre=cat echo", "rg --pre-glob '*.php' echo", "rg -z echo", "rg -L echo",
    "git diff --output=/tmp/x", "git show --output /tmp/x HEAD", "git grep -O vim echo",
    "git grep --open-files-in-pager=sh echo", "git -c core.pager=sh log", "git -C /tmp log", "git config --list",
    "git submodule foreach id", "git diff --ext-diff",
    "sed -n 'w /tmp/x' a.php", "sed -n '1w /tmp/x' a.php", "sed -n 's/a/b/w /tmp/x' a.php", "sed -n '1e id' a.php",
    "sed -i 's/a/b/' a.php", "php a.php", "php -d auto_prepend_file=x -l a.php", "tail -f a.php",
    # reading outside the repository and secrets
    "git diff --no-index /etc/hosts a.php", "git blame --contents /etc/hosts a.php", "git grep --untracked SECRET",
    "git grep --no-exclude-standard SECRET", "git grep -f /etc/hosts",
    "rg -u SECRET", "rg -uu SECRET", "rg --hidden SECRET", "rg --no-ignore SECRET", "rg -g '*.pem' SECRET",
    "rg -f /etc/hosts a.php", "rg SECRET /etc", "rg SECRET link_sec",
    "cat /etc/hosts", "cat ~/.ssh/id_rsa", "cat $HOME/.ssh/id_rsa", 'cat "$HOME/x"', "cat .e*",
    "cat link_out", "cat link_sec", "cat .git/config", "cat sub/server.pem", "head ../outside/o.txt",
    "grep -r SECRET .", "grep -R SECRET", "grep -rn SECRET", "grep -d recurse SECRET .", "grep -f /etc/hosts a.php",
    "ls ~", "ls /", "ls ..", "stat /etc/hosts", "file -f list", "wc -l {a.php,b.php}", r"cat \a.php",
    "cat 'a.php' ../outside/o.txt",
    # compound commands and the rest
    "cat a.php | head", "cat a.php > b", "cat a.php; id", "cat $(echo a.php)", "cat `echo a.php`",
    "cat a.php && id", "python3 -c 1", "curl http://x", "find . -name x", "", "cat 'unterminated",
    # paths joined to flags, letter case, commands without a file (waiting for stdin)
    "git grep -f/etc/hosts", "git grep --file=/etc/hosts", "git blame -S /etc/hosts a.php",
    "git blame -S/etc/hosts a.php", "cat .Git/config", "cat .GIT/HEAD", "sed -n '1,5p'", "cat", "cat -n",
    "grep -n x", "grep -e x", "head -n 3", "tail -5", "wc -l",
    # joined and abbreviated git flags, secrets in history and in the search area, a symlink to a directory
    # with "..", zsh, stdin
    "git grep -nOsh echo", "git grep -nf /etc/hosts", "git blame -nS /etc/hosts a.php", "git diff --outp=/tmp/x",
    "git diff --out=/tmp/x", "git diff --no-i /etc/hosts a.php", "git log --stdin", "git cat-file --batch",
    "git cat-file --batch-check", "git show HEAD:sub/server.pem", "git show HEAD:./sub/server.pem",
    "git cat-file -p HEAD:sub/server.pem", "git log -p -- sub/server.pem", "git grep -n echo",
    "git grep echo -- sub", "rg -n echo", "rg echo sub", "cat linkdir/../a.php", "cat (/etc)/hosts", "cat =sudo",
    "cat -", "head -n 5 -", "sed -n '1p' -", "git show -",
    # a flag repeated after "--", magic and glob pathspecs, the git grep area
    "git diff --output=/tmp/evil -- --output=/tmp/evil", "git grep -Ovim echo -- -Ovim",
    "git diff HEAD -- ':(literal)sub/server.pem'", "git show 'HEAD::(top)sub/server.pem'", "git log -p -- ':!a.php'",
    "git show HEAD -- '*.pem'", "git log -p -- 'sub/*'", "git grep echo HEAD", "git grep -e echo HEAD",
    # -L<range>:<file>, a joined -e<pattern>; git has a flag allowlist now
    "git log -L1,100:sub/server.pem", "git log -L:f:sub/server.pem", "git log --frobnicate", "git log -A 3", "cat a.php ~/x",
    # git diff with a path outside the tree (implicit --no-index), sed with -i after the script
    "git diff /etc/hosts a.php", "git diff ../outside/o.txt a.php", "git diff -- /etc/hosts a.php",
    "git log /etc", "git blame /etc/hosts", "git grep x HEAD:sub/server.pem", "git grep x sub/server.pem",
    "git grep -e x /etc/hosts", "git grep credentials credentials.json",
    # the hook and git reading flags differently; an implicit pattern is checked too
    "git grep --color x HEAD:sub/server.pem", "git grep --color HEAD:sub/server.pem src", "git grep credentials src",
    "git log --abbrev HEAD:sub/server.pem", "git status --column sub/server.pem", "sed -n '1p' -i a.php", "sed -n '1p' a.php -i", "sed -n '1p' --in-place a.php",
    "git diff --relative=~/x", "git show HEAD:~/x",
    "git grep -A x echo src", "git diff --name-only --output-indicator-new=x",
    # a secret excluded by git but brought back for rg by .rgignore
    "rg -n echo ign", "rg -n SECRET ign/",
    # and a nested repository: git ls-files does not enter it, rg does; the root always has .git
    "rg -n SECRET nested", "rg -n echo .",
]] + [
    cmd("git grep -eecho ../sub", cwd=f"{REPO}/src"),
    cmd("git diff ../src ../sub", cwd=f"{REPO}/nested"),
    cmd("git log", cwd=f"{REPO}/nested"),
    cmd("git grep echo ../sub", cwd=f"{REPO}/src"),
    ("read_file", {"Path": f"{REPO}/linkdir/../a.php"}),
    ("read_file", {"Path": f"{REPO}/.Git/config"}),
    cmd("cat id_rsa", cwd=f"{HOME}/.ssh"),
    cmd("cat o.txt", cwd=OUT),
    cmd("cat config", cwd=f"{REPO}/.git"),
]

if __name__ == "__main__":   # tests/test_hook_claude.py reuses the ALLOW/DENY lists
    import subprocess
    from hook_sandbox import HOOK, PY

    def raw(data):   # odd input: the hook must answer deny, never crash (agy lets a crashed hook's call through)
        p = subprocess.run([PY, "-I", HOOK], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV)
        return json.loads(p.stdout).get("decision") if p.returncode == 0 else "crash: " + p.stderr.decode()[-300:]

    # the agy permission rules (revolver/engines/agy.py COMMANDS) name exactly the hook's commands
    import importlib.util
    import os
    import sys
    import tempfile
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from revolver.engines import agy
    spec = importlib.util.spec_from_file_location("agy_hook", HOOK)
    h = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(h)
    want = ({f"git {g}" for g in h.GIT_SUBS - {"submodule"}} | {"git submodule status", "sed -n", "php -l"}
            | set(h.SPECS))
    rules = ("agy COMMANDS match the hook", sorted(want), sorted(agy.COMMANDS))

    # the run log revo checks after the run: conversation and step of every answered call
    with tempfile.TemporaryDirectory() as d:
        runlog = os.path.join(d, "run.jsonl")
        p = subprocess.run([PY, "-I", HOOK], input=json.dumps({
            "toolCall": {"name": "read_file", "args": {"Path": f"{REPO}/a.php"}}, "workspacePaths": [REPO],
            "conversationId": "c9", "stepIdx": 7}).encode(), stdout=subprocess.PIPE, env=dict(ENV, REVO_AGY_RUNLOG=runlog))
        logged = open(runlog).read() if os.path.exists(runlog) else ""
        # the answer cannot be delivered (agy closed the pipe): no run log record, so revo sees the call as unanswered
        if os.path.exists(runlog):
            os.remove(runlog)
        r, w = os.pipe()
        os.close(r)
        subprocess.run([PY, "-I", HOOK], input=json.dumps({
            "toolCall": {"name": "read_file", "args": {"Path": f"{REPO}/a.php"}}, "workspacePaths": [REPO],
            "conversationId": "c9", "stepIdx": 8}).encode(), stdout=w, stderr=subprocess.DEVNULL,
            env=dict(ENV, REVO_AGY_RUNLOG=runlog))
        os.close(w)
        undelivered = open(runlog).read() if os.path.exists(runlog) else ""
    order = ("run log: nothing when the answer is not delivered", "", undelivered)
    runrec = ("run log: conversation and step", {"conv": "c9", "step": 7, "decision": "allow"},
              json.loads(logged) if logged.count("\n") == 1 else logged)

    nodec = hook("run_command", {"CommandLine": "cat ~/.ssh/id_rsa"}, env=dict(ENV, AGY_REVIEW=""))
    rgc = hook("run_command", {"CommandLine": "rg -n echo src"}, env=dict(ENV, RIPGREP_CONFIG_PATH="/x/rgrc"))
    check("hook", ALLOW, DENY, [rules, runrec, order, ("without AGY_REVIEW: no decision", "pass", nodec),
                                ("rg with RIPGREP_CONFIG_PATH", "deny", rgc),
                                ("invalid JSON input", "deny", raw(b"{not json")),
                                ("input not an object", "deny", raw(b"[1, 2]")),
                                ("toolCall not an object", "deny", raw(b'{"toolCall": "x"}')),
                                ("lone surrogate in a command (logged)", "deny",
                                 raw(b'{"toolCall": {"name": "run_command", "args": {"CommandLine": "cat /etc/passwd \\ud800"}}}')),
                                # here the surrogate reaches the reason, so the answer itself must be printed as ASCII
                                ("lone surrogate in the reason", "deny", raw(json.dumps(
                                    {"toolCall": {"name": "run_command", "args": {"CommandLine": "git diff --\ud800"}},
                                     "workspacePaths": [REPO]}).encode()))])
