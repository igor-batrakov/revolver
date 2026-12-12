#!/usr/bin/env python3
"""revo models / engines against stubs: a stub `codex app-server` (model/list), a stub gcloud and a local HTTP server
for the Vertex catalog, countTokens and the Gemini API model list. What is asked, what is kept, where the token and
the key go, the saved file, offline engines. No network."""
import atexit
import http.server
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = tempfile.mkdtemp(prefix="revo-models.")
atexit.register(shutil.rmtree, W, True)
# agy is listed on a copy with it allowed, whatever the kill switch says in the source; scenario 13 checks a blocked
# copy too (tests/tree_copy.sh)
ROOT, BLOCKED_ROOT = os.path.join(W, "src"), os.path.join(W, "blocked")
for dst, val in ((ROOT, "False"), (BLOCKED_ROOT, "True")):
    subprocess.run(["bash", os.path.join(SRC, "tests", "tree_copy.sh"), SRC, dst, val], check=True)
REVO = os.path.join(ROOT, "revo")

REQS = []
MODE = {"catalog": 200, "served": {"gemini-4-argon", "gemini-3.8-flash"}}
CATALOG = {"publisherModels": [{"name": "publishers/google/models/" + n} for n in
                               ("gemini-4-argon", "gemini-3.8-flash", "gemini-2.5-pro", "gemini-3.8-flash-tts",
                                "gemini-embedding-2", "imagen-5")]}
