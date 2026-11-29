#!/usr/bin/env python3
"""The gemini engine (Gemini API) against a local stub server: what is sent (the key only in the header, rules, diff,
full files, no secrets), how answers are read, the size limit, doctor/engines/dry. No network."""
import atexit
import glob
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVO = os.path.join(ROOT, "revo")
W = tempfile.mkdtemp(prefix="revo-gemini.")
# the test directory is removed on exit, even after a failure
atexit.register(shutil.rmtree, W, True)

# --- the stub API: records requests, answers with MODE ---
REQS = []
MODE = {"status": 200, "body": None}


def answer(text, reason="STOP", thought=False):
    parts = ([{"text": "думаю…", "thought": True}] if thought else []) + [{"text": text}]
    return {"candidates": [{"content": {"parts": parts, "role": "model"}, "finishReason": reason}]}


class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        REQS.append({"path": self.path, "key": self.headers.get("x-goog-api-key"),
                     "auth": self.headers.get("Authorization"), "uproj": self.headers.get("x-goog-user-project"),
                     "body": json.loads(self.rfile.read(n).decode())})
        # seq: answers for the next requests in turn, (status, body, Retry-After or None); then MODE as usual
        status, body, retry_after = MODE["seq"].pop(0) if MODE.get("seq") else (MODE["status"], MODE["body"], None)
        b = json.dumps(body).encode()
        cut = MODE.get("cut") and MODE["cut"] in self.path
        self.send_response(MODE.get("cut_status", status) if cut else status)
        if retry_after is not None:
            self.send_header("Retry-After", retry_after)
        if MODE.get("location"):
            self.send_header("Location", MODE["location"])
        self.send_header("Content-Type", "application/json")
        # cut: Content-Length promises more than is sent, the client gets IncompleteRead
        self.send_header("Content-Length", str(len(b) + 1000 if cut else len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        # a followed redirect arrives here: it is recorded with the key it carried
        REQS.append({"path": self.path, "key": self.headers.get("x-goog-api-key"), "body": {}})
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}"

ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_", "AGY_", "REVO_", "GEMINI_"))}
ENV.update(HOME=os.path.join(W, "home"), XDG_CONFIG_HOME=os.path.join(W, "cfg"), XDG_STATE_HOME=os.path.join(W, "st"),
           REVO_LANG="ru", GEMINI_API_KEY="test-key-123", REVO_GEMINI_TEST_URL=URL, TMPDIR=W + "/",
           REVO_GEMINI_TEST_SLEEP_FACTOR="0")
# the macOS keychain does not follow HOME: a stub security (no such item) keeps a real key of this machine out
NOKEYCHAIN = os.path.join(W, "nokeychain")
os.makedirs(NOKEYCHAIN)
with open(os.path.join(NOKEYCHAIN, "security"), "w") as f:
    f.write("#!/bin/sh\nexit 44\n")
os.chmod(os.path.join(NOKEYCHAIN, "security"), 0o755)
ENV["PATH"] = NOKEYCHAIN + os.pathsep + ENV["PATH"]
os.makedirs(os.path.join(W, "cfg", "revolver"))
os.makedirs(ENV["HOME"])
CFG = os.path.join(W, "cfg", "revolver", "chain.json")


def chain(*blocks, auto=None):
    with open(CFG, "w") as f:
        json.dump({"version": 1, "chain": list(blocks), **({"auto": auto} if auto else {})}, f)


GEM = {"id": "gem", "engine": "gemini", "model": "gemini-3.8-flash", "effort": "high", "role": "required",
       "takes_over": "-"}
chain(GEM)

REPO = os.path.join(W, "repo")
os.makedirs(REPO)


def git(*a):
    subprocess.run(["git", *a], cwd=REPO, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def write(p, s):
    full = os.path.join(REPO, p)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as f:
        f.write(s)


git("init", "-q", "-b", "main")
git("config", "user.email", "t@example.com")
git("config", "user.name", "t")
write("AGENTS.md", "# Правила\nПРАВИЛО-МАРКЕР: деньги в копейках.\n")
write("a.py", "def f(x):\n    return x + 1\n")
git("add", ".")
git("commit", "-qm", "init")
write("a.py", "def f(x):\n    return x + 2\n")
write(".env", "PASSWORD=hunter2hunter2\n")
git("add", "-f", "a.py", ".env")
git("commit", "-qm", "change f")

PASS = FAIL = 0


def ok(name, cond, out=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"ok   {name}")
    else:
        FAIL += 1
        print(f"FAIL {name}")
        for line in out.splitlines()[-6:]:
            print(f"     | {line}")


def rv(*args, env=None):
    REQS.clear()
    p = subprocess.run([REVO, *args], cwd=REPO, env=env or ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.stdout.decode("utf-8", "replace")
    return p.returncode, out, (out.strip().splitlines() or [""])[-1]


def sent():
    return REQS[0]["body"]["contents"][0]["parts"][0]["text"] if REQS else ""


# 1. a commit: review, the key only in the header, rules + diff + full file, .env not sent
MODE.update(status=200, body=answer("1. a.py:2 — суть — сценарий", thought=True))
rc, out, last = rv("HEAD")
ok("1 exit 0, Gemini API review", rc == 0 and last == "[revo: модель gemini-3.8-flash, effort high]", out)
r = REQS[0] if REQS else {"path": "", "key": "", "body": {}}
ok("1 one request, model in the path, key only in the header",
   len(REQS) == 1 and r["path"] == "/models/gemini-3.8-flash:generateContent" and r["key"] == "test-key-123"
   and "test-key-123" not in r["path"] and "test-key-123" not in json.dumps(r["body"]), out)
ok("1 thinking level = effort", r["body"].get("generationConfig") == {"thinkingConfig": {"thinkingLevel": "high"}})
t = sent()
ok("1 rules, diff and the file after the change are sent",
   "ПРАВИЛО-МАРКЕР" in t and "+    return x + 2" in t and "===== Файл после изменения: a.py =====" in t
   and "change f" in t and "Замечаний нет" in t, t[:400])
ok("1 .env neither sent nor its value printed", ".env" not in t.split("=====", 1)[-1].replace("AGENTS", "")
   and "hunter2" not in t and "секретные файлы не отправлены: .env" in out and "hunter2" not in out, out)
ok("1 thought parts are not the review", "думаю" not in out, out)

# 2. answers that are not a review: no format, cut off, blocked, HTTP 429, not JSON
for name, status, body, want in [
        ("no review format", 200, answer("Посмотрел, всё хорошо."), "ответ без формата ревью"),
        ("cut off (MAX_TOKENS)", 200, answer("1. a.py:1 — суть", reason="MAX_TOKENS"), "ответ оборван (MAX_TOKENS)"),
        ("blocked prompt", 200, {"promptFeedback": {"blockReason": "SAFETY"}}, "запрос отклонён (SAFETY)"),
        ("HTTP 429", 429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "quota"}},
         "HTTP 429: RESOURCE_EXHAUSTED quota"),
        ("HTTP 403", 403, {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "nope"}},
         "HTTP 403: PERMISSION_DENIED nope")]:
    MODE.update(status=status, body=body)
    rc, out, last = rv("HEAD")
    ok(f"2 {name}: exit 1, no review", rc == 1 and want in out and "РЕВЬЮ GEMINI API НЕ ВЫПОЛНЕНО" in out, out)
    if status == 429:
        ok("2 a 429 is retried once, then a failure", len(REQS) == 2 and "HTTP 429 — повтор через 60 с" in out, out)
    elif status == 403:
        ok("2 a 403 is not retried", len(REQS) == 1 and "повтор" not in out, out)
