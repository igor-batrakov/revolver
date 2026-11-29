#!/usr/bin/env python3
"""revo --auto, revo level, the pre-push hook and revo rule (docs/SPEC-stage4-auto.md).
Temporary HOME, XDG paths and git repositories; stub codex/claude in PATH log their arguments. No network."""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVO = os.path.join(ROOT, "revo")
W = tempfile.mkdtemp(prefix="revo-auto.")
# the test directory is removed on exit, even after a failure
atexit.register(shutil.rmtree, W, True)
STUB = os.path.join(W, "stub")
LOG = os.path.join(W, "calls.log")
os.makedirs(STUB)
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_", "AGY_", "REVO_", "GIT_"))}
ENV.update(HOME=os.path.join(W, "home"), XDG_CONFIG_HOME=os.path.join(W, "cfg"), XDG_STATE_HOME=os.path.join(W, "st"),
           TMPDIR=os.path.join(W, "tmp"), REVO_LANG="ru", PATH=STUB + os.pathsep + os.environ["PATH"],
           GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_NOSYSTEM="1")
for d in ("home", "cfg/revolver", "st", "tmp"):
    os.makedirs(os.path.join(W, d), exist_ok=True)
PASS = FAIL = 0

# stubs: the mode file says how they answer (ok / fail)
for name in ("codex", "claude"):
    with open(os.path.join(STUB, name), "w") as f:
        f.write(f"""#!/bin/bash
echo "{name} $*" >> {LOG}
if [ "$(cat {W}/{name}.mode 2>/dev/null)" = fail ]; then echo "stream error"; exit 1; fi
# another session commits while the review runs
if [ "$(cat {W}/{name}.mode 2>/dev/null)" = move ]; then git commit -q --allow-empty -m moved; fi
# another session switches to a branch without the reviewed commit
if [ "$(cat {W}/{name}.mode 2>/dev/null)" = switch ]; then git checkout -q -b side HEAD~1; fi
# the stock codex review format: findings as "- [P2] …" after the last "codex" line
if [ "$(cat {W}/{name}.mode 2>/dev/null)" = p2 ]; then printf 'codex\n- [P2] Off by one — a.py:1\n'; exit 0; fi
echo "Замечаний нет ({name})"
""")
    os.chmod(os.path.join(STUB, name), 0o755)


def mode(codex="ok", claude="ok"):
    for n, m in (("codex", codex), ("claude", claude)):
        with open(os.path.join(W, f"{n}.mode"), "w") as f:
            f.write(m)
    open(LOG, "w").close()


def calls():
    with open(LOG) as f:
        return f.read()


def chain(blocks):
    with open(os.path.join(W, "cfg", "revolver", "chain.json"), "w") as f:
        json.dump({"version": 1, "chain": blocks}, f)


CODEX = {"id": "sol", "engine": "codex", "model": "gpt-x", "effort": "high", "role": "required", "takes_over": "-"}
CLAUDE_FB = {"id": "fable", "engine": "claude", "model": "claude-x", "effort": "high", "role": "fallback",
             "takes_over": "any_fail"}
chain([CODEX, CLAUDE_FB])


def ok(name, cond, info=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"ok   {name}")
    else:
        FAIL += 1
        print(f"FAIL {name}\n     | {str(info)[-900:]}")