GEMINI_LIST = {"models": [
    {"name": "models/gemini-4-argon", "supportedGenerationMethods": ["generateContent", "countTokens"]},
    {"name": "models/gemini-embedding-2", "supportedGenerationMethods": ["embedContent"]},
    {"name": "models/gemini-3.8-flash-tts", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.7-flash", "supportedGenerationMethods": ["generateContent"]}]}


class H(http.server.BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _rec(self):
        REQS.append({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"),
                     "key": self.headers.get("x-goog-api-key"), "uproj": self.headers.get("x-goog-user-project")})

    def do_GET(self):
        self._rec()
        if self.path.startswith("/v1beta1/publishers/google/models"):
            return self._send(MODE["catalog"], CATALOG if MODE["catalog"] == 200 else {"error": {"message": "x"}})
        if self.path.startswith("/models"):
            if MODE.get("truncate"):
                # Content-Length promises more than is sent: the client gets IncompleteRead
                self.send_response(200)
                self.send_header("Content-Length", "1000")
                self.end_headers()
                self.wfile.write(b'{"models": [')
                return
            return self._send(200, GEMINI_LIST)
        self._send(404, {})

    def do_POST(self):
        self._rec()
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n)
        model = self.path.rsplit("/", 1)[-1].split(":")[0]
        if self.path.endswith(":countTokens") and json.loads(body).get("contents"):
            return self._send(200 if model in MODE["served"] else 404, {"totalTokens": 1})
        self._send(400, {})

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}"

STUB = os.path.join(W, "stub")
os.makedirs(STUB)
with open(os.path.join(STUB, "gcloud"), "w") as f:
    f.write('#!/bin/sh\ncase "$*" in\n'
            '  "auth print-access-token") echo ya29.test-token;;\n'
            '  "config get-value project") echo p-test-123;;\n'
            '  "projects list --filter=lifecycleState:ACTIVE --format=json(projectId,name)") '
            '[ -n "$GCLOUD_PROJECTS_FAIL" ] && exit 1; echo \'[{"projectId": '
            '"p-test-123", "name": "Test"}, {"projectId": "Bad/Id", "name": "x"}]\';;\n'
            '  *) exit 2;;\nesac\n')
# stub agy: `agy models` lists names with the effort as a suffix, one orchestrator without it and one effort revo does
# not know; every call is logged (only `models` may be asked)
AGY_LOG = os.path.join(W, "agy.log")
with open(os.path.join(STUB, "agy"), "w") as f:
    f.write(f"""#!/bin/sh
echo "$*" >> {shlex.quote(AGY_LOG)}
[ "$*" = models ] || exit 2
echo "Fetching available models..."
# junk: only names revo drops (13)
if [ "$STUB_AGY_MODE" = junk ]; then printf 'bad/name\\tX\\n\\tEmpty\\n'; exit 0; fi
printf 'gemini-4-neon-high\\tGemini 4 Neon (High)\\ngemini-4-neon-low\\tGemini 4 Neon (Low)\\n'
printf 'gemini-4-neon-max\\tGemini 4 Neon (Max)\\ngemini-pro-orchestrator\\tOrchestrator\\n'
printf 'claude-opus-5-5-medium\\tClaude Opus 5.5 (Medium)\\n'
""")
os.chmod(os.path.join(STUB, "agy"), 0o755)
# stub codex app-server: answers model/list (one hidden model, one effort revo does not know); logs every request
with open(os.path.join(STUB, "codex"), "w") as f:
    f.write(f"""#!{sys.executable}
import json, os, sys
log = open(os.environ["CODEX_STUB_LOG"], "a")
for line in sys.stdin:
    m = json.loads(line)
    log.write(json.dumps(m) + "\\n"); log.flush()
    if m.get("method") == "model/list":
        eff = lambda *e: [{{"reasoningEffort": x}} for x in e]
        data = [{{"id": "gpt-6.1-sol", "model": "gpt-6.1-sol", "hidden": False,
                  "supportedReasoningEfforts": eff("low", "high", "ultra")}},
                {{"id": "gpt-7-nova", "model": "gpt-7-nova", "hidden": False,
                  "supportedReasoningEfforts": eff("medium")}},
                {{"id": "gpt-8-ultra", "model": "gpt-8-ultra", "hidden": False,
                  "supportedReasoningEfforts": eff("ultra")}},
                {{"id": "gpt-8-plain", "model": "gpt-8-plain", "hidden": False}},
                {{"id": "gpt-8-junk", "model": "gpt-8-junk", "hidden": False,
                  "supportedReasoningEfforts": [{{}}, {{"reasoningEffort": None}}, {{"reasoningEffort": ""}}]}},
                {{"id": "secret-hidden", "model": "secret-hidden", "hidden": True, "supportedReasoningEfforts": []}},
                {{"id": "bad", "model": "bad name/../x", "hidden": False, "supportedReasoningEfforts": []}}]
        print(json.dumps({{"id": m["id"], "result": {{"data": data, "nextCursor": None}}}}), flush=True)
""")
for n in ("gcloud", "codex"):
    os.chmod(os.path.join(STUB, n), 0o755)

ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_", "AGY_", "REVO_", "GEMINI_"))}
ENV.update(HOME=os.path.join(W, "home"), XDG_CONFIG_HOME=os.path.join(W, "cfg"), XDG_STATE_HOME=os.path.join(W, "st"),
           REVO_LANG="ru", PATH=STUB + os.pathsep + os.environ["PATH"], REVO_VERTEX_TEST_URL=URL,
           REVO_GEMINI_TEST_URL=URL, GEMINI_API_KEY="test-key-123", CODEX_STUB_LOG=os.path.join(W, "codex.log"))
os.makedirs(os.path.join(W, "cfg", "revolver"))
os.makedirs(ENV["HOME"])
SAVED = os.path.join(W, "st", "revolver", "models.json")

PASS = FAIL = 0


def ok(name, cond, out=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"ok   {name}")
    else:
        FAIL += 1
        print(f"FAIL {name}")
        for line in out.splitlines()[-8:]:
            print(f"     | {line}")


def revo(*args, env=None):
    p = subprocess.run([REVO, *args], capture_output=True, text=True, env=env or ENV, cwd="/")
    return p.returncode, p.stdout, p.stderr


def js(out):
    try:
        return json.loads(out)
    except ValueError:
        return {}


# 1. refresh: every engine asked, the lists filtered
rc, out, errs = revo("models", "--refresh", "--json")
d = js(out).get("engines", {})
ok("1 models --refresh --json: exit 0, codex/agy/gemini/vertex refreshed, claude not listed",
   rc == 0 and {k: v["status"] for k, v in d.items()} == {"codex": "refreshed", "agy": "refreshed",
                                                         "gemini": "refreshed", "vertex": "refreshed"}, out + errs)
ok("1 agy: only `agy models` is run", open(AGY_LOG).read() == "models\n", open(AGY_LOG).read())
sa = {x["id"]: x["efforts"] for x in js(open(SAVED).read()).get("agy", {}).get("models", [])}
ok("1 agy: grouped by the name without the effort suffix, unknown efforts dropped, no suffix — efforts []",
   sa == {"gemini-4-neon": ["low", "high"], "gemini-pro-orchestrator": [], "claude-opus-5-5": ["medium"]}, sa)
ok("1 codex: hidden and bad names dropped, built-in and new kept",
   d.get("codex", {}).get("models") == ["gpt-6.1-sol", "gpt-7-nova", "gpt-8-ultra", "gpt-8-plain", "gpt-8-junk"]
   and d.get("codex", {}).get("discovered") == ["gpt-7-nova", "gpt-8-plain", "gpt-8-junk"], out)
log = open(ENV["CODEX_STUB_LOG"]).read()
ok("1 codex: only initialize, initialized and model/list (without hidden) are sent",
   [json.loads(x).get("method") for x in log.splitlines()] == ["initialize", "initialized", "model/list"]
   and '"includeHidden": false' in log, log)
ok("1 vertex: text models of the catalog that countTokens serves",
   d.get("vertex", {}).get("models") == ["gemini-4-argon", "gemini-3.8-flash"], out)
vx = [r for r in REQS if r["path"].startswith(("/v1beta1", "/projects"))]
ok("1 vertex: countTokens only for text models, no generateContent, bearer token and user project",
   sorted(r["path"].split("/")[-1] for r in vx if r["method"] == "POST")
   == ["gemini-2.5-pro:countTokens", "gemini-3.8-flash:countTokens", "gemini-4-argon:countTokens"]
   and all(r["auth"] == "Bearer ya29.test-token" and r["uproj"] == "p-test-123" and r["key"] is None for r in vx)
   and all(r["path"].startswith("/projects/p-test-123/locations/global/") for r in vx if r["method"] == "POST"),
   json.dumps(vx))
gm = [r for r in REQS if r["path"].startswith("/models")]
ok("1 gemini: GET /models, the key only in the header, generateContent text models only",
   len(gm) == 1 and gm[0]["key"] == "test-key-123" and "test-key" not in gm[0]["path"] and gm[0]["auth"] is None
   and d.get("gemini", {}).get("models") == ["gemini-4-argon", "gemini-3.7-flash"], out)
ok("1 neither the token nor the key is printed or saved",
   all("ya29" not in s and "test-key" not in s for s in (out, errs, open(SAVED).read())), out)
saved = js(open(SAVED).read())
ok("1 saved efforts: only those revo allows for the engine",
   saved.get("codex", {}).get("models", [{}])[0].get("efforts") == ["low", "high"], json.dumps(saved))
se = {x["id"]: x.get("efforts", "missing") for x in saved.get("codex", {}).get("models", [])}
ok("1 saved efforts: [] when the provider named only unknown efforts, null when it named none (or junk)",
   se.get("gpt-8-ultra") == [] and se.get("gpt-8-plain") is None and se.get("gpt-8-junk") is None, json.dumps(se))

# 2. engines: merged from the file, offline
n = len(REQS)
rc, out, errs = revo("engines", "--json")
e = {x["name"]: x for x in js(out).get("engines", [])}
ok("2 engines --json: vendor names for a GUI",
   rc == 0 and {k: v["vendor"] for k, v in e.items()} == {"codex": "Codex", "agy": "Gemini", "claude": "Claude Code",
                                                         "gemini": "Gemini", "vertex": "Gemini"}, out + errs)
c = e.get("codex", {})
ok("2 engines --json: built-in models first, discovered after, their efforts and fetch time",
   c.get("models", [])[:2] == ["default", "gpt-6.1-sol"]
   and c.get("models", [])[2:] == ["gpt-7-nova", "gpt-8-plain", "gpt-8-junk"]
   and c.get("discovered") == ["gpt-7-nova", "gpt-8-plain", "gpt-8-junk"] and c.get("unusable") == ["gpt-8-ultra"]
   and "gpt-8-plain" not in c.get("model_efforts", {}) and c.get("model_efforts", {}).get("gpt-7-nova") == ["medium"]
   and isinstance(c.get("models_fetched_at"), int) and e.get("claude", {}).get("models_fetched_at") is None, out)
ok("2 engines --json: no request, the stub codex not started",
   len(REQS) == n and open(ENV["CODEX_STUB_LOG"]).read() == log, out)

# 3. a young list is not fetched again
rc, out, errs = revo("models", "--json")
ok("3 models without --refresh: lists younger than a day stay, no request",
   rc == 0 and all(v["status"] == "fresh" for v in js(out).get("engines", {}).values()) and len(REQS) == n, out)

# 4. a failed refresh keeps the saved list and says why (status only, no answer text)
MODE["catalog"] = 403
rc, out, errs = revo("models", "--refresh", "--json")
v = js(out).get("engines", {}).get("vertex", {})
ok("4 vertex HTTP 403: failed with http_403, the saved list kept, exit 0",
   rc == 0 and v.get("status") == "failed" and v.get("error", {}).get("code") == "http_403"
   and v.get("models") == ["gemini-4-argon", "gemini-3.8-flash"], out)
MODE["catalog"] = 200
MODE["truncate"] = True
rc, out, errs = revo("models", "--refresh", "--json")
d = js(out).get("engines", {})
ok("4 a cut-off answer: that engine failed (network), the others still refreshed",
   rc == 0 and d.get("gemini", {}).get("status") == "failed" and d.get("gemini", {}).get("error", {}).get("code")
   == "network" and d.get("vertex", {}).get("status") == "refreshed" and d.get("codex", {}).get("status")
   == "refreshed", out + errs)
MODE["truncate"] = False

# 5. not ready: skipped without a request
n = len(REQS)
env = {k: v for k, v in ENV.items() if k != "GEMINI_API_KEY"}
# the macOS keychain does not follow HOME: a stub security (no such item) keeps a real key of this machine out
nokc = os.path.join(W, "nokeychain")
os.makedirs(nokc, exist_ok=True)
with open(os.path.join(nokc, "security"), "w") as f:
    f.write("#!/bin/sh\nexit 44\n")
os.chmod(os.path.join(nokc, "security"), 0o755)
rc, out, errs = revo("models", "--refresh", "--json", env=dict(env, PATH=nokc + ":/usr/bin:/bin"))
d = js(out).get("engines", {})
ok("5 no codex/gcloud in PATH, no gemini key: skipped, not_ready, no request to the stubs",
   rc == 0 and d.get("codex", {}).get("status") == "skipped" and d.get("vertex", {}).get("status") == "skipped"
   and d.get("gemini", {}).get("status") == "skipped"
   and d.get("codex", {}).get("error", {}).get("code") == "not_ready"
   and not [r for r in REQS[n:] if r["path"].startswith(("/v1beta1", "/projects"))], out)

# 6. a broken saved file: engines still answers with the built-in lists
with open(SAVED, "w") as f:
    f.write("{broken")
rc, out, errs = revo("engines", "--json")
e = {x["name"]: x for x in js(out).get("engines", [])}
ok("6 a broken models.json: engines --json ok, nothing discovered",
   rc == 0 and e.get("codex", {}).get("discovered") == [] and "gpt-6.1-sol" in e.get("codex", {}).get("models", []),
   out + errs)
with open(SAVED, "w") as f:
    json.dump({"codex": {"fetched_at": 1, "models": 1},
               "vertex": {"fetched_at": 1, "models": [{"id": "gemini-x", "efforts": 5}, 7]}}, f)
rc, out, errs = revo("engines", "--json")
e = {x["name"]: x for x in js(out).get("engines", [])}
ok("6 models.json with wrong types: engines --json ok, bad parts dropped, the efforts from the engine's table",
   rc == 0 and e.get("codex", {}).get("discovered") == [] and e.get("vertex", {}).get("discovered") == ["gemini-x"]
   and e.get("vertex", {}).get("model_efforts", {}).get("gemini-x") == ["low", "medium", "high"], out + errs)
ok("6 an empty saved codex list: the built-in models stay, nothing is unavailable",
   e.get("codex", {}).get("models", [])[1:3] == ["gpt-6.1-sol", "gpt-6-astra"] and e.get("codex", {}).get("unavailable") == [],
   out)
rc, out, errs = revo("models", "--refresh", "--json")
ok("6 models --refresh rewrites such a file", rc == 0 and js(open(SAVED).read()).get("codex", {}).get("models", [None])[0]
   .get("id") == "gpt-6.1-sol", out + errs)

# 7. arguments
rc, out, errs = revo("models", "--bogus", "--json")
ok("7 models with an unknown argument: usage, exit 2", rc == 2 and js(out).get("error", {}).get("code") == "usage",
   out + errs)

# 8. text output
rc, out, errs = revo("models")
ok("8 models in text: one line per engine", rc == 0 and out.count("\n") == 4 and "codex:" in out, out + errs)

# 9. projects for the picker; the vertex block's pinned project is the one asked
rc, out, errs = revo("models", "--refresh", "--json")
ok("9 vertex: the gcloud projects saved for a picker, bad ids dropped",
   js(out).get("engines", {}).get("vertex", {}).get("projects") == [{"id": "p-test-123", "name": "Test"}], out)
rc, out, errs = revo("engines", "--json")
e = {x["name"]: x for x in js(out).get("engines", [])}
ok("9 engines --json: the same projects, offline", e.get("vertex", {}).get("projects") == [{"id": "p-test-123",
                                                                                         "name": "Test"}], out)
rc, out, errs = revo("models", "--refresh", "--json", env={**ENV, "GCLOUD_PROJECTS_FAIL": "1"})
ok("9 a failed gcloud projects list keeps the saved projects",
   rc == 0 and js(open(SAVED).read()).get("vertex", {}).get("projects") == [{"id": "p-test-123", "name": "Test"}],
   out + errs)
with open(os.path.join(W, "cfg", "revolver", "chain.json"), "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "sol", "engine": "codex", "model": "m", "effort": "high", "role": "required", "takes_over": "-"},
        {"id": "vx", "engine": "vertex", "model": "gemini-4-argon", "effort": "high", "takes_over": "limit",
         "project": "pinned-proj-9"}]}, f)
