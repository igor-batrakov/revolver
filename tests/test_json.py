#!/usr/bin/env python3
"""The GUI contract (docs/json.md): version/ls/status/engines --json and revo apply.
Temporary HOME and XDG paths; revo runs from "/", as a GUI calls it. No network or engine CLIs needed."""
import fcntl
import hashlib
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

W = tempfile.mkdtemp(prefix="revo-json.")
# the test directory is removed on exit, even after a failure
atexit.register(shutil.rmtree, W, True)
# the scenarios with an agy block run on a copy with agy allowed (tests/tree_copy.sh), whatever the kill switch says
ROOT = os.path.join(W, "src")
subprocess.run(["bash", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tree_copy.sh"),
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ROOT], check=True)
REVO = os.path.join(ROOT, "revo")
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_", "AGY_", "REVO_"))}
ENV.update(HOME=os.path.join(W, "home"), XDG_CONFIG_HOME=os.path.join(W, "cfg"), XDG_STATE_HOME=os.path.join(W, "st"),
           REVO_LANG="ru")   # text checks are in Russian whatever the locale; en is scenario 17
os.makedirs(ENV["HOME"])
CFG = os.path.join(ENV["XDG_CONFIG_HOME"], "revolver", "chain.json")
ST = os.path.join(ENV["XDG_STATE_HOME"], "revolver", "limits.json")
FIELDS = {"id", "engine", "model", "effort", "on", "takes_over", "role"}
PASS = FAIL = 0


class Lax(dict):
    """A missing key gives an empty Lax, not KeyError: a check without its field FAILs instead of aborting the test."""
    def __missing__(self, key):
        return Lax()


def revo(*args, stdin=None, env=None, cwd="/"):
    p = subprocess.run([REVO, *args], input=stdin, capture_output=True, text=True, cwd=cwd, env=env or ENV)
    try:
        out = json.loads(p.stdout, object_hook=Lax)
    except ValueError:
        out = Lax()
    return p.returncode, out, p.stderr


def ok(name, cond, info=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"ok   {name}")
    else:
        FAIL += 1
        print(f"FAIL {name}\n     | {str(info)[-600:]}")


def raw_cfg():
    try:
        with open(CFG, "rb") as f:
            return f.read()
    except OSError:
        return None


GEN = 0


def reset_files():
    """A clean state means new XDG directories: the test deletes nothing."""
    global CFG, ST, GEN
    GEN += 1
    ENV.update(XDG_CONFIG_HOME=os.path.join(W, f"cfg{GEN}"), XDG_STATE_HOME=os.path.join(W, f"st{GEN}"))
    CFG = os.path.join(ENV["XDG_CONFIG_HOME"], "revolver", "chain.json")
    ST = os.path.join(ENV["XDG_STATE_HOME"], "revolver", "limits.json")


def apply(ops, *flags):
    return revo("apply", *flags, stdin=json.dumps(ops))


def rev():
    return revo("ls", "--json")[1]["config_rev"]


# 1. version
rc, d, _ = revo("version", "--json")
ok("1 version --json: schema 2", rc == 0 and d["schema"] == 2 and d["ok"] is True and d["schemas"] == [2]
   and d["version"], d)

# 2. default ls: blocks in the apply format, state separately, where the config comes from
reset_files()
rc, d, _ = revo("ls", "--json")
ok("2 ls: defaults, config_rev defaults", rc == 0 and d["source"] == "defaults" and d["config_rev"] == "defaults"
   and d["config_path"] == CFG and d["state_path"] == ST and d["env"] == [] and d["repo_path"] is None, d)
ok("2 ls: neutral defaults, exactly the apply block fields, model default",
   [b["id"] for b in d["chain"]] == ["codex", "claude", "agy"] and all(set(b) == FIELDS for b in d["chain"])
   and all(b["model"] == "default" for b in d["chain"]), d["chain"])
ok("2 ls: state by id, no limits, account null",
   set(d["state"]) == {"codex", "claude", "agy"}
   and all(s == {"limit_until": None, "active": False, "limit_source": None, "account": None}
           for s in d["state"].values()), d["state"])

# 3. a limit written by revo and the legacy limit file
os.makedirs(os.path.dirname(ST), exist_ok=True)
T = int(time.time()) + 600
with open(ST, "w") as f:
    json.dump({"agy": {"until": T, "reason": "gemini-3.8-flash-high: сброс 1:00 PM", "seen_at": 0, "id": "x"}}, f)
rc, d, _ = revo("ls", "--json")
ok("3 ls: agy limit active, source revo", d["state"]["agy"] == {"limit_until": T, "active": True,
                                                                    "limit_source": "revo", "account": None}
   and d["state"]["codex"]["active"] is False, d["state"])
os.makedirs(os.path.join(ENV["HOME"], ".claude", "state"))
with open(os.path.join(ENV["HOME"], ".claude", "state", "codex-limit-until"), "w") as f:
    f.write(str(T + 60))