st = os.path.join(W, "st", "revolver", "limits.json")
ok("2 a 429 records no limit", not os.path.exists(st) or "gemini" not in open(st).read())

# 2b. 429 then a review: the retry gives the review; 503 is not retried (it may come after billed thinking)
E429 = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "busy"}}
MODE.update(status=200, body=answer("Замечаний нет"), seq=[(429, E429, "5")])
rc, out, last = rv("HEAD")
ok("2b 429 then 200: exit 0, two requests, the same body, the pause from Retry-After",
   rc == 0 and len(REQS) == 2 and REQS[0]["body"] == REQS[1]["body"] and "Замечаний нет" in out
   and "HTTP 429 — повтор через 5 с" in out, out)
MODE.update(status=200, body=answer("Замечаний нет"),
            seq=[(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "x"}}, None)])
rc, out, last = rv("HEAD")
ok("2b 503: no retry, exit 1", rc == 1 and len(REQS) == 1 and "HTTP 503" in out, out)
MODE["seq"] = []

# 2c. the pause and the budget (the function, without a server)
sys.path.insert(0, ROOT)
from revolver.engines import gemini as G  # noqa: E402
ok("2c Retry-After: absent, 0, negative, a date -> 60; 5 -> 5; 999 -> 120",
   [G.retry_pause(v) for v in (None, "0", "-5", "Wed, 21 Oct 2026 07:28:00 GMT", "5", " 120 ", "121", "999")]
   == [60, 60, 60, 60, 5, 120, 120, 120])