def run(*args, cwd=None, stdin=None):
    p = subprocess.run(list(args), cwd=cwd, env=ENV, input=stdin, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def revo(*args, cwd=None):
    rc, out, err = run(REVO, *args, cwd=cwd or REPO)
    return rc, out, err


def jrevo(*args):
    rc, out, err = revo(*args, "--json")
    try:
        return rc, json.loads(out), err
    except ValueError:
        return rc, {}, out + err


def git(*args, cwd=None):
    rc, out, err = run("git", *args, cwd=cwd or REPO)
    if rc:
        raise RuntimeError(f"git {args}: {err}")
    return out.strip()


def write(path, text, cwd=None):
    p = os.path.join(cwd or REPO, path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


def commit(msg, *files, cwd=None):
    git("add", "-A", "--", *files, cwd=cwd)
    git("commit", "-q", "-m", msg, cwd=cwd)
    return git("rev-parse", "HEAD", cwd=cwd)


def new_repo(name):
    global REPO
    REPO = os.path.join(W, name)
    os.makedirs(REPO)
    git("init", "-q", "-b", "main")
    write("README.md", "start\n")
    commit("init", "README.md")


def last(out):
    lines = [s for s in out.splitlines() if s.strip()]
    return lines[-1] if lines else ""


def journal_path():
    import hashlib
    _, out, _ = run("git", "rev-parse", "--git-common-dir", cwd=REPO)
    key = hashlib.sha256(os.path.realpath(os.path.join(REPO, out.strip())).encode()).hexdigest()[:16]
    return os.path.join(W, "st", "revolver", "repos", key, "journal.jsonl")


def journal():
    """Valid records only (a torn line is skipped, as revo does)."""
    out = []
    try:
        with open(journal_path()) as f:
            for s in f:
                try:
                    out.append(json.loads(s))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


# 1. level 0: a small note; no review, the debt is shown, the journal has the decision
new_repo("r1")
write("notes.md", "a note\n")
commit("note", "notes.md")
mode()
rc, d, err = jrevo("level")
ok("1 level 0 for a small note", rc == 0 and d.get("level") == 0 and d.get("debt", {}).get("commits") == 1, d or err)
rc, out, err = revo("--auto")
ok("1 --auto level 0: exit 0, no reviewer called, the line says so",
   rc == 0 and calls() == "" and "уровень 0 — без ревью" in last(out) and "долг 1/3" in last(out), out + err)
ok("1 the journal has the level 0 decision, not covered",
   journal() and journal()[-1]["level"] == 0 and journal()[-1]["covered"] is False, journal())

# 2. the debt: four level-0 commits in a row raise the range to level 1, reviewed against the anchor
for i in range(3):
    write("notes.md", f"a note\nline {i}\n")
    commit(f"note {i}", "notes.md")
rc, d, _ = jrevo("level")
ok("2 four level-0 commits: level 1 by the debt", d.get("level") == 1 and any(r["code"] == "debt" for r in d.get("reasons", [])), d)
anchor = d.get("base")
mode()
rc, out, err = revo("--auto")
ok("2 --auto level 1: codex with effort medium against the anchor, 1 round",
   rc == 0 and f"--base {anchor}" in calls() and 'model_reasoning_effort="medium"' in calls()
   and "уровень 1" in last(out) and "прогонов: 1" in last(out), calls() + out + err)
ok("2 a review with exit 0 is recorded as covered", journal()[-1]["covered"] is True and journal()[-1]["exit"] == 0)
bl = journal()[-1].get("blocks") or [{}]
ok("2 the record carries the block telemetry, no review text",
   len(bl) == 1 and bl[0].get("engine") == "codex" and bl[0].get("outcome") == "ok" and bl[0].get("effort") == "medium"
   and isinstance(bl[0].get("duration_s"), (int, float)) and bl[0].get("verdict") in ("clean", "issues", "unknown")
   and "text" not in bl[0] and "head_moved" not in journal()[-1], journal()[-1])
lvl0 = [e for e in journal() if e.get("level") == 0]
ok("2 level-0 records have no blocks", lvl0 and all("blocks" not in e for e in lvl0), lvl0)
rc, out, _ = revo("--auto")
ok("2 right after a review: nothing to review", rc == 0 and "новых коммитов нет" in out, out)

# 2b. level 1 lowers effort to medium only where the model takes it (the provider's saved list)
MODELS_JSON = os.path.join(W, "st", "revolver", "models.json")
os.makedirs(os.path.dirname(MODELS_JSON), exist_ok=True)
with open(MODELS_JSON, "w") as f:
    json.dump({"codex": {"fetched_at": int(time.time()), "models": [{"id": "gpt-x", "efforts": ["low", "high"]}]}}, f)
write("app2.py", "print(2)\n")
commit("code for 2b", "app2.py")
mode()
rc, out, err = revo("--auto")
ok("2b level 1 with a model without medium: its own effort (high), not medium",
   rc == 0 and "уровень 1" in last(out) and 'model_reasoning_effort="high"' in calls()
   and 'model_reasoning_effort="medium"' not in calls(), calls() + out + err)
os.remove(MODELS_JSON)

# 3. code: level 1; a big change of code: level 2 without --hard
write("app.py", "print(1)\n")
commit("code", "app.py")
rc, d, _ = jrevo("level")
ok("3 a small code change: level 1, not hard", d.get("level") == 1 and d.get("hard") is False, d)
write("app.py", "".join(f"print({i})\n" for i in range(100)))
commit("more code", "app.py")
rc, d, _ = jrevo("level")
ok("3 over 80 lines in the range: level 2 (size1), not hard",
   d.get("level") == 2 and d.get("hard") is False and any(r["code"] == "size1" for r in d.get("reasons", [])), d)
mode()
rc, out, err = revo("--auto")
ok("3 level 2: the chain's own effort, rounds up to revo rounds",
   rc == 0 and 'model_reasoning_effort="high"' in calls() and "прогонов: до 2" in last(out), calls() + out)

# 4. risky paths and signs: level 2 and an adversarial review
write("db/migrations/0001.sql", "create table t(x int);\n")
commit("migration", "db/migrations/0001.sql")
rc, d, _ = jrevo("level")
ok("4 a migration: level 2, hard", d.get("level") == 2 and d.get("hard") is True, d)
mode()
rc, out, err = revo("--auto")
ok("4 hard: codex gets the adversarial prompt", rc == 0 and "Состязательное код-ревью" in calls(), calls())
git("rm", "-q", "notes.md")
git("commit", "-q", "-m", "rm")
rc, d, _ = jrevo("level")
ok("4 a deleted file: level 2, hard", d.get("level") == 2 and d.get("hard") is True
   and any(r["code"] == "deleted" for r in d.get("reasons", [])), d)
mode()
revo("--auto")
for path in ("package.json", ".github/workflows/ci.yml", "deploy/run.sh", ".revolver.json"):
    write(path, "{}\n")
    commit("risky", path)
    rc, d, _ = jrevo("level")
    ok(f"4 {path}: level 2, hard", d.get("level") == 2 and d.get("hard") is True, d)
    git("reset", "-q", "--soft", "HEAD~1")
    git("reset", "-q")
    os.remove(os.path.join(REPO, path))

# 5. signs that keep a note out of level 0
cases = [("code block", "doc.md", "text\n```\nrm -rf x\n```\n", "code_block"),
         ("frontmatter", "doc2.md", "---\ntitle: x\n---\n", "frontmatter"),
         ("HTML", "doc3.md", "see <script>alert(1)</script>\n", "html"),
         ("agent instructions", "AGENTS.md", "rule\n", "min_path"),
         ("handoff", "HANDOFF.md", "next\n", "min_path"),
         ("not a note", "data.json", "{}\n", "not_safe")]
for title, path, text, code in cases:
    write(path, text)
    commit(title, path)
    rc, d, _ = jrevo("level")
    ok(f"5 {title}: level 1 ({code})", d.get("level") == 1 and any(r["code"] == code for r in d.get("reasons", [])), d)
    mode()
    revo("--auto")
git("mv", "doc.md", "doc-renamed.md")
git("commit", "-q", "-m", "rename")
rc, d, _ = jrevo("level")
ok("5 a rename: level 1", d.get("level") == 1 and any(r["code"] == "renamed" for r in d.get("reasons", [])), d)
revo("--auto")
os.chmod(os.path.join(REPO, "doc2.md"), 0o755)
commit("chmod", "doc2.md")
rc, d, _ = jrevo("level")
ok("5 a mode change: level 1", d.get("level") == 1 and any(r["code"] == "mode" for r in d.get("reasons", [])), d)
revo("--auto")
os.symlink("doc2.md", os.path.join(REPO, "link.md"))
commit("link", "link.md")
rc, d, _ = jrevo("level")
ok("5 a symlink: level 1", d.get("level") == 1 and any(r["code"] == "symlink" for r in d.get("reasons", [])), d)
revo("--auto")
with open(os.path.join(REPO, "pic.txt"), "wb") as f:
    f.write(b"\x00\x01\x02binary")
commit("bin", "pic.txt")
rc, d, _ = jrevo("level")
ok("5 a binary file: level 1", d.get("level") == 1 and any(r["code"] == "binary" for r in d.get("reasons", [])), d)
revo("--auto")
# a copy of a note changed in the same commit is a C, not a new file
write("long.md", "".join(f"line {i} of a note that is long enough to be detected as a copy\n" for i in range(20)))
commit("long note", "long.md")
revo("--auto")
write("long.md", open(os.path.join(REPO, "long.md")).read() + "x\n")
write("long-copy.md", open(os.path.join(REPO, "long.md")).read())
commit("copy", "long.md", "long-copy.md")
rc, d, _ = jrevo("level")
ok("5 a copy: level 1", d.get("level") == 1 and any(r["code"] == "renamed" for r in d.get("reasons", [])), d)
revo("--auto")
# an added line that looks like a patch header is content, not a header
write("hdr.md", "+++ b/x\n")
commit("hdr", "hdr.md")
rc, d, _ = jrevo("level")
ok("5 a note with a header-like line: still level 0, nothing unparsed", d.get("level") == 0, d)
revo("--auto")

# 6. secrets: exit 6, no review; the value is not printed
key = "AKIA" + "ABCDEFGHIJKLMNOP"
write("conf.md", f"key = {key}\n")
commit("secret", "conf.md")
mode()
rc, out, err = revo("--auto")
ok("6 a secret: exit 6, no reviewer, the value is not shown",
   rc == 6 and calls() == "" and "секрет" in last(out) and "conf.md:1" in last(out) and key not in out + err,
   out + err)
rc, d, _ = jrevo("level")
ok("6 revo level --json: exit 6, secrets listed", rc == 6 and d.get("secrets") and d["secrets"][0]["kind"] == "aws_key", d)
git("reset", "-q", "--hard", "HEAD~1")
write(".env", "X=1\n")
commit("env", ".env")
rc, out, _ = revo("level")
ok("6 a .env file in a commit: exit 6", rc == 6 and ".env" in out, out)
git("reset", "-q", "--hard", "HEAD~1")
for p in (".netrc", "deploy/.pgpass", ".ssh/config", "conf/.aws/credentials"):
    write(p, "machine x login y\n")
    commit("secret file", p)
    rc, out, _ = revo("level")
    ok(f"6 {p} (a file the reviewers never read): exit 6", rc == 6 and p.rsplit("/", 1)[-1] in out, out)
    git("reset", "-q", "--hard", "HEAD~1")
write(".npmrc", "registry=https://registry.npmjs.org/\n")
commit("npmrc", ".npmrc")
rc, _, _ = revo("level")
ok("6 a plain .npmrc is not a secret file", rc != 6)
git("reset", "-q", "--hard", "HEAD~1")
tok = "pass" + "word = \"" + "Zx81" * 5 + "\""
write("s.py", tok + "\n")
commit("assign", "s.py")
rc, _, _ = revo("level")
ok("6 a password literal: exit 6", rc == 6)
git("reset", "-q", "--hard", "HEAD~1")
write("s.py", 'password = "${PASSWORD_FROM_ENV}"\n')
commit("placeholder", "s.py")
rc, _, _ = revo("level")
ok("6 a placeholder is not a secret", rc == 0)
revo("--auto")
write("s2.md", 'password = "example_example_1234"; token = "' + "Qw9" * 6 + '"\n')
commit("two", "s2.md")
rc, _, _ = revo("level")
ok("6 a real value after a placeholder in the same line: exit 6", rc == 6)
git("reset", "-q", "--hard", "HEAD~1")

# a torn last journal line does not swallow the next record
n_before = len(journal())
with open(journal_path(), "a") as f:
    f.write('{"torn": ')
write("t.py", "y = 1\n")
commit("after torn", "t.py")
mode()
revo("--auto")
ok("6 after a torn line the new record is readable and covered",
   len(journal()) == n_before + 1 and journal()[-1]["covered"] is True, journal()[-1:])

# a commit on top during the review: the assessed range is covered, the new commit is left for the next review
write("t.py", "y = 2\n")
reviewed = commit("moving", "t.py")
mode(codex="move")
rc, out, err = revo("--auto")
ok("6 a commit on top during the review: exit 0, the assessed range covered",
   rc == 0 and "HEAD сменился" not in err and journal()[-1]["covered"] is True
   and journal()[-1]["head"] == reviewed, out + err)
rc, d, _ = jrevo("level")
ok("6 after it only the new commit is unreviewed", d.get("commits") == [git("rev-parse", "HEAD")], d)
mode()
revo("--auto")

# HEAD switched to a branch without the reviewed commit: the review covers nothing
branch = git("rev-parse", "--abbrev-ref", "HEAD")
write("t.py", "y = 3\n")
commit("switching", "t.py")
mode(codex="switch")
rc, out, err = revo("--auto")
ok("6 HEAD switched during the review: exit 1, not covered",
   rc == 1 and "HEAD сменился" in err and journal()[-1]["covered"] is False, out + err)
ok("6 the record says head_moved and keeps the final exit 1",
   journal()[-1].get("head_moved") is True and journal()[-1]["exit"] == 1 and journal()[-1].get("blocks"),
   journal()[-1])
git("checkout", "-q", branch)
git("branch", "-q", "-D", "side")
mode()
revo("--auto")

# 7. the repository config: untrusted — at least level 2; trusted — may only tighten
new_repo("r2")
write(".revolver.json", json.dumps({"auto": {"level0": {"max_lines": 1000}, "force2": ["cards"]}}) + "\n")
commit("cfg", ".revolver.json")
revo("--auto")   # .revolver.json itself: level 2
write("notes.md", "n\n")
commit("note", "notes.md")
rc, d, _ = jrevo("level")
ok("7 untrusted .revolver.json: a note is level 2", d.get("level") == 2 and d.get("repo_config") == "untrusted"
   and any(r["code"] == "untrusted_config" for r in d.get("reasons", [])), d)
subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tty_run.py"), "y", REVO, "trust"], cwd=REPO, env=ENV,
               capture_output=True)
rc, d, _ = jrevo("level")
ok("7 trusted: the note is level 0 again", d.get("level") == 0 and d.get("repo_config") == "trusted", d)
write("notes.md", "".join(f"n{i}\n" for i in range(40)))
commit("long note", "notes.md")
rc, d, _ = jrevo("level", "--base", "HEAD~1")
ok("7 a repository cannot raise the level 0 threshold (40 lines: level 1)", d.get("level") == 1, d)
write("cards/prod.md", "host\n")
commit("card", "cards/prod.md")
rc, d, _ = jrevo("level", "--base", "HEAD~1")
ok("7 a repository adds force2 paths", d.get("level") == 2 and d.get("hard") is True, d)

# 8. raising by request; lowering is impossible
rc, d, _ = jrevo("level", "--base", "HEAD~2", "--min", "2")
ok("8 --min 2 raises", d.get("level") == 2, d)
rc, _, err = revo("level", "--min", "0")
ok("8 --min 0 is a usage error", rc == 2, err)
rc, _, err = revo("level", "--base", "nonexistent")
ok("8 --base must be in the history of HEAD", rc == 2, err)

# 9. level 1 uses only the first required block; a failed review covers nothing
new_repo("r3")
chain([CODEX, {"id": "c2", "engine": "claude", "model": "claude-x", "effort": "high", "role": "required",
               "takes_over": "-"}])
write("a.py", "x = 1\n")
commit("code", "a.py")
mode()
rc, out, err = revo("--auto")
ok("9 level 1 with two required blocks: only the first runs", rc == 0 and "codex" in calls() and "claude" not in calls(),
   calls())
write("a.py", "x = 2\n")
commit("code2", "a.py")
mode(codex="fail", claude="fail")
chain([CODEX, CLAUDE_FB])
rc, out, err = revo("--auto")
ok("9 no review: exit 1, not covered", rc == 1 and journal()[-1]["covered"] is False, out + err)
ok("9 a run without a review is recorded with its failed blocks",
   [b.get("outcome") for b in journal()[-1].get("blocks", [])] == ["fail", "fail"], journal()[-1])
rc, d, _ = jrevo("stats")
m = {x["engine"]: x for x in d.get("models", [])}
ok("9 revo stats --json: this repository, runs by level, failures per model",
   rc == 0 and d.get("ok") is True and d.get("scope") == "repo" and d.get("runs") == 2
   and d.get("reviews") == {"complete": 1, "partial": 0, "none": 1} and m.get("codex", {}).get("fail") == 1
   and m.get("codex", {}).get("ok") == 1 and m.get("claude", {}).get("fail") == 1, d)
rc, out, err = revo("stats", "--days", "0")
ok("9 revo stats --days 0: usage error", rc == 2, out + err)
rc, out, err = revo("stats", "--all")
ok("9 revo stats --all: every repository's journal", rc == 0 and "все репозитории" in out, out + err)
rc, d, _ = jrevo("level")
ok("9 after a failed review the range still starts at the last covered commit", len(d.get("commits", [])) == 1, d)

# 10. the pre-push hook
bare = os.path.join(W, "remote.git")
git("init", "-q", "--bare", bare, cwd=W)
git("remote", "add", "origin", bare)
rc, out, _ = revo("hook", "pre-push")
hook = os.path.join(REPO, ".git", "hooks", "pre-push")
ok("10 hook pre-push without --yes writes nothing", rc == 0 and "--yes" in out and not os.path.exists(hook), out)
ok("10 the default .git/hooks: no warning about a hooks directory inside the repository", "внимание" not in out, out)
git("config", "core.hooksPath", "myhooks")
rc, out, _ = revo("hook", "pre-push")
git("config", "--unset", "core.hooksPath")
ok("10 core.hooksPath inside the work tree: a warning", rc == 0 and "внимание" in out, out)
write(".git/hooks/pre-push", f"#!/bin/sh\ncat > {W}/prev-hook.in\necho prev-ran >> {W}/prev-hook.log\n")
os.chmod(hook, 0o755)
rc, out, err = revo("hook", "pre-push", "--yes")
ok("10 an existing hook is kept as pre-push.revo-prev",
   rc == 0 and os.path.exists(hook + ".revo-prev") and "revo pre-push hook" in open(hook).read(), out + err)
rc, out, _ = revo("hook", "pre-push", "--yes")
ok("10 installing again: already installed", rc == 0 and "уже установлен" in out, out)
rc, out, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
ok("10 push of an unreviewed level-1 commit: refused, the old hook ran first with the refs",
   rc != 0 and "push остановлен" in err and os.path.exists(os.path.join(W, "prev-hook.log"))
   and "refs/heads/main" in open(os.path.join(W, "prev-hook.in")).read(), err)
mode()
revo("--auto")
rc, out, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
ok("10 after a review with exit 0: the push goes through", rc == 0, err)
write("notes.md", "n\n")
commit("note", "notes.md")
rc, out, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
ok("10 a level-0 commit within the debt: pushed without a review", rc == 0 and "в пределах долга" in err, err)
# pushing one level-0 note at a time does not dodge the debt (the level 1 review the debt asks for fails)
mode(codex="fail", claude="fail")
for i in range(3):
    write("notes.md", f"n\nmore {i}\n")
    commit(f"note {i}", "notes.md")
    revo("--auto")
    rc, out, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
ok("10 the fourth level-0 commit pushed alone: refused by the debt", rc != 0 and "push остановлен" in err, err)
mode()
revo("--auto")
rc, out, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
ok("10 after the debt review: pushed", rc == 0, err)
key2 = "gh" + "p_" + "a1B2" * 9
write("leak.md", key2 + "\n")
commit("leak", "leak.md")
rc, out, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
ok("10 a secret: the push is refused", rc != 0 and "секрет" in err and key2 not in err, err)

# 10b. only the hook, no revo --auto: one note per push still adds up to the debt limit
new_repo("r4")
bare4 = os.path.join(W, "remote4.git")
git("init", "-q", "--bare", bare4, cwd=W)
git("remote", "add", "origin", bare4)
revo("hook", "pre-push", "--yes")
# an empty journal: the first push (the root commit, a level-0 README) is allowed within the debt
rc0, _, err0 = run("git", "push", "-q", "-u", "origin", "main", cwd=REPO)
codes = []
for i in range(3):
    write("notes.md", f"n{i}\n")
    commit(f"note {i}", "notes.md")
    rc, out, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
    codes.append(rc)
ok("10b pushes without --auto: the debt adds up across pushes (root + 3 notes = 4 commits, the last refused)",
   rc0 == 0 and codes[:2] == [0, 0] and codes[2] != 0, (rc0, codes, err0))
mode()
revo("--auto")
git("push", "-q", "origin", "main")

# 10c. a replace ref cannot pass off a risky commit as a note
write("app.py", "print('risky')\n")
risky = commit("code", "app.py")
git("checkout", "-q", "HEAD~1")
write("fake.md", "just a note\n")
fake = commit("fake", "fake.md")
git("checkout", "-q", "main")
git("replace", risky, fake)
rc, d, _ = jrevo("level", "--base", "HEAD~1")
ok("10c with refs/replace the real commit is assessed", d.get("level", 0) >= 1, d)
git("replace", "-d", risky)

# 10d. a record torn inside a multibyte character: skipped, earlier covers kept
with open(journal_path(), "ab") as f:
    f.write('{"label": "ревью'.encode()[:-1])
rc, d, err = jrevo("level")
ok("10d a torn UTF-8 tail does not break revo level", rc == 0 and "level" in d, err)

# 11. revo rule
rc, out, _ = revo("rule")
ok("11 revo rule prints the rule", rc == 0 and "<!-- revo rule -->" in out and "revo --auto" in out, out)
write("AGENTS.md", "# Project\n\nown text\n")
rc, out, _ = revo("rule", "--yes")
text = open(os.path.join(REPO, "AGENTS.md")).read()
ok("11 revo rule --yes appends to AGENTS.md with a backup, own text kept",
   rc == 0 and text.startswith("# Project\n\nown text\n") and "<!-- /revo rule -->" in text
   and open(os.path.join(REPO, "AGENTS.md.revo-bak")).read() == "# Project\n\nown text\n", out)
rc, out, _ = revo("rule", "--yes")
ok("11 a second time: not added again", rc == 0 and open(os.path.join(REPO, "AGENTS.md")).read() == text
   and "уже есть" in out, out)
rc, _, _ = revo("rule", "--yes", "README.md")
ok("11 only AGENTS.md or CLAUDE.md", rc == 2)

# 12. revo accept: the history before --auto counts as covered, by the user's y in a terminal
new_repo("r5")
for i in range(3):
    write(f"old{i}.py", f"x = {i}\n")
    commit(f"old {i}", f"old{i}.py")
bare5 = os.path.join(W, "remote5.git")
git("init", "-q", "--bare", bare5, cwd=W)
git("remote", "add", "origin", bare5)
revo("hook", "pre-push", "--yes")
rc, _, err = run("git", "push", "-q", "-u", "origin", "main", cwd=REPO)
ok("12 old unreviewed code: the first push is refused", rc != 0 and "push остановлен" in err, err)
rc, out, err = revo("accept", "HEAD")
ok("12 revo accept without a terminal: needs_tty, nothing recorded",
   rc == 2 and "только в терминале" in err and not any(e.get("kind") == "accept" for e in journal()), out + err)


def accept(answer, *args):
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tty_run.py"), answer, REVO, "accept", *args],
                       cwd=REPO, env=ENV, capture_output=True, text=True)
    return p.returncode, p.stdout