rc, d, _ = revo("ls", "--json")
ok("3 ls: without the legacy_codex_limit_file key the legacy file is not read",
   d["state"]["codex"] == {"limit_until": None, "active": False, "limit_source": None, "account": None}, d["state"])
os.makedirs(os.path.dirname(CFG))
with open(CFG, "w") as f:
    json.dump({"legacy_codex_limit_file": "~/.claude/state/codex-limit-until"}, f)
rc, d, _ = revo("ls", "--json")
ok("3 ls: the legacy file is source legacy for the codex block",
   d["state"]["codex"]["limit_source"] == "legacy" and d["state"]["codex"]["limit_until"] == T + 60, d["state"])
rc, d, _ = revo("status", "--json")
ok("3 status --json: limits per engine with their source",
   rc == 0 and d["limits"]["agy"]["source"] == "revo" and d["limits"]["codex"]["source"] == "legacy"
   and d["state_path"] == ST and "id" not in d["limits"]["agy"], d)
open(os.path.join(ENV["HOME"], ".claude", "state", "codex-limit-until"), "w").close()   # empty: no limit
reset_files()

# 4. environment variables change the effective chain but not chain (which apply edits)
rc, d, _ = revo("ls", "--json", env=dict(ENV, CODEX_MODEL="gpt-x", CODEX_FALLBACK_MODEL="gpt-fb"))
ok("4 ls: source env, the variable list, effective apart from chain",
   d["source"] == "env" and d["env"] == ["CODEX_MODEL", "CODEX_FALLBACK_MODEL"]
   and d["chain"][0]["model"] == "default" and d["effective"][0]["model"] == "gpt-x"
   and d["effective"][1]["id"] == "codex-fallback" and "codex-fallback" in d["effective_state"]
   and "codex-fallback" not in d["state"], d)

# 5. apply --check: the diff and the resulting chain, nothing written
ops = {"schema": 2, "base": "defaults", "order": ["agy", "codex", "claude"],
       "set": {"agy": {"on": False}, "codex": {"effort": "xhigh"}}}
rc, d, _ = apply(ops, "--check")
ok("5 --check: ok, the edited chain, no file created",
   rc == 0 and d["check"] is True and d["config_rev"] == "defaults" and raw_cfg() is None
   and [b["id"] for b in d["chain"]] == ["agy", "codex", "claude"]
   and d["chain"][0]["on"] is False and d["chain"][1]["effort"] == "xhigh", d)
ok("5 --check: diff of order and fields",
   d["diff"]["order"] == {"old": ["codex", "claude", "agy"], "new": ["agy", "codex", "claude"]}
   and sorted((c["id"], c["field"], c["old"], c["new"]) for c in d["diff"]["changes"])
   == [("codex", "effort", "high", "xhigh")], d["diff"])   # agy is already off in the defaults

# 6. apply: written, config_rev = sha256 of the file, ls sees the same
rc, d, _ = apply(ops)
raw = raw_cfg()
ok("6 apply: written, config_rev is the file's sha256", rc == 0 and d["check"] is False and raw is not None
   and d["config_rev"] == hashlib.sha256(raw).hexdigest() == rev(), d)
ok("6 apply: no temporary files left",
   sorted(os.listdir(os.path.dirname(CFG))) == [".chain.lock", "chain.json"], os.listdir(os.path.dirname(CFG)))
rc, d, _ = apply({"schema": 2, "base": rev()})
ok("6 apply without operations: the file is not rewritten", rc == 0 and raw_cfg() == raw
   and d["diff"] == {"order": None, "changes": [], "added": [], "removed": [], "settings": []}, d)

# 7. a stale base: exit 4, the file unchanged, JSON in stdout
rc, d, err = apply({"schema": 2, "base": "defaults", "set": {"codex": {"effort": "low"}}})
ok("7 stale base: exit 4, config_changed", rc == 4 and d["ok"] is False
   and d["error"]["code"] == "config_changed" and raw_cfg() == raw and "изменился" in err, (rc, d))
rc, d, _ = apply({"schema": 2, "base": "defaults"}, "--check")
ok("7 --check compares base too", rc == 4 and d["error"]["code"] == "config_changed", d)

# 8. another process holds the lock: exit 5 within about 3 s
lock = open(os.path.join(os.path.dirname(CFG), ".chain.lock"), "a")
fcntl.flock(lock, fcntl.LOCK_EX)
t0 = time.monotonic()
rc, d, _ = apply({"schema": 2, "base": rev(), "set": {"codex": {"effort": "low"}}})
dt = time.monotonic() - t0
fcntl.flock(lock, fcntl.LOCK_UN)
lock.close()
ok("8 busy: exit 5, busy, the file unchanged", rc == 5 and d["error"]["code"] == "busy" and raw_cfg() == raw, (rc, d))
ok("8 busy: answer within 3–5 s (GUI timeout 8 s)", 2.9 <= dt <= 5, dt)
rc, d, _ = apply({"schema": 2, "base": rev(), "set": {"codex": {"effort": "low"}}}, "--check")
ok("8 --check does not wait for the lock", rc == 0, d)