n = len(REQS)
rc, out, errs = revo("models", "--refresh", "--json")
vx = [r for r in REQS[n:] if r["path"].startswith("/projects")]
ok("9 the chain's vertex project is used for countTokens and x-goog-user-project",
   rc == 0 and vx and all(r["path"].startswith("/projects/pinned-proj-9/") and r["uproj"] == "pinned-proj-9"
                          for r in vx), json.dumps(vx))
with open(os.path.join(W, "cfg", "revolver", "chain.json"), "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "sol", "engine": "codex", "model": "m", "effort": "high", "role": "required", "takes_over": "-"},
        {"id": "off", "engine": "vertex", "model": "m", "effort": "high", "on": False, "project": "pinned-proj-9"},
        {"id": "vx", "engine": "vertex", "model": "m", "effort": "high", "takes_over": "limit"}]}, f)
n = len(REQS)
rc, out, errs = revo("models", "--refresh", "--json")
vx = [r for r in REQS[n:] if r["path"].startswith("/projects")]
ok("9 an enabled vertex block without a project wins over a disabled one with it: gcloud's project is asked",
   rc == 0 and vx and all(r["path"].startswith("/projects/p-test-123/") for r in vx), json.dumps(vx))

# 10. what the provider no longer serves; efforts per model on a write
CHAIN = os.path.join(W, "cfg", "revolver", "chain.json")
with open(CHAIN, "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "sol", "engine": "codex", "model": "gpt-6-astra", "effort": "high", "role": "required",
         "takes_over": "-"},
        {"id": "vx", "engine": "vertex", "model": "gemini-4-argon", "effort": "high", "role": "required",
         "takes_over": "-", "project": "pinned-proj-9"},
        {"id": "cl", "engine": "claude", "model": "fable", "effort": "max", "role": "fallback",
         "takes_over": "limit"}]}, f)