rc, out = accept("n", "HEAD")
ok("12 answered n: exit 1, shows what is accepted, nothing recorded",
   rc == 1 and "непокрытых коммитов 4" in out and "уровень 1" in out
   and not any(e.get("kind") == "accept" for e in journal()), out)
rc, out = accept("y", "HEAD")
ok("12 answered y: recorded as covered", rc == 0 and journal()[-1]["kind"] == "accept"
   and journal()[-1]["covered"] is True, out)
rc, _, err = run("git", "push", "-q", "-u", "origin", "main", cwd=REPO)
ok("12 after accept the push goes through", rc == 0, err)
rc, out = accept("y", "HEAD")
ok("12 accepting again: nothing to accept, no question", rc == 0 and "нечего принимать" in out, out)
write("new.py", "y = 1\n")
commit("new", "new.py")
rc, d, _ = jrevo("level")
ok("12 accept does not move the --auto range: only the new commit", d.get("commits") and len(d["commits"]) == 1, d)
rc, _, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
ok("12 a new unreviewed commit after accept: refused", rc != 0, err)
# accepting an old commit after a later review must not move the --auto range back
new_repo("r6")
write("a.py", "a = 1\n")
old = commit("old code", "a.py")
write("b.py", "b = 1\n")
commit("reviewed", "b.py")
mode()
revo("--auto")   # covers only the last commit; the old one stays uncovered
rc, out = accept("y", old)
write("c.py", "c = 1\n")
commit("next", "c.py")
rc2, d, _ = jrevo("level")
ok("12 accept of an old commit: the --auto range still starts at the last review",
   rc == 0 and d.get("commits") and len(d["commits"]) == 1, (rc, out, d))