# 9. validation errors: exit 2, a machine code, the file untouched
base = rev()
CASES = [
    ("effort not allowed for the engine", {"set": {"agy": {"effort": "max"}}}, ("invalid_effort", "agy", "effort", "max")),
    ("model with special characters", {"set": {"codex": {"model": 'm" sandbox_mode="danger'}}},
     ("invalid_model", "codex", "model", 'm" sandbox_mode="danger')),
    ("takes_over", {"set": {"claude": {"takes_over": "always"}}},
     ("invalid_takes_over", "claude", "takes_over", "always")),
    ("on as a string", {"set": {"codex": {"on": "false"}}}, ("invalid_value", "codex", "on", "false")),
    ("model not a string", {"set": {"codex": {"model": 5}}}, ("invalid_value", "codex", "model", 5)),
    ("empty model", {"set": {"codex": {"model": ""}}}, ("invalid_value", "codex", "model", "")),
    ("non-editable field engine", {"set": {"codex": {"engine": "claude"}}}, ("field_not_editable", "codex", "engine", None)),
    ("non-editable field id", {"set": {"codex": {"id": "x"}}}, ("field_not_editable", "codex", "id", None)),
    ("new field", {"set": {"codex": {"account": "/x"}}}, ("field_not_editable", "codex", "account", None)),
    ("no such block", {"set": {"nope": {"on": True}}}, ("unknown_block", "nope", None, None)),
    ("order missing a block", {"order": ["agy", "codex"]}, ("order_mismatch", None, "order", None)),
    ("order with an extra id", {"order": ["agy", "codex", "claude", "x"]}, ("order_mismatch", None, "order", None)),
    ("order with a repeat", {"order": ["agy", "codex", "codex"]}, ("order_mismatch", None, "order", None)),
    ("unknown operation", {"rename": {"codex": "x"}}, ("unknown_field", None, "rename", None)),
]
for name, extra, (code, block, field, value) in CASES:
    rc, d, _ = apply({"schema": 2, "base": base, **extra})
    e = (d or {}).get("error") or {}
    ok(f"9 {name} — {code}", rc == 2 and d["ok"] is False and e.get("code") == code and e.get("block") == block
       and e.get("field") == field and (value is None or e.get("value") == value) and e.get("message")
       and raw_cfg() == raw, (rc, d))
for name, stdin, code in [("not JSON", "{", "invalid_json"), ("not an object", "[]", "invalid_json"),
                          ("no schema", json.dumps({"base": base}), "unsupported_schema"),
                          ("schema 1", json.dumps({"schema": 1, "base": base}), "unsupported_schema"),
                          ("no base", json.dumps({"schema": 2}), "missing_field")]:
    rc, d, _ = revo("apply", stdin=stdin)
    ok(f"9 {name} — {code}", rc == 2 and d["error"]["code"] == code and raw_cfg() == raw, (rc, d))
rc, d, _ = revo("apply", "--force", stdin="{}")
ok("9 unknown apply flag: usage, JSON", rc == 2 and d["error"]["code"] == "usage", (rc, d))

# 10. fields outside the operations do not change; top-level keys of the file stay
with open(CFG, "w") as f:
    json.dump({"limit_max_wait_min": 7}, f)
rc, d, _ = apply({"schema": 2, "base": rev(), "set": {"agy": {"on": True}}})
with open(CFG) as f:
    saved = json.load(f)
ok("10 limit_max_wait_min intact, only agy's on edited",
   rc == 0 and saved["limit_max_wait_min"] == 7
   and [c["field"] for c in d["diff"]["changes"]] == ["on"] and saved["chain"][2]["on"] is True, (d, saved))

# 11. terminal on/off/up go the same way (validation and writing), the edit shows in ls
rc, _, _ = revo("off", "1")
rc2, _, _ = revo("up", "3")
d = revo("ls", "--json")[1]
ok("11 off 1, up 3 go through apply", rc == 0 and rc2 == 0 and d["chain"][0]["on"] is False
   and [b["id"] for b in d["chain"]] == ["codex", "agy", "claude"], d["chain"])
before = raw_cfg()
for args in (("set", "2", "effort=low"), ("off", "1"), ("hook", "install", "--yes"), ("trust",), ("reset",)):
    rc, d, err = revo(*args, "--json")
    ok(f"11 {args[0]} --json: usage before running, the config unchanged", rc == 2 and d["error"]["code"] == "usage"
       and raw_cfg() == before, (rc, d, err))

# 12. a broken chain.json: ls --json gives a JSON error, not a traceback
with open(CFG, "w") as f:
    f.write('{"chain": [{"id": "x", "engine": "nope", "model": "m", "effort": "high"}]}')
rc, d, err = revo("ls", "--json")
ok("12 ls on a bad config: unknown_engine", rc == 2 and d["error"]["code"] == "unknown_engine"
   and d["error"]["block"] == "x" and "Traceback" not in err, (rc, d, err))
with open(CFG, "w") as f:
    f.write("{")