n = len(REQS)
rc, out, errs = revo("engines", "--json")
e = {x["name"]: x for x in js(out).get("engines", [])}
ok("10 engines: a built-in model the provider's list lacks is left out, the chain's one is unavailable",
   rc == 0 and "gpt-6-astra" not in e.get("codex", {}).get("models", [])
   and e.get("codex", {}).get("unavailable") == ["gpt-6-astra"] and e.get("vertex", {}).get("unavailable") == []
   and e.get("claude", {}).get("unavailable") == [] and "gemini-4-carbon" not in e.get("vertex", {}).get("models", []),
   out + errs)
ok("10 engines: vertex efforts from the table, xhigh in the engine's efforts",
   e.get("vertex", {}).get("model_efforts", {}).get("gemini-4-argon") == ["low", "medium", "high"]
   and "xhigh" in e.get("vertex", {}).get("efforts", []), out)
rc, out, errs = revo("doctor", "--json")
chk = {c["name"]: c for c in js(out).get("checks", [])}
ok("10 doctor: the enabled block with an unavailable model is a problem, offline",
   rc == 1 and chk.get("model:sol", {}).get("code") == "model_unavailable" and "model:vx" not in chk
   and len(REQS) == n, out + errs)
rc, out, errs = revo("ls")
ok("10 ls: the unavailable model is named", rc == 0 and "sol: модели gpt-6-astra нет в списке провайдера" in out,
   out + errs)