rc, out = accept("y", "nonexistent")
ok("12 accept of a commit outside HEAD's history: exit 2", rc == 2, out)
key3 = "AKIA" + "QRSTUVWXYZ123456"
write("old-secret.md", key3 + "\n")
commit("secret", "old-secret.md")
rc, out = accept("n", "HEAD")
ok("12 a secret in the accepted history is shown as a warning, without its value",
   rc == 1 and "ВНИМАНИЕ: секреты" in out and key3 not in out, out)
# a file name with a terminal escape is printed escaped before the question
evil = "x\x1b[2Jy.py"
write(evil, "z = 1\n")
commit("evil", evil)
rc, out = accept("n", "HEAD")
ok("12 control characters in a file name are escaped before y/N", rc == 1 and "\x1b" not in out and "\\x1b" in out, out)
# a shallow clone: the record would cover ancestors nobody was shown after --unshallow
shallow = os.path.join(W, "shallow")
git("clone", "-q", "--depth", "1", "file://" + REPO, shallow, cwd=W)
p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tty_run.py"), "y", REVO, "accept", "HEAD"],
                   cwd=shallow, env=ENV, capture_output=True, text=True)
ok("12 accept in a shallow clone: refused", p.returncode == 2 and "shallow" in p.stdout, p.stdout)