ok("2c the budget is checked before the pause",
   G.retry_wait("30", 89) is None and G.retry_wait("30", 90) == 30
   and G.retry_wait(None, 119) is None and G.retry_wait(None, 120) == 60)
slept = []
real_sleep, real_monotonic = G.time.sleep, G.time.monotonic
try:
    G.time.sleep = slept.append
    os.environ[G.RETRY_TEST_ENV] = "0"
    G._sleep(60, True)
    G._sleep(60, False)
finally:
    G.time.sleep = real_sleep
    os.environ.pop(G.RETRY_TEST_ENV, None)
ok("2c the test sleep factor is honoured only for the local server", slept == [0.0, 60], str(slept))


class Trickle:
    """A response whose body comes one socket read at a time while the clock runs: 10 s per read."""
    length = None

    def __init__(self):
        self.n = 0

    def read1(self, size):
        self.n += 1
        G.time.monotonic = lambda n=self.n: 100.0 + n * 10
        return b"x"


t = Trickle()
try:
    G.time.monotonic = lambda: 100.0
    G._read(t, 125.0)
    stopped = False
except G.BudgetSpent:
    stopped = True
finally:
    G.time.monotonic = real_monotonic
ok("2c a trickling answer stops at the deadline, after the reads that fit", stopped and t.n == 3, str(t.n))


class SlowEnd(Trickle):
    """The body fits, but the final (empty) read ends past the deadline: slow chunked trailers."""
    def read1(self, size):
        self.n += 1
        G.time.monotonic = lambda n=self.n: 100.0 + (50 if n == 2 else 1)
        return b"x" if self.n == 1 else b""


try:
    G.time.monotonic = lambda: 100.0
    G._read(SlowEnd(), 125.0)
    stopped = False
except G.BudgetSpent:
    stopped = True
finally:
    G.time.monotonic = real_monotonic
ok("2c the end of the answer past the deadline is not an answer", stopped)

# 2d. tokens: usageMetadata goes to the --auto journal, also for an answer that is not a review (Google billed it)
ok("2d usage_tokens: counts, missing or malformed -> 0, no metadata -> {}",
   G.usage_tokens({"usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2, "thoughtsTokenCount": True,
                                     "totalTokenCount": -1}}) == {"prompt": 10, "candidates": 2, "thoughts": 0,
                                                                  "total": 0}
   and G.usage_tokens({}) == {} and G.usage_tokens([]) == {})
# 3. a secret in the content: nothing is sent, only the kind is named
write("b.py", 'TOKEN = "ghp_' + "a" * 36 + '"\n')
git("add", "b.py")
git("commit", "-qm", "secret")
MODE.update(status=200, body=answer("Замечаний нет"))
rc, out, last = rv("HEAD")
ok("3 a secret in the payload: exit 1, no request, value not printed",
   rc == 1 and not REQS and "похоже на секрет (github_token)" in out and "a" * 36 not in out, out)
git("reset", "-q", "--hard", "HEAD~1")