rc, out, errs = revo("set", "2", "effort=xhigh")
ok("10 set: xhigh for gemini-4-argon is refused, the config is not written",
   rc == 2 and "low/medium/high" in out + errs and json.load(open(CHAIN))["chain"][1]["effort"] == "high", out + errs)
saved = js(open(SAVED).read())
saved["vertex"]["models"] += [{"id": "gemini-4-hydrogen", "efforts": []}, {"id": "gemini-4-carbon", "efforts": []}]
with open(SAVED, "w") as f:
    json.dump(saved, f)
rc, out, errs = revo("set", "2", "model=gemini-4-hydrogen", "effort=xhigh")
ok("10 set: gemini-4-hydrogen takes xhigh",
   rc == 0 and json.load(open(CHAIN))["chain"][1]["effort"] == "xhigh", out + errs)
rc, out, errs = revo("set", "2", "model=gemini-4-carbon")
ok("10 set: a model change that keeps an effort the new model lacks is refused",
   rc == 2 and json.load(open(CHAIN))["chain"][1]["model"] == "gemini-4-hydrogen", out + errs)
saved = js(open(SAVED).read())
saved["codex"]["models"].append({"id": "gpt-6-astra", "efforts": ["low", "medium"]})
with open(SAVED, "w") as f:
    json.dump(saved, f)