# 13. a first push of several level-0 commits (no journal, no upstream): the record keeps all of them in the debt
new_repo("r13")
for i in range(2):
    write("notes.md", f"n{i}\n")
    commit(f"note {i}", "notes.md")
bare6 = os.path.join(W, "remote13.git")
git("init", "-q", "--bare", bare6, cwd=W)
git("remote", "add", "origin", bare6)
revo("hook", "pre-push", "--yes")
rc0, _, err0 = run("git", "push", "-q", "-u", "origin", "main", cwd=REPO)
rec = [e for e in journal() if e.get("kind") == "push"]
ok("13 first push of 3 level-0 commits (root + 2 notes): allowed, recorded from the root (base null)",
   rc0 == 0 and rec and rec[-1]["base"] is None, (rc0, err0, rec))
write("notes.md", "n2\n")
commit("note 2", "notes.md")
rc, d, _ = jrevo("level")
ok("13 the next commit: the debt counts all 4, level 1",
   d.get("level") == 1 and len(d.get("commits", [])) == 4 and any(r["code"] == "debt" for r in d.get("reasons", [])), d)
rc, out, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
ok("13 and the push of it is refused (over the debt)", rc != 0 and "push остановлен" in err, err)

# 14. a new executable file with a "note" extension is not level 0
new_repo("r14")
write("run.md", "#!/bin/sh\necho hi\n")
os.chmod(os.path.join(REPO, "run.md"), 0o755)
commit("script as a note", "run.md")
rc, d, _ = jrevo("level")
ok("14 a new executable run.md: level 1 (mode)",
   d.get("level") == 1 and any(r["code"] == "mode" for r in d.get("reasons", [])), d)
