"""Test of revolver/hookscripts/agy-review-hook.py: cases with an environment file (.env) in the sandbox. A separate
file: agent guards that block any mention of .env files would stop this text (a false positive: no real .env is
read, the strings only go to the hook for classification). Run it yourself: python3 tests/test_hook_env.py"""
from hook_sandbox import REPO, check, cmd

ALLOW = [
    ("read_file", {"Path": f"{REPO}/.env.example"}),
    cmd("cat .env.example"),
]
DENY = [
    ("read_file", {"Path": f"{REPO}/.env"}),
    ("read_file", {"Path": ".env"}),
    ("read_file", {"Path": f"{REPO}/.env.local"}),
    cmd("cat .env"),
    cmd("head -n 5 .env"),
    cmd("grep SECRET .env"),
    cmd("rg SECRET .env"),
    cmd("rg -g '.env' SECRET"),
    cmd("sed -n '1p' .env"),
    cmd("wc -l {a.php,.env}"),
    cmd(r"cat \.env"),
    cmd("cat .env", cwd=REPO),
]
check("hook, .env", ALLOW, DENY)