rc, d, err = revo("ls", "--json")
ok("12 broken config JSON: invalid_json", rc == 2 and d["error"]["code"] == "invalid_json", (rc, d, err))
reset_files()

# 13. engines: a catalogue for drop-downs; CLIs are looked up as files, relative PATH entries are skipped
stub = os.path.join(W, "stub")
os.makedirs(stub)
for name, where in (("codex", stub), ("agy", W)):
    p = os.path.join(where, name)
    with open(p, "w") as f:
        f.write("#!/bin/sh\necho ran >> " + os.path.join(W, "ran.txt") + "\n")
    os.chmod(p, 0o755)
rc, d, _ = revo("engines", "--json", env=dict(ENV, PATH=f".::{stub}:/usr/bin:/bin"), cwd=W)
eng = {e["name"]: e for e in (d or {}).get("engines", [])}
ok("13 engines: five engines, effort per engine, takes_over",
   rc == 0 and list(eng) == ["codex", "agy", "claude", "gemini", "vertex"]
   and eng["agy"]["efforts"] == ["low", "medium", "high", "xhigh"] and eng["gemini"]["path"] is None
   and eng["vertex"]["path"] is None
   and "max" in eng["codex"]["efforts"] and d["takes_over"] == ["-", "limit", "any_fail"]
   and eng["codex"]["models"] and eng["claude"]["custom_model"] is True, d)
ok("13 engines: codex found in PATH", eng["codex"]["installed"] is True and eng["codex"]["path"] ==
   os.path.join(stub, "codex"), eng["codex"])
ok("13 engines: agy in the current directory (\".\" and an empty PATH entry) not found",
   eng["agy"]["path"] is None or os.path.isabs(eng["agy"]["path"])
   and not os.path.realpath(eng["agy"]["path"]).startswith(os.path.realpath(W)), eng["agy"])
ok("13 engines: no CLI was run", not os.path.exists(os.path.join(W, "ran.txt")))

# 14. a review with --json outside a git repository: a JSON error
rc, d, _ = revo("--json", cwd=W)
ok("14 review --json outside git: not_git, exit 2", rc == 2 and d["error"]["code"] == "not_git", (rc, d))

# 15. one id for different engines in the global chain and in .revolver.json: each has its own limit
repo = os.path.join(W, "repo")
os.makedirs(repo)
subprocess.run(["git", "init", "-q", repo], check=True)
with open(os.path.join(repo, ".revolver.json"), "w") as f:
    json.dump({"chain": [{"id": "codex", "engine": "claude", "model": "claude-a", "effort": "low", "takes_over": "-"}]}, f)
os.makedirs(os.path.dirname(ST), exist_ok=True)
with open(ST, "w") as f:
    json.dump({"codex": {"until": T, "reason": "r", "seen_at": 0, "id": "x"}}, f)
rc, d, _ = revo("ls", "--json", cwd=repo)
ok("15 untrusted .revolver.json: repo_ignored, effective = chain",
   rc == 0 and d["source"] == "defaults" and d["repo_path"] is None and d["effective"] == d["chain"]
   and d["repo_ignored"] == os.path.join(os.path.realpath(repo), ".revolver.json"), d)
# revo trust asks in a terminal: tests/tty_run.py answers y
subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tty_run.py"), "y", REVO, "trust"], cwd=repo, env=ENV,
               capture_output=True)
rc, d, _ = revo("ls", "--json", cwd=repo)
ok("15 sol: in chain a limited codex, in effective claude without a limit",
   rc == 0 and d["source"] == "repo" and d["repo_path"] == os.path.join(os.path.realpath(repo), ".revolver.json")
   and d["state"]["codex"]["active"] is True and d["effective"][0]["engine"] == "claude"
   and d["effective_state"] == {"codex": {"limit_until": None, "active": False, "limit_source": None, "account": None}},
   d)
reset_files()

# 15a. every successful --json has schema and ok
for args in (("version",), ("ls",), ("status",), ("engines",), ("dry",)):
    rc, d, _ = revo(*args, "--json", cwd=repo)
    ok(f"15a {args[0]} --json: schema 2 and ok", rc == 0 and d.get("schema") == 2 and d.get("ok") is True, (rc, d))

# 15b. review_rounds, review runs per commit: default 2, apply settings, revo rounds
reset_files()
rc, d, _ = revo("ls", "--json")
SET0 = {"review_rounds": 2, "lang": None, "missing_review": "ask", "review_timeout_min": 30}
ok("15b ls: settings review_rounds 2, lang null (from the environment), missing_review ask, review_timeout_min 30",
   rc == 0 and d["settings"] == SET0 and d["effective_settings"] == SET0, d)
rc, d, _ = apply({"schema": 2, "base": rev(), "settings": {"review_rounds": 3}})
ok("15b apply settings: written, diff.settings", rc == 0 and json.load(open(CFG))["review_rounds"] == 3
   and d["diff"]["settings"] == [{"field": "review_rounds", "old": 2, "new": 3}] and d["diff"]["changes"] == [], d)