write("run.md", "#!/bin/sh\necho hi again\n")
commit("edit the script note", "run.md")
rc, d, _ = jrevo("level", "--base", "HEAD~1")
ok("14 an edit of an already executable file, mode unchanged: still level 1 (mode) — commands added to a script",
   d.get("level") == 1 and any(r["code"] == "mode" for r in d.get("reasons", [])), d)

# 15. a root commit with code: --auto covers the commits after it, pre-push names the way out (revo accept)
REPO = os.path.join(W, "r15")
os.makedirs(REPO)
git("init", "-q", "-b", "main")
write("app.py", "print(1)\n")
root15 = commit("root code", "app.py")
write("app.py", "print(2)\n")
commit("more code", "app.py")
bare15 = os.path.join(W, "remote15.git")
git("init", "-q", "--bare", bare15, cwd=W)
git("remote", "add", "origin", bare15)
revo("hook", "pre-push", "--yes")
mode()
rc, out, err = revo("--auto")
rc2, out2, _ = revo("--auto")
rc3, _, err3 = run("git", "push", "-q", "-u", "origin", "main", cwd=REPO)
ok("15 root commit with code: --auto reviews after it, then nothing to review; push refused with revo accept <root>",
   rc == 0 and "новых коммитов нет" in out2 and rc3 != 0 and f"revo accept {root15[:12]}" in err3, (out + err, err3))