# 4. uncommitted: a new untracked file is sent in full
write("new.py", "NEW_FILE_MARKER = 1\n")
rc, out, last = rv()
ok("4 uncommitted: the new file is sent", rc == 0 and "NEW_FILE_MARKER" in sent() and "new.py" in sent(), out)
os.remove(os.path.join(REPO, "new.py"))
# only an untracked binary file: nothing to send, no paid request
with open(os.path.join(REPO, "img.bin"), "wb") as f:
    f.write(b"\x00\x01\x02" * 100)
rc, out, last = rv()
ok("4 uncommitted: only a binary file — no request, exit 1", rc == 1 and not REQS and "нечего отправить" in out, out)
os.remove(os.path.join(REPO, "img.bin"))

# 5. size: the full file does not fit — the diff alone; the diff does not fit — no request
write("big.txt", "строка\n" * 120_000)   # ~1.5 MB
git("add", "big.txt")
git("commit", "-qm", "big")
rc, out, last = rv("HEAD")
ok("5 a diff over the limit: exit 1, no request", rc == 1 and not REQS and "не отправлено" in out
   and "тяжелее всего, КБ: big.txt (" in out and "порциями" in out, out)
with open(os.path.join(REPO, "big.txt"), "a") as f:
    f.write("ещё строка\n")
git("commit", "-qam", "small change in a big file")
rc, out, last = rv("HEAD")
ok("5 a big file: the diff alone", rc == 0 and len(REQS) == 1 and "отправлен только дифф" in out
   and "+ещё строка" in sent() and "Файл после изменения: big.txt" not in sent(), out)

# 6. --hard: the adversarial prompt
rc, out, last = rv("--hard", "HEAD")
ok("6 --hard: adversarial prompt", rc == 0 and sent().startswith("Состязательное код-ревью"), out)

# 7. --base
rc, out, last = rv("--base", "HEAD~1")
ok("7 --base: commits and the diff", rc == 0 and "===== Коммиты =====" in sent() and "small change" in sent(), out)

# 8. a non-local test URL is ignored (the key must not leave for a foreign host); dry shows the request
env = dict(ENV, REVO_GEMINI_TEST_URL="http://example.com:1")
rc, out, last = rv("dry", "--json", env=env)
d = json.loads(out) if rc == 0 else {}
ok("8 dry: argv is the request to the real API, a foreign test URL ignored",
   d.get("steps", [{}])[0].get("argv") ==
   ["POST", "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"], out)
# a leading zero in the port is still the local server (urllib connects to the same port): never the real API
zero = URL.replace("127.0.0.1:", "127.0.0.1:0")
rc, out, last = rv("dry", "--json", env=dict(ENV, REVO_GEMINI_TEST_URL=zero))
d = json.loads(out) if rc == 0 else {}
ok("8 dry: a port with a leading zero stays local",
   (d.get("steps", [{}])[0].get("argv") or ["", ""])[1].startswith(zero + "/"), out)
# a URL that starts like the local server but goes elsewhere (userinfo), or is not plainly 127.0.0.1:<port>
for bad in ("http://127.0.0.1:80@example.com", "http://127.0.0.1:1@example.com:2", "http://127.0.0.1:1#@example.com",
            "http://127.0.0.1:1?x=@example.com", "http://127.0.0.1.example.com:1", "https://127.0.0.1:1",
            "http://127.0.0.1", "http://127.0.0.1:x"):
    rc, out, last = rv("dry", "--json", env=dict(ENV, REVO_GEMINI_TEST_URL=bad))
    d = json.loads(out) if rc == 0 else {}
    ok(f"8 dry: {bad} is not the local server — the real API",
       d.get("steps", [{}])[0].get("argv") ==
       ["POST", "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"], out)

# 9. doctor and engines: the key instead of a CLI, never the key itself
rc, out, last = rv("doctor", "--json")
d = json.loads(out) if out.strip().startswith("{") else {}
k = [c for c in d.get("checks", []) if c["name"] == "key:gemini"]
ok("9 doctor: key:gemini ok from GEMINI_API_KEY", k and k[0]["ok"] and "GEMINI_API_KEY" in k[0]["detail"]
   and "test-key-123" not in out, out)