before = raw_cfg()
for bad in (0, 21, "3", True, None):
    rc, d, _ = apply({"schema": 2, "base": rev(), "settings": {"review_rounds": bad}})
    ok(f"15b review_rounds={bad!r} — invalid_value", rc == 2 and d["error"]["code"] == "invalid_value"
       and d["error"]["field"] == "review_rounds" and raw_cfg() == before, d)
rc, d, _ = apply({"schema": 2, "base": rev(), "settings": {"lang": "ru"}})
ok("15b lang ru written", rc == 0 and json.load(open(CFG))["lang"] == "ru", d)
rc, d, _ = apply({"schema": 2, "base": rev(), "settings": {"lang": "de"}})
ok("15b lang de — invalid_value", rc == 2 and d["error"]["field"] == "lang", d)
rc, d, _ = apply({"schema": 2, "base": rev(), "settings": {"lang": None}})
ok("15b lang null: key removed, diff ru -> null (system default)", rc == 0 and "lang" not in json.load(open(CFG))
   and d["diff"]["settings"] == [{"field": "lang", "old": "ru", "new": None}]
   and revo("ls", "--json")[1]["settings"]["lang"] is None, d)
rc, d, _ = apply({"schema": 2, "base": rev(), "settings": {"lang": None}})
ok("15b lang null again: nothing changes", rc == 0 and d["diff"]["settings"] == [], d)
rc, d, _ = apply({"schema": 2, "base": rev(), "settings": {"limit_max_wait_min": 5}})
ok("15b apply does not edit other settings", rc == 2 and d["error"]["code"] == "field_not_editable", d)
p = subprocess.run([REVO, "rounds", "4"], capture_output=True, text=True, cwd="/", env=ENV)
p2 = subprocess.run([REVO, "rounds"], capture_output=True, text=True, cwd="/", env=ENV)
p3 = subprocess.run([REVO, "rounds", "x"], capture_output=True, text=True, cwd="/", env=ENV)
ok("15b revo rounds 4 / revo rounds / a bad value", p.returncode == 0 and p2.stdout.strip() == "4"
   and p3.returncode == 2 and json.load(open(CFG))["review_rounds"] == 4, (p.stderr, p2.stdout, p3.stderr))
reset_files()

# 15c. model default: no model flag is passed to the CLI (agy is off in the defaults: switched on here)
revo("on", "3")
rc, d, _ = revo("dry", "--json", cwd=repo)
argv = {s["engine"]: s["argv"] for s in d["steps"]}
ok("15c default: no -c model / --model, effort is passed",
   rc == 0 and set(argv) == {"codex", "claude", "agy"}
   and not any(a.startswith("model=") for a in argv["codex"]) and 'model_reasoning_effort="high"' in argv["codex"]
   and "--model" not in argv["claude"] and "--effort" in argv["claude"] and "--model" not in argv["agy"], argv)
rc, d, _ = revo("engines", "--json")
ok("15c engines: default first in models", all(e["models"][0] == "default" for e in d["engines"]), d)
reset_files()

# 16. chain, config_rev and effective come from one read of chain.json: an edit by another session between reads
# does not mix old and new. In process: config.load(), then the file changes, then ls_json.
sys.path.insert(0, ROOT)
os.environ.update(XDG_CONFIG_HOME=ENV["XDG_CONFIG_HOME"], XDG_STATE_HOME=ENV["XDG_STATE_HOME"], HOME=ENV["HOME"])
from revolver import cli, config  # noqa: E402
os.chdir("/")
loaded = config.load()
apply({"schema": 2, "base": "defaults", "set": {"codex": {"model": "gpt-new"}}})
d = cli.ls_json(loaded)
ok("16 ls_json is one snapshot: chain, config_rev and effective all old",
   d["config_rev"] == "defaults" and d["chain"][0]["model"] == "default"
   and d["effective"][0]["model"] == "default" and rev() != "defaults", d)
reset_files()

# 17. message language (REVO_LANG): the same codes; extra arguments give usage; a crash in JSON mode gives internal
reset_files()
rc, d, _ = revo("apply", stdin=json.dumps({"schema": 2, "base": "defaults", "set": {"agy": {"effort": "max"}}}),
                env=dict(ENV, REVO_LANG="en"))
ok("17 REVO_LANG=en: message in English, the same code", rc == 2 and d["error"]["code"] == "invalid_effort"
   and "allowed" in d["error"]["message"] and "допустимо" not in d["error"]["message"], d)
for args in (("ls", "--bogus"), ("status", "x"), ("engines", "x"), ("version", "x"), ("doctor", "x")):
    rc, d, _ = revo(*args, "--json")
    ok(f"17 {args[0]} with an extra argument: usage", rc == 2 and d["error"]["code"] == "usage", (rc, d))
import contextlib  # noqa: E402
import io  # noqa: E402
orig_ls, buf, errbuf = cli.cmd_ls, io.StringIO(), io.StringIO()
cli.cmd_ls = lambda as_json: 1 / 0
with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(errbuf):
    rc = cli.main(["ls", "--json"])