rc, out, errs = revo("off", "1")
ok("10 off: an untouched block's effort is not checked again (high, now not in its list)",
   rc == 0 and json.load(open(CHAIN))["chain"][0]["on"] is False, out + errs)
rc, out, errs = revo("set", "1", "effort=max")
ok("10 set: codex efforts come from the provider's list", rc == 2 and "low/medium" in out + errs, out + errs)
saved = js(open(SAVED).read())
saved["codex"]["models"].append({"id": "gpt-noeff", "efforts": ["bogus"]})
with open(SAVED, "w") as f:
    json.dump(saved, f)
rc, out, errs = revo("engines", "--json")
c = {x["name"]: x for x in js(out).get("engines", [])}.get("codex", {})
ok("10 engines: a codex model with no allowed effort is not offered, it is in unusable",
   rc == 0 and "gpt-noeff" not in c.get("models", []) and "gpt-noeff" not in c.get("model_efforts", {})
   and "gpt-noeff" in c.get("unusable", []) and all(c.get("model_efforts", {}).values()), out + errs)
saved = js(open(SAVED).read())
saved["codex"]["models"] += [{"id": "gpt-nodata"}, {"id": "gpt-badeff", "efforts": "high"}, {"id": "gpt-empty", "efforts": []}]
with open(SAVED, "w") as f:
    json.dump(saved, f)
rc, out, errs = revo("engines", "--json")
c = {x["name"]: x for x in js(out).get("engines", [])}.get("codex", {})
ok("10 engines: a codex record without an effort list is no data (offered); a saved [] is unusable",
   rc == 0 and {"gpt-nodata", "gpt-badeff"} <= set(c.get("models", [])) and "gpt-empty" not in c.get("models", [])
   and {"gpt-noeff", "gpt-empty"} <= set(c.get("unusable", []))
   and not {"gpt-nodata", "gpt-badeff"} & set(c.get("unusable", [])), out + errs)
rc, out, errs = revo("set", "1", "model=gpt-noeff", "effort=high")
ok("10 set: a codex model with no allowed effort is refused, not given default_efforts",
   rc == 2 and "нет уровней effort" in out + errs and json.load(open(CHAIN))["chain"][0]["model"] != "gpt-noeff", out + errs)
rc, out, errs = revo("set", "1", "model=gpt-typed-7", "effort=high")
ok("10 set: a typed codex model with no data takes default_efforts", rc == 0, out + errs)

# 11. review findings: `default` is the model sent for it; a typed model; the vertex project; a broken time
rc, out, errs = revo("add", "vertex", "default", "xhigh")
ok("11 add vertex default xhigh: refused, default is gemini-3.8-flash (low..high)",
   rc == 2 and "low/medium/high" in out + errs and len(json.load(open(CHAIN))["chain"]) == 3, out + errs)
rc, out, errs = revo("engines", "--json")
e = {x["name"]: x for x in js(out).get("engines", [])}
ok("11 engines: default in vertex model_efforts, default_efforts for a typed model",
   e.get("vertex", {}).get("model_efforts", {}).get("default") == ["low", "medium", "high"]
   and e.get("vertex", {}).get("default_efforts") == ["low", "medium", "high"]
   and e.get("codex", {}).get("default_efforts") == e.get("codex", {}).get("efforts"), out + errs)
with open(CHAIN, "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "vp", "engine": "vertex", "model": "gemini-gone", "effort": "high", "role": "required",
         "takes_over": "-", "project": "other-proj-1"},
        {"id": "vn", "engine": "vertex", "model": "gemini-gone2", "effort": "high", "role": "required",
         "takes_over": "-"},
        {"id": "vg", "engine": "vertex", "model": "gemini-gone3", "effort": "high", "role": "required",
         "takes_over": "-", "project": "p-test-123"}]}, f)
rc, out, errs = revo("engines", "--json")
e = {x["name"]: x for x in js(out).get("engines", [])}
ok("11 unavailable: only a block whose own project is the one the vertex list was fetched for (gcloud's here)",
   e.get("vertex", {}).get("unavailable") == ["gemini-gone3"] and js(open(SAVED).read())["vertex"]["project"]
   == "p-test-123", out + errs)
with open(CHAIN, "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "vn", "engine": "vertex", "model": "gemini-gone2", "effort": "high", "role": "required",
         "takes_over": "-"}]}, f)
rc, out, errs = revo("models", "--json")
ok("11 models: same resolved project (gcloud's) — the young list is fresh",
   js(out).get("engines", {}).get("vertex", {}).get("status") == "fresh", out + errs)