rc, out, last = rv("engines", "--json")
e = [x for x in json.loads(out)["engines"] if x["name"] == "gemini"] if rc == 0 else []
ok("9 engines --json: gemini installed, no path", e and e[0]["installed"] is True and e[0]["path"] is None, out)
env = {k: v for k, v in ENV.items() if k != "GEMINI_API_KEY"}
rc, out, last = rv("HEAD", env=env)
ok("9 no key: exit 1, the hint, no request", rc == 1 and not REQS and "нет ключа Gemini API" in out, out)

# 10. a fallback covers a failed Gemini API (any_fail), as for any other engine
chain(dict(GEM, model="gemini-x"), {"id": "gem2", "engine": "gemini", "model": "gemini-y", "effort": "low",
                                    "role": "fallback", "takes_over": "any_fail"})
MODE.update(status=500, body={"error": {"code": 500, "status": "INTERNAL", "message": "boom"}})
rc, out, last = rv("HEAD")
ok("10 two failed blocks, both asked", rc == 1 and len(REQS) == 2 and "gemini-y" in out, out)
chain(GEM)

# 11. after the adversarial review: a redirect is not followed (the key would go along)
MODE.update(status=302, body={}, location=URL + "/leak")
rc, out, last = rv("HEAD")
ok("11 redirect: not followed, exit 1", rc == 1 and len(REQS) == 1 and "HTTP 302" in out, out)
MODE.pop("location")

# 12. no finishReason: not a review; --hard asks for the numbered format
MODE.update(status=200, body={"candidates": [{"content": {"parts": [{"text": "Замечаний нет"}]}}]})
rc, out, last = rv("HEAD")
ok("12 no finishReason: exit 1", rc == 1 and "ответ оборван ()" in out, out)
MODE.update(status=200, body=answer("Замечаний нет"))
rc, out, last = rv("--hard", "HEAD")
ok("12 --hard: the format line is in the prompt", rc == 0 and "пронумерованный список" in sent(), out)

# 13. a file named "*" does not pull .env back in (literal pathspecs); textconv and external diff do not run
MARK = os.path.join(W, "textconv-ran")
write(".gitattributes", "*.py diff=evil\n")
git("config", "diff.evil.textconv", f"touch {MARK}; cat")
git("config", "diff.external", f"sh -c 'touch {MARK}'")
write("*", "star\n")
write(".env", "PASSWORD=short\n")
write("a.py", "def f(x):\n    return x + 3\n")
git("add", "-f", "*", ".env", "a.py", ".gitattributes")
git("commit", "-qm", "star")
rc, out, last = rv("HEAD")
ok("13 a file named *: .env still not sent", rc == 0 and "PASSWORD=short" not in sent() and "star" in sent(), out)
ok("13 textconv and diff.external did not run", not os.path.exists(MARK) and "+    return x + 3" in sent(), out)
git("config", "--unset", "diff.external")

# 14. uncommitted: a tracked directory replaced by a symlink to a secret directory is not read through
write("public/config", "PUBLIC\n")
git("add", "public/config")
git("commit", "-qm", "public")
write(".ssh/config", "SSH-SECRET-MARKER\n")
shutil.rmtree(os.path.join(REPO, "public"))
os.symlink(".ssh", os.path.join(REPO, "public"))
rc, out, last = rv()
ok("14 a symlinked directory: the secret behind it is not sent", "SSH-SECRET-MARKER" not in sent()
   and "SSH-SECRET-MARKER" not in out, out)

# 15. vertex: Gemini through Vertex AI with a gcloud token (stub gcloud), the same review path
STUB = os.path.join(W, "stub")
os.makedirs(STUB)
with open(os.path.join(STUB, "gcloud"), "w") as f:
    f.write('#!/bin/sh\ncase "$*" in\n'
            '  "auth print-access-token") [ -f "$GCLOUD_NOTOKEN" ] && exit 1; echo ya29.test-token;;\n'
            '  "config get-value project") echo "${GCLOUD_PROJECT_OUT-p-test-123}";;\n'
            '  *) exit 2;;\nesac\n')
os.chmod(os.path.join(STUB, "gcloud"), 0o755)
VENV = {k: v for k, v in ENV.items() if k not in ("GEMINI_API_KEY", "REVO_GEMINI_TEST_URL")}
VENV.update(PATH=STUB + os.pathsep + ENV["PATH"], REVO_VERTEX_TEST_URL=URL,
            GCLOUD_NOTOKEN=os.path.join(W, "no-token"))