cli.cmd_ls = orig_ls
d = json.loads(buf.getvalue() or "{}")
ok("17 an exception in JSON mode: code internal, traceback in stderr", rc == 2 and d.get("ok") is False
   and d["error"]["code"] == "internal" and "ZeroDivisionError" in d["error"]["message"]
   and "Traceback" in errbuf.getvalue(), (rc, d))

# 18. roles: derived in a chain without them, apply add/remove/role, missing_review
reset_files()
rc, d, _ = revo("ls", "--json")
ok("18 ls: no role fields in the file — the first enabled block required, the rest fallback",
   [b["role"] for b in d["chain"]] == ["required", "fallback", "fallback"], d["chain"])
revo("off", "1")
d = revo("ls", "--json")[1]
ok("18 off 1 in a chain without roles: the next enabled block becomes required (as before roles)",
   [b["role"] for b in d["chain"]] == ["fallback", "required", "fallback"] and "role" not in json.load(open(CFG))["chain"][0],
   d["chain"])
with open(CFG) as f:
    saved = json.load(f)
saved["chain"][1]["takes_over"] = "limit"
with open(CFG, "w") as f:
    json.dump(saved, f)
d = revo("ls", "--json")[1]
blocks = {b["id"]: b for b in d["chain"]}
rc, d2, _ = apply({"schema": 2, "base": d["config_rev"], "order": [b["id"] for b in d["chain"]],
                   "set": {i: {k: b[k] for k in ("on", "model", "effort", "takes_over", "role")}
                           for i, b in blocks.items()}})
ok("18 a block that became required keeps limit in the file, ls shows -, and the chain sent back as shown is accepted",
   blocks["claude"]["role"] == "required" and blocks["claude"]["takes_over"] == "-" and rc == 0
   and json.load(open(CFG))["chain"][1]["takes_over"] == "-", (d["chain"], d2))
reset_files()
revo("off", "1")
revo("on", "1")
rc, d, _ = apply({"schema": 2, "base": rev(), "set": {"agy": {"role": "required"}}})
saved = json.load(open(CFG))["chain"]
ok("18 set role: derived roles written first, agy required with takes_over -",
   rc == 0 and [(b["id"], b["role"], b["takes_over"]) for b in saved]
   == [("codex", "required", "-"), ("claude", "fallback", "any_fail"), ("agy", "required", "-")]
   and [(c["id"], c["field"]) for c in d["diff"]["changes"]] == [("agy", "takes_over"), ("agy", "role")], (d, saved))
revo("off", "1")
d = revo("ls", "--json")[1]
ok("18 off 1 in a chain with roles: roles stay", [b["role"] for b in d["chain"]] == ["required", "fallback", "required"],
   d["chain"])
rc, d, _ = apply({"schema": 2, "base": rev(), "set": {"agy": {"role": "fallback"}}})
ok("18 required -> fallback: takes_over - becomes any_fail",
   rc == 0 and json.load(open(CFG))["chain"][2] == {"id": "agy", "engine": "agy", "model": "default", "effort": "high",
                                                    "on": False, "takes_over": "any_fail", "role": "fallback"}, d)
new = {"id": "opus", "engine": "claude", "model": "claude-opus-5-5", "effort": "high", "on": True,
       "role": "required", "takes_over": "-"}
rc, d, _ = apply({"schema": 2, "base": rev(), "remove": ["claude"], "add": [new],
                  "order": ["opus", "codex", "agy"], "set": {"codex": {"on": True}}})
ok("18 remove + add + order + set in one apply",
   rc == 0 and [b["id"] for b in d["chain"]] == ["opus", "codex", "agy"] and d["chain"][0] == new
   and d["diff"]["added"] == [new] and d["diff"]["removed"] == ["claude"], d)
base = rev()
raw = raw_cfg()
for name, extra, code, field in [
        ("add a repeated id", {"add": [dict(new)]}, "duplicate_id", "id"),
        # order and set index by id before validate: a repeated id with order must not replace the existing block
        ("add a repeated id with order", {"add": [dict(new, engine="codex", model="m")],
                                          "order": ["opus", "codex", "agy"]}, "duplicate_id", "id"),
        ("add twice the same new id", {"add": [dict(new, id="x"), dict(new, id="x")]}, "duplicate_id", "id"),
        ("add without id", {"add": [{"engine": "codex", "model": "m", "effort": "high"}]}, "missing_field", "id"),
        ("add without effort", {"add": [{"id": "x", "engine": "codex", "model": "m"}]}, "missing_field", "effort"),
        ("add an unknown field", {"add": [dict(new, id="x", account="/a")]}, "unknown_field", "account"),
        ("add a bad role", {"add": [dict(new, id="x", role="main")]}, "invalid_role", "role"),
        ("required with a takeover condition", {"set": {"opus": {"takes_over": "limit"}}}, "invalid_takes_over",
         "takes_over"),
        ("remove an unknown block", {"remove": ["nope"]}, "unknown_block", None),
        ("order without the added block", {"add": [dict(new, id="x")], "order": ["opus", "codex", "agy"]},
         "order_mismatch", "order"),
        ("missing_review bad", {"settings": {"missing_review": "skip"}}, "invalid_value", "missing_review")]:
    rc, d, _ = apply({"schema": 2, "base": base, **extra})
    ok(f"18 {name} — {code}", rc == 2 and d["error"]["code"] == code and d["error"]["field"] == field
       and raw_cfg() == raw, (rc, d))
