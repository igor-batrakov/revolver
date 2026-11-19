"""The Codex permission profile (revolver/engines/codex.py): valid TOML with the right structure; paths with emoji,
quotes and DEL are encoded without surrogate pairs. Also: the Claude hook without the shared parser next to it refuses.
Run: python3 tests/test_codex_profile.py (needs Python >= 3.11 for tomllib)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, ROOT)
from revolver.engines import codex  # noqa: E402

fails = 0


def check(what, cond):
    global fails
    if not cond:
        fails += 1
        print("FAIL", what)


for s in ("/tmp/🧪-topic/.git", 'a"b\\c', "del\x7fx", "кириллица/путь", "tab\tnew\nline"):
    try:
        got = tomllib.loads(f"x = {codex.toml_str(s)}")["x"]
    except tomllib.TOMLDecodeError as e:
        got = f"<TOML error: {e}>"
    check(f"toml_str({s!r}) → {got!r}", got == s)

prof = tomllib.loads(codex.permissions())["permissions"]["revo-review"]
fs = prof["filesystem"]
check("root denied", fs[":root"] == "deny")
check("system minimum readable", fs[":minimal"] == "read")
check("repository root readable", fs[":workspace_roots"]["."] == "read")
check("secrets in the repository denied", all(fs[":workspace_roots"][g] == "deny" for g in codex.SECRET_GLOBS))
check("no network", prof["network"]["enabled"] is False)
home = os.path.realpath(os.path.expanduser("~"))
check("$HOME and its ancestors not opened", not any(
    k in ("/", home) or home.startswith(k.rstrip("/") + "/") for k in fs if k.startswith("/")))

# Codex masks cover the same secrets as SECRET_NAME/SECRET_DIRS of the hooks (case-insensitive, as the Codex sandbox)
import fnmatch  # noqa: E402
import importlib.util  # noqa: E402

_s = importlib.util.spec_from_file_location("agy_hook", os.path.join(ROOT, "revolver", "hookscripts", "agy-review-hook.py"))
H = importlib.util.module_from_spec(_s)
_s.loader.exec_module(H)


def codex_denies(rel: str) -> bool:
    rel = rel.lower()
    for g in codex.SECRET_GLOBS:
        g = g.lower()
        if g.endswith("/**"):   # a directory anywhere in the path
            if f"/{g[3:-3]}/" in f"/{rel}":
                return True
        elif fnmatch.fnmatchcase(rel.rsplit("/", 1)[-1], g[3:]):
            return True
    return False


for rel in (".env", "a/.env.local", ".envrc", "k.pem", "UPPER.PEM", "x.key", "c.p12", "id_rsa", "id_ed25519.pub",
            ".netrc", ".npmrc", ".pgpass", "credentials", "credentials.json", "client_secret.json", "app-secrets.yaml",
            "d/.ssh/config", "d/.aws/credentials", "d/.kube/config", "d/.docker/config.json", "d/.gnupg/pubring.kbx"):
    check(f"secret {rel}: hook {H.is_secret(rel)}, Codex masks {codex_denies(rel)}",
          H.is_secret(rel) and codex_denies(rel))
# Codex masks close .env.example (stricter than the hook, which is fine); regular code stays open
for rel in ("src/app.py", "README.md", "test_secret_handling.py"):
    check(f"not a secret {rel}: Codex masks leave it open", not codex_denies(rel))

# the Claude hook without agy-review-hook.py next to it refuses (rather than crashing, which Claude would ignore)
d = tempfile.mkdtemp(prefix="revo-hookload-")
shutil.copy(os.path.join(ROOT, "revolver", "hookscripts", "claude-review-hook.py"), d)
p = subprocess.run([sys.executable, "-I", os.path.join(d, "claude-review-hook.py"), ROOT],
                   input=json.dumps({"tool_name": "Read", "tool_input": {"file_path": "README.md"}, "cwd": ROOT}).encode(),
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
try:
    dec = json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"]
except (ValueError, KeyError):
    dec = f"exit {p.returncode}, output {p.stdout[:100]!r}"
shutil.rmtree(d, True)
check(f"hook without the shared parser: {dec}", dec == "deny")

print(f"Codex profile and hook loading: {'all ok' if not fails else f'{fails} fail'}")
sys.exit(1 if fails else 0)