chain(dict(GEM, engine="vertex"))
MODE.update(status=200, body=answer("Замечаний нет"))
rc, out, last = rv("HEAD", env=VENV)
r = REQS[0] if REQS else {}
ok("15 vertex: review through the project URL, bearer token and user project, no api key",
   rc == 0 and r.get("path") == "/projects/p-test-123/locations/global/publishers/google/models/"
   "gemini-3.8-flash:generateContent" and r.get("auth") == "Bearer ya29.test-token"
   and r.get("uproj") == "p-test-123" and r.get("key") is None and "ya29" not in out, out)
for bad in ("http://example.com:1", "http://127.0.0.1:80@example.com"):
    rc, out, last = rv("dry", "--json", env=dict(VENV, REVO_VERTEX_TEST_URL=bad))
    d = json.loads(out) if rc == 0 else {}
    argv = d.get("steps", [{}])[0].get("argv") or ["", ""]
    ok(f"15 vertex dry: {bad} is not the local server — the real API",
       argv[0] == "POST" and argv[1].startswith("https://aiplatform.googleapis.com/") and "example" not in argv[1], out)
rc, out, last = rv("HEAD", env=dict(VENV, REVO_VERTEX_PROJECT="evil.example.com/x"))
ok("15 vertex: a project that is not a project id is refused, no request",
   rc == 1 and not REQS and "нет проекта Google Cloud" in out, out)
rc, out, last = rv("HEAD", env=dict(VENV, GCLOUD_PROJECT_OUT=""))
ok("15 vertex: no gcloud project: exit 1, the hint", rc == 1 and not REQS and "gcloud config set project" in out, out)
open(os.path.join(W, "no-token"), "w").close()
rc, out, last = rv("HEAD", env=VENV)
ok("15 vertex: no token: exit 1, no request", rc == 1 and not REQS and "gcloud auth login" in out, out)
os.remove(os.path.join(W, "no-token"))
rc, out, last = rv("doctor", "--json", env=VENV)
d = json.loads(out) if out.strip().startswith("{") else {}
ok("15 vertex: doctor auth:vertex ok (gcloud in PATH)",
   any(c["name"] == "auth:vertex" and c["ok"] for c in d.get("checks", [])), out)
chain(GEM)

# 16. an answer cut off mid-way (IncompleteRead): a plain engine failure, the fallback still reviews
FB = {"id": "gem2", "engine": "gemini", "model": "gemini-y", "effort": "low", "role": "fallback",
      "takes_over": "any_fail"}
chain(dict(GEM, model="gemini-x"), FB)
MODE.update(status=200, body=answer("Замечаний нет"), cut="gemini-x")
rc, out, last = rv("HEAD")
ok("16 a cut-off answer: no crash, the fallback reviews, exit 0",
   rc == 0 and len(REQS) == 2 and "ответ оборван: IncompleteRead" in out and "Traceback" not in out
   and "gemini-y" in last, out)
MODE.update(cut_status=500)
rc, out, last = rv("HEAD")
ok("16 a cut-off HTTP 500 body: HTTP 500 without the text, the fallback reviews",
   rc == 0 and len(REQS) == 2 and "HTTP 500" in out and "Traceback" not in out, out)
MODE.pop("cut_status")
rc, out, last = rv("HEAD", "--json")
d = json.loads(out[out.index("{"):]) if "{" in out else {}
ok("16 --json: no internal error, ok", rc == 0 and d.get("ok") is True and "internal" not in out, out)
chain(dict(GEM, engine="vertex", model="gemini-x"), dict(FB, engine="vertex"))
rc, out, last = rv("HEAD", env=VENV)
ok("16 vertex, the same path: no crash, the fallback reviews",
   rc == 0 and len(REQS) == 2 and "ответ оборван" in out and "Traceback" not in out, out)
MODE.pop("cut")
chain(GEM)