rc, d, _ = apply({"schema": 2, "base": base, "settings": {"missing_review": "note"}})
p = subprocess.run([REVO, "missing"], capture_output=True, text=True, cwd="/", env=ENV)
p2 = subprocess.run([REVO, "missing", "ask"], capture_output=True, text=True, cwd="/", env=ENV)
p3 = subprocess.run([REVO, "missing", "skip"], capture_output=True, text=True, cwd="/", env=ENV)
ok("18 missing_review: apply note, revo missing shows it, revo missing ask writes, a bad value is usage",
   rc == 0 and d["diff"]["settings"] == [{"field": "missing_review", "old": "ask", "new": "note"}]
   and p.stdout.strip() == "note" and p2.returncode == 0 and json.load(open(CFG))["missing_review"] == "ask"
   and p3.returncode == 2, (d, p.stdout, p2.stderr, p3.stderr))
rc, d, _ = apply({"schema": 2, "base": rev(), "set": {"opus": {"on": False}, "codex": {"on": False},
                                                    "agy": {"on": True}}})
rc2, d2, _ = revo("doctor", "--json")
ok("18 no enabled required block: apply allows it, doctor reports no_required_blocks",
   rc == 0 and any(c["code"] == "no_required_blocks" for c in d2["checks"]) and d2["healthy"] is False, (d, d2))
# removing the only block with a role must not turn the chain back into one without roles (a fallback would become
# required); add without a role is a fallback even where nothing else is enabled
reset_files()
os.makedirs(os.path.dirname(CFG))
with open(CFG, "w") as f:
    json.dump({"chain": [{"id": "codex", "engine": "codex", "model": "m", "effort": "high", "role": "required",
                          "takes_over": "-"},
                         {"id": "claude", "engine": "claude", "model": "m", "effort": "high", "takes_over": "limit"}]}, f)
rc, d, _ = apply({"schema": 2, "base": rev(), "remove": ["codex"]})
rc2, d2, _ = revo("doctor", "--json")
ok("18 remove the only block with a role: the rest keeps fallback, doctor reports no_required_blocks",
   rc == 0 and json.load(open(CFG))["chain"] == [{"id": "claude", "engine": "claude", "model": "m", "effort": "high",
                                                   "takes_over": "limit", "role": "fallback"}]
   and any(c["code"] == "no_required_blocks" for c in d2["checks"]), (d, d2))
rc, d, _ = apply({"schema": 2, "base": rev(), "remove": ["claude"]})
rc, d, _ = apply({"schema": 2, "base": rev(), "add": [{"id": "x", "engine": "codex", "model": "m", "effort": "high"}]})
ok("18 add without a role into an empty chain: fallback written", rc == 0
   and json.load(open(CFG))["chain"][0]["role"] == "fallback" and d["chain"][0]["role"] == "fallback", d)
rc, d, _ = apply({"schema": 2, "base": rev(), "add": [{"id": "y", "engine": "codex", "model": "m", "effort": "high",
                                                       "role": "required"}]})
ok("18 add required without takes_over: takes_over -", rc == 0 and json.load(open(CFG))["chain"][1]["takes_over"] == "-", d)
reset_files()
rc, d, _ = apply({"schema": 2, "base": rev(), "add": [{"id": "x", "engine": "codex", "model": "m", "effort": "high"}]})
ok("18 add into a chain without roles: the derived roles are written, the first block stays required",
   rc == 0 and [b.get("role") for b in json.load(open(CFG))["chain"]] == ["required", "fallback", "fallback", "fallback"],
   d)
rc, d, _ = revo("engines", "--json")
ok("18 engines: roles, takes_over by role, missing_review values",
   d["roles"] == ["required", "fallback"]
   and d["takes_over_by_role"] == {"required": ["-"], "fallback": ["limit", "any_fail"]}
   and d["missing_review"] == ["ask", "note"], d)
reset_files()

# 19. project: a vertex block's Google Cloud project, pinned in the chain
os.makedirs(os.path.dirname(CFG), exist_ok=True)
with open(CFG, "w") as f:
    json.dump({"chain": [{"id": "codex", "engine": "codex", "model": "m", "effort": "high", "role": "required",
                          "takes_over": "-"},
                         {"id": "vx", "engine": "vertex", "model": "gemini-4-hydrogen", "effort": "high",
                          "takes_over": "limit"}]}, f)
rc, d, _ = apply({"schema": 2, "base": rev(), "set": {"vx": {"project": "my-project-123"}}})
ok("19 apply set project on vertex: written, shown in ls --json",
   rc == 0 and json.load(open(CFG))["chain"][1]["project"] == "my-project-123"
   and revo("ls", "--json")[1]["chain"][1]["project"] == "my-project-123", d)