git("tag", "v0", root15)
rc4, _, err4 = run("git", "push", "-q", "-u", "origin", "main", "v0", cwd=REPO)
ok("15 main and a tag on the root pushed together: the hint is still there (--auto works on HEAD, not the tag)",
   rc4 != 0 and f"revo accept {root15[:12]}" in err4, err4)
git("checkout", "-q", "--orphan", "other")
git("rm", "-q", "-rf", "--cached", ".")
write("other.py", "print('other')\n")
orphan = commit("orphan root", "other.py")
git("checkout", "-q", "-f", "main")
rc5, _, err5 = run("git", "push", "-q", "origin", "other", cwd=REPO)
ok("15 push of a one-commit orphan branch from main: refused, no revo accept for a root outside HEAD's history",
   rc5 != 0 and "push остановлен" in err5 and f"revo accept {orphan[:12]}" not in err5, err5)
ok("15 ... and the hint says to switch to that branch (revo --auto reviews HEAD)",
   "git switch other, затем revo --auto" in err5, err5)
git("tag", "vo", orphan)
rc7, _, err7 = run("git", "push", "-q", "origin", "vo", cwd=REPO)
ok("15 a tag outside HEAD's history: the hint uses git switch --detach",
   rc7 != 0 and f"git switch --detach {orphan[:12]}, затем revo --auto" in err7, err7)