# 17. vertex: the block's project wins over REVO_VERTEX_PROJECT and gcloud's
chain(dict(GEM, engine="vertex", project="pinned-proj-9"))
MODE.update(status=200, body=answer("Замечаний нет"))
rc, out, last = rv("HEAD", env=dict(VENV, REVO_VERTEX_PROJECT="env-proj-1"))
r = REQS[0] if REQS else {}
ok("17 vertex: the block's project in the URL and x-goog-user-project",
   rc == 0 and r.get("path", "").startswith("/projects/pinned-proj-9/") and r.get("uproj") == "pinned-proj-9", out)
chain(dict(GEM, engine="vertex"))
rc, out, last = rv("HEAD", env=dict(VENV, REVO_VERTEX_PROJECT="env-proj-1"))
r = REQS[0] if REQS else {}
ok("17 vertex: without a block project REVO_VERTEX_PROJECT still applies",
   rc == 0 and r.get("path", "").startswith("/projects/env-proj-1/") and r.get("uproj") == "env-proj-1", out)
chain(GEM)

# 18. a change over the size limit counts as a limit: a takes_over=limit fallback is asked; a plain failure is not
LFB = dict(FB, takes_over="limit")
chain(dict(GEM, model="gemini-x"), LFB)
MODE.update(status=500, body={"error": {"code": 500, "status": "INTERNAL", "message": "boom"}})
rc, out, last = rv("HEAD")
ok("18 a plain failure: the limit fallback is not asked", rc == 1 and len(REQS) == 1 and "gemini-y" not in out, out)
write("big2.txt", "строка\n" * 120_000)
git("add", "big2.txt")
git("commit", "-qm", "big2")
rc, out, last = rv("HEAD")
ok("18 too big: the limit fallback is asked", rc == 1 and not REQS and out.count("не отправлено") == 2
   and "gemini-y — нет ревью" in out, out)
chain(dict(GEM, engine="vertex", model="gemini-x"), dict(LFB, engine="vertex"))
rc, out, last = rv("HEAD", env=VENV)
ok("18 vertex too big: the limit fallback is asked", rc == 1 and out.count("не отправлено") == 2, out)
chain(GEM)

# 19. auto.exclude: generated text goes by name and size only; code, #! scripts and force2/min1 paths are always sent
MODE.update(status=200, body=answer("Замечаний нет"))
write("gen/out.txt", "СГЕН-МАРКЕР\n" * 50)
write("gen/x.py", "КОД-МАРКЕР = 1\n")
write("gen/run", "#!/bin/sh\necho ШЕБАНГ-МАРКЕР\n")
write("gen/CLAUDE.md", "ИНСТРУКЦИЯ-МАРКЕР\n")
write("a.py", "def f(x):\n    return x + 19\n")
git("add", ".")
git("commit", "-qm", "gen")
chain(GEM, auto={"exclude": ["gen"]})
rc, out, last = rv("HEAD")
s = sent()
ok("19 exclude: generated text not sent, named with the size",
   rc == 0 and "СГЕН-МАРКЕР" not in s and re.search(r"- gen/out\.txt — \d+ КБ", s) and "не показаны" in s
   and "не отправлены по auto.exclude (1): gen/out.txt" in out, out)
ok("19 exclude: code, a #! script and a min1 path are still sent",
   "КОД-МАРКЕР" in s and "ШЕБАНГ-МАРКЕР" in s and "ИНСТРУКЦИЯ-МАРКЕР" in s and "return x + 19" in s, out)
write("gen/out.txt", "СГЕН-МАРКЕР-2\n")
git("commit", "-qam", "only generated")
rc, out, last = rv("HEAD")
ok("19 exclude: only generated changed — the list is sent, a review", rc == 0 and len(REQS) == 1
   and "СГЕН-МАРКЕР-2" not in sent() and "- gen/out.txt" in sent(), out)
chain(GEM)
write("web/app.min.js", "МИН-МАРКЕР\n")
git("add", ".")
git("commit", "-qm", "min")
rc, out, last = rv("HEAD")
ok("19 built-in exclude: a minified bundle by name only", rc == 0 and "МИН-МАРКЕР" not in sent()
   and "- web/app.min.js" in sent(), out)