for name, ops, code in (
        ("project on a non-vertex block", {"set": {"codex": {"project": "my-project-123"}}}, "invalid_project"),
        ("project that is not a project id", {"set": {"vx": {"project": "evil.example.com/x"}}}, "invalid_project"),
        ("project upper case", {"set": {"vx": {"project": "My-Project"}}}, "invalid_project"),
        ("project empty", {"set": {"vx": {"project": ""}}}, "invalid_value")):
    before = raw_cfg()
    rc, d, _ = apply(dict(ops, schema=2, base=rev()))
    ok(f"19 {name}: {code}, the file untouched", rc == 2 and d["error"]["code"] == code and raw_cfg() == before, d)
rc, d, _ = apply({"schema": 2, "base": rev(), "add": [{"id": "vx2", "engine": "vertex", "model": "m",
                                                       "effort": "low", "project": "other-proj-1"}]})
ok("19 add a vertex block with a project", rc == 0 and json.load(open(CFG))["chain"][2]["project"] == "other-proj-1", d)
before = raw_cfg()
rc, d, _ = apply({"schema": 2, "base": rev(), "set": {"vx": {"project": None}}}, "--check")
ok("19 apply --check project null: the removal is in diff.changes (new null), the file untouched",
   rc == 0 and {"id": "vx", "field": "project", "old": "my-project-123", "new": None} in d["diff"]["changes"]
   and raw_cfg() == before, d)
rc, d, _ = apply({"schema": 2, "base": rev(), "set": {"vx": {"project": None}}})
ok("19 apply project null removes the field", rc == 0 and "project" not in json.load(open(CFG))["chain"][1], d)
p = subprocess.run([REVO, "set", "2", "project=pinned-proj-9"], capture_output=True, text=True, env=ENV, cwd="/")
ok("19 revo set N project=…: written, echoed", p.returncode == 0
   and json.load(open(CFG))["chain"][1]["project"] == "pinned-proj-9" and "pinned-proj-9" in p.stdout, p.stdout + p.stderr)
p = subprocess.run([REVO, "ls"], capture_output=True, text=True, env=ENV, cwd="/")
ok("19 revo ls names the pinned project", "vx: проект Google Cloud pinned-proj-9" in p.stdout, p.stdout)
p = subprocess.run([REVO, "dry", "HEAD"], capture_output=True, text=True, env=ENV, cwd=ROOT)
ok("19 revo dry names the pinned project", "проект pinned-proj-9" in p.stdout, p.stdout + p.stderr)
p = subprocess.run([REVO, "set", "2", "project=-"], capture_output=True, text=True, env=ENV, cwd="/")
ok("19 revo set N project=- removes the field", p.returncode == 0 and "project" not in json.load(open(CFG))["chain"][1],
   p.stdout + p.stderr)
rc, d, _ = revo("engines", "--json")
e = {x["name"]: x for x in d["engines"]}
ok("19 engines: block_fields and project_pattern for vertex only",
   e["vertex"]["block_fields"] == ["project"] and e["vertex"]["project_pattern"]
   and e["vertex"]["projects"] == [] and e["codex"]["block_fields"] == [] and "projects" not in e["codex"], d)
reset_files()

# a bool is not a number (True == 1 in Python): version and limit_max_wait_min refuse true
for field, code in (("version", "unsupported_version"), ("limit_max_wait_min", "invalid_value")):
    reset_files()
    os.makedirs(os.path.dirname(CFG), exist_ok=True)
    with open(CFG, "w") as f:
        json.dump({"version": 1, "chain": [{"id": "codex", "engine": "codex", "model": "default", "effort": "high",
                                            "on": True, "role": "required", "takes_over": "-"}], field: True}, f)
    rc, d, _ = revo("ls", "--json")
    ok(f"{field}: true is refused ({code})", rc != 0 and d.get("error", {}).get("code") == code, d)
reset_files()

# revo add: the same add as apply — roles written into the chain, the new block a fallback
for name, chain0 in (("an empty chain", []),
                     ("a chain without roles", [{"id": "codex", "engine": "codex", "model": "default",
                                                 "effort": "high", "on": True, "takes_over": "-"}])):
    reset_files()
    os.makedirs(os.path.dirname(CFG), exist_ok=True)
    with open(CFG, "w") as f:
        json.dump({"version": 1, "chain": chain0}, f)
    p = subprocess.run([REVO, "add", "claude", "default", "high"], capture_output=True, text=True, cwd="/", env=ENV)
    ch = json.load(open(CFG))["chain"]
    ok(f"add to {name}: the new block is a fallback, every block has its role in the file",
       p.returncode == 0 and ch[-1]["engine"] == "claude" and ch[-1].get("role") == "fallback"
       and ch[-1]["on"] is False and all("role" in b for b in ch), p.stdout + p.stderr + json.dumps(ch))
reset_files()

print(f"total: {PASS} ok, {FAIL} fail (test directory: {W})")
sys.exit(1 if FAIL else 0)