rc, out, errs = revo("models", "--json", env={**ENV, "REVO_VERTEX_PROJECT": "env-proj-77"})
ok("11 models: REVO_VERTEX_PROJECT changed the resolved project — fetched again for it",
   js(out).get("engines", {}).get("vertex", {}).get("status") == "refreshed"
   and js(open(SAVED).read())["vertex"]["project"] == "env-proj-77", out + errs)
with open(CHAIN, "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "vp", "engine": "vertex", "model": "gemini-gone", "effort": "high", "role": "required",
         "takes_over": "-", "project": "other-proj-1"}]}, f)
rc, out, errs = revo("set", "1", "model=gemini-4-hydrogen-x", "effort=xhigh")
ok("11 a typed model of a known family: efforts as engines shows them (default_efforts), xhigh refused",
   rc == 2 and "low/medium/high" in out + errs, out + errs)
n = len(REQS)
rc, out, errs = revo("models", "--json")
vx = [r for r in REQS[n:] if r["path"].startswith("/projects")]
ok("11 models without --refresh: a young list fetched for another block project is fetched again",
   rc == 0 and js(out).get("engines", {}).get("vertex", {}).get("status") == "refreshed"
   and js(out).get("engines", {}).get("codex", {}).get("status") == "fresh"
   and vx and all(r["path"].startswith("/projects/other-proj-1/") for r in vx), out + errs)
saved = js(open(SAVED).read())
saved["codex"]["fetched_at"] = 10 ** 15
with open(SAVED, "w") as f:
    json.dump(saved, f)
rc, out, errs = revo("doctor", "--json")
ok("11 a broken fetched_at: the record is dropped, doctor answers", js(out).get("ok") is True, out + errs)

# 12. a list lacking a chain model is fetched again after an hour; a model reviewed with is not "new"
rc, out, errs = revo("models", "--refresh", "--json")
with open(CHAIN, "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "sol", "engine": "codex", "model": "gpt-missing", "effort": "high", "role": "required",
         "takes_over": "-"}]}, f)
rc, out, errs = revo("models", "--json")
ok("12 a young list lacking the chain's model: fresh (younger than an hour)",
   rc == 0 and js(out).get("engines", {}).get("codex", {}).get("status") == "fresh", out + errs)


def age_codex(sec):
    s = js(open(SAVED).read())
    s["codex"]["fetched_at"] -= sec
    with open(SAVED, "w") as f:
        json.dump(s, f)


age_codex(2 * 3600)
rc, out, errs = revo("models", "--json")
ok("12 a list older than an hour lacking the chain's model: fetched again",
   rc == 0 and js(out).get("engines", {}).get("codex", {}).get("status") == "refreshed", out + errs)
with open(CHAIN, "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "sol", "engine": "codex", "model": "gpt-7-nova", "effort": "medium", "role": "required",
         "takes_over": "-"},
        {"id": "off", "engine": "codex", "model": "gpt-missing", "effort": "high", "on": False}]}, f)
age_codex(2 * 3600)
rc, out, errs = revo("models", "--json")
ok("12 only enabled blocks count: a disabled block's missing model does not fetch",
   rc == 0 and js(out).get("engines", {}).get("codex", {}).get("status") == "fresh", out + errs)
REVIEWED = os.path.join(W, "st", "revolver", "reviewed.json")
with open(REVIEWED, "w") as f:
    json.dump({"codex": ["gpt-7-nova", "bad name/x", 5], "nosuch": ["m"]}, f)
rc, out, errs = revo("engines", "--json")
c = {x["name"]: x for x in js(out).get("engines", [])}.get("codex", {})
ok("12 a model a review passed with: still offered, no longer discovered",
   rc == 0 and "gpt-7-nova" in c.get("models", []) and "gpt-7-nova" not in c.get("discovered", [])
   and "gpt-8-plain" in c.get("discovered", []) and c.get("model_efforts", {}).get("gpt-7-nova") == ["medium"],
   out + errs)
rc, out, errs = revo("models", "--json")
ok("12 models --json: discovered without the reviewed model",
   "gpt-7-nova" not in js(out).get("engines", {}).get("codex", {}).get("discovered", ["gpt-7-nova"]), out + errs)
with open(REVIEWED, "w") as f:
    f.write("{broken")
rc, out, errs = revo("engines", "--json")
c = {x["name"]: x for x in js(out).get("engines", [])}.get("codex", {})
ok("12 a broken reviewed.json: engines ok, the model is new again",
   rc == 0 and "gpt-7-nova" in c.get("discovered", []), out + errs)
with open(REVIEWED, "w") as f:
    f.write("[" * 100000)