git("checkout", "-q", "other")
mode()
revo("--auto")
rc6, _, err6 = run("git", "push", "-q", "origin", "other", cwd=REPO)
git("checkout", "-q", "main")
ok("15 after switching and revo --auto the orphan branch push goes through", rc6 == 0, err6)

# 16. a single root commit with code: --auto can review it, so pre-push does not offer revo accept
REPO = os.path.join(W, "r16")
os.makedirs(REPO)
git("init", "-q", "-b", "main")
write("app.py", "print(1)\n")
commit("only commit", "app.py")
bare16 = os.path.join(W, "remote16.git")
git("init", "-q", "--bare", bare16, cwd=W)
git("remote", "add", "origin", bare16)
revo("hook", "pre-push", "--yes")
rc, _, err = run("git", "push", "-q", "-u", "origin", "main", cwd=REPO)
ok("16 a single root commit: push refused, no revo accept hint (revo --auto reviews it)",
   rc != 0 and "push остановлен" in err and "revo accept" not in err, err)
mode()
revo("--auto")
rc, _, err = run("git", "push", "-q", "-u", "origin", "main", cwd=REPO)
ok("16 after revo --auto the push goes through", rc == 0, err)

# 17. a let-through push record does not send a reviewed commit to review again
write("notes.md", "b\n")
b17 = commit("note B", "notes.md")
write("app.py", "print(2)\n")
c17 = commit("code C", "app.py")
mode()
revo("--auto", "--base", b17)        # covers C only: B (level 0) stays uncovered
write("notes.md", "d\n")
commit("note D", "notes.md")
rc, _, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
rc2, d, _ = jrevo("level")
ok("17 push of B, C (reviewed), D: allowed; B stays in the debt (C may be reviewed again — never B dropped)",
   rc == 0 and b17 in (d.get("commits") or []), (err, d))
for x in ("e", "f"):
    write("notes.md", f"{x}\n")
    commit(f"note {x}", "notes.md")
rc, _, err = run("git", "push", "-q", "origin", "main", cwd=REPO)
ok("17 then two more notes: B, D, E, F is over the debt — push refused", rc != 0 and "push остановлен" in err, err)

# 18. a codex finding in its stock format ("- [P2] …") counts as an issue in the journal and in revo stats
new_repo("r18")
chain([CODEX])
write("a.py", "x = 1\n")
commit("code", "a.py")
mode(codex="p2")
rc, out, err = revo("--auto")
rc2, d, _ = jrevo("stats")
ok("18 a codex finding in its stock format is an issue in the journal and in stats",
   rc == 0 and (journal()[-1].get("blocks") or [{}])[0].get("verdict") == "issues"
   and d.get("level1") == {"reviews": 1, "issues": 1}, (out, err, journal()[-1:], d.get("level1")))
mode()

print(f"total: {PASS} ok, {FAIL} fail (test directory: {W})")
sys.exit(1 if FAIL else 0)