write(".revolver.json", json.dumps({"auto": {"exclude": ["gen"]}}))
write("gen/out.txt", "СГЕН-МАРКЕР-3\n")
git("add", ".")
git("commit", "-qm", "untrusted exclude")
rc, out, last = rv("HEAD")
ok("19 an untrusted .revolver.json does not exclude", rc == 0 and "СГЕН-МАРКЕР-3" in sent(), out)
write(".revolver.json", json.dumps({"auto": {"exclude": ["gen", "*.py"]}}))
git("commit", "-qam", "exclude code too")
t = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "tty_run.py"), "y", REVO, "trust"], cwd=REPO,
                   env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
write("gen/out.txt", "СГЕН-МАРКЕР-4\n")
write("a.py", "def f(x):\n    return x + 194\n")
git("commit", "-qam", "trusted exclude")
rc, out, last = rv("HEAD")
ok("19 a trusted .revolver.json excludes, but never code",
   t.returncode == 0 and rc == 0 and "СГЕН-МАРКЕР-4" not in sent() and "- gen/out.txt" in sent()
   and "return x + 194" in sent(), t.stdout.decode("utf-8", "replace") + out)
write(".revolver.json", json.dumps({"auto": {"exclude": ["gen", "*.py", "x"]}}))
write("gen/out.txt", "СГЕН-МАРКЕР-5\n")
git("commit", "-qam", "edited .revolver.json")
rc, out, last = rv("HEAD")
ok("19 an edited .revolver.json loses trust: no exclusion", rc == 0 and "СГЕН-МАРКЕР-5" in sent(), out)
os.symlink("a.py", os.path.join(REPO, "gen", "link.txt"))
write("gen/big.txt", "y" * 700_000)
chain(GEM, auto={"exclude": ["gen"]})
rc, out, last = rv()
chain(GEM)
ok("19 uncommitted: a symlink is not called deleted, a big file is over the limit",
   "- gen/link.txt — не обычный файл" in sent() and "- gen/big.txt — больше 600 КБ" in sent()
   and "СГЕН-МАРКЕР" not in sent(), out)
os.remove(os.path.join(REPO, "gen", "link.txt"))
os.remove(os.path.join(REPO, "gen", "big.txt"))
git("rm", "-q", ".revolver.json")
git("commit", "-qm", "drop .revolver.json")

# 20. revo --auto: a log and a big non-code text file are hinted as generated; the level does not change
write("logs/run.out", "строка лога\n" * 10)
write("data/dump.txt", "x\n" * 3500)
write("b.py", "y = 1\n" * 3500)
git("add", ".")
git("commit", "-qm", "generated-looking")
rc, out, last = rv("--auto", "--json")
d = json.loads(out[out.index("{"):]) if "{" in out else {}
g = sorted(x["path"] for x in (d.get("auto") or {}).get("generated", []))
ok("20 --auto: generated-looking files hinted, code is not",
   g == ["data/dump.txt", "logs/run.out"] and "похоже на сгенерированное: data/dump.txt (+3500)" in out, out)

# 21. tokens in the --auto journal (after 20: a clean range without the .env commit)
USAGE = {"promptTokenCount": 1200, "candidatesTokenCount": 30, "thoughtsTokenCount": 400, "totalTokenCount": 1630}
write("c.py", "z = 1\n")
git("add", "c.py")
git("commit", "-qm", "tokens")
MODE.update(status=200, body={**answer("Посмотрел, всё хорошо."), "usageMetadata": USAGE}, seq=[])
rc, out, last = rv("--auto", "--min", "2")
jl = glob.glob(os.path.join(W, "st", "revolver", "repos", "*", "journal.jsonl"))
rec = json.loads(open(jl[0]).read().strip().splitlines()[-1]) if jl else {}
b0 = (rec.get("blocks") or [{}])[0]
ok("2d a billed answer without the review format: its tokens are in the journal",
   rc == 1 and b0.get("outcome") == "fail" and b0.get("http_attempts") == [200]
   and b0.get("tokens") == {"prompt": 1200, "candidates": 30, "thoughts": 400, "total": 1630}, out + json.dumps(rec))


print(f"total: {PASS} ok, {FAIL} fail (test directory: {W})")
sys.exit(1 if FAIL else 0)