rc, out, errs = revo("engines", "--json")
ok("12 a too deeply nested reviewed.json: engines ok", rc == 0 and js(out).get("ok") is True, out + errs)
s = js(open(SAVED).read())
s["codex"].update(models=[], fetched_at=s["codex"]["fetched_at"] - 2 * 3600)
with open(SAVED, "w") as f:
    json.dump(s, f)
rc, out, errs = revo("models", "--json")
ok("12 an empty saved list older than an hour, the chain has a model: fetched again",
   rc == 0 and js(out).get("engines", {}).get("codex", {}).get("status") == "refreshed", out + errs)
with open(CHAIN, "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "vx", "engine": "vertex", "model": "gemini-4-argon", "effort": "high", "role": "required",
         "takes_over": "-", "project": "pinned-proj-9"},
        {"id": "vy", "engine": "vertex", "model": "gemini-elsewhere", "effort": "high", "role": "required",
         "takes_over": "-", "project": "other-proj-1"}]}, f)
rc, out, errs = revo("models", "--refresh", "--json")
s = js(open(SAVED).read())
s["vertex"]["fetched_at"] -= 2 * 3600
with open(SAVED, "w") as f:
    json.dump(s, f)
rc, out, errs = revo("models", "--json")
ok("12 vertex: a model of another project's block does not fetch the first project's list again",
   rc == 0 and js(out).get("engines", {}).get("vertex", {}).get("status") == "fresh", out + errs)
with open(CHAIN, "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "vx", "engine": "vertex", "model": "gemini-4-argon", "effort": "high", "role": "required",
         "takes_over": "-", "project": "p-test-123"},
        {"id": "vy", "engine": "vertex", "model": "gemini-elsewhere", "effort": "high", "role": "required",
         "takes_over": "-"}]}, f)
rc, out, errs = revo("models", "--refresh", "--json")
s = js(open(SAVED).read())
s["vertex"]["fetched_at"] -= 2 * 3600
with open(SAVED, "w") as f:
    json.dump(s, f)
rc, out, errs = revo("models", "--json")
ok("12 vertex: a block without a project resolving to the fetched one (gcloud's) counts: fetched again",
   rc == 0 and js(out).get("engines", {}).get("vertex", {}).get("status") == "refreshed", out + errs)

# 13. agy: a chain model with the effort suffix is matched by its name in the list; a list of junk names fails and
# keeps the saved one; a blocked agy is not asked at all
rc, out, errs = revo("models", "--refresh", "--json")
with open(CHAIN, "w") as f:
    json.dump({"version": 1, "chain": [
        {"id": "sol", "engine": "codex", "model": "gpt-6.1-sol", "effort": "high", "role": "required", "takes_over": "-"},
        {"id": "g1", "engine": "agy", "model": "gemini-4-neon-high", "effort": "high", "role": "fallback",
         "takes_over": "limit"},
        {"id": "g2", "engine": "agy", "model": "gemini-4-ghost", "effort": "high", "role": "fallback",
         "takes_over": "limit"},
        {"id": "g3", "engine": "agy", "model": "gemini-4-neon-medium", "effort": "high", "role": "fallback",
         "takes_over": "limit"}]}, f)
rc, out, errs = revo("engines", "--json")
e = {x["name"]: x for x in js(out).get("engines", [])}
ok("13 agy: gemini-4-neon-high is in the list as gemini-4-neon with high; an unknown model and an effort the list "
   "lacks (neon-medium) are unavailable",
   rc == 0 and e.get("agy", {}).get("unavailable") == ["gemini-4-ghost", "gemini-4-neon-medium"], out + errs)
before = js(open(SAVED).read()).get("agy")
rc, out, errs = revo("models", "--refresh", "--json", env=dict(ENV, STUB_AGY_MODE="junk"))
ag = js(out).get("engines", {}).get("agy", {})
ok("13 agy: only junk names — failed (bad_answer), the saved list stays",
   rc == 0 and ag.get("status") == "failed" and ag.get("error", {}).get("code") == "bad_answer"
   and js(open(SAVED).read()).get("agy") == before and before, out + errs)
calls = open(AGY_LOG).read()
p = subprocess.run([os.path.join(BLOCKED_ROOT, "revo"), "models", "--refresh", "--json"], capture_output=True,
                   text=True, cwd="/", env=ENV)
ok("13 agy blocked: not listed, agy models not run",
   p.returncode == 0 and "agy" not in js(p.stdout).get("engines", {}) and open(AGY_LOG).read() == calls,
   p.stdout + p.stderr)

print(f"total: {PASS} ok, {FAIL} fail (test directory: {W})")
sys.exit(1 if FAIL else 0)
