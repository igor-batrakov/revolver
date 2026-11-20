"""Gemini through Vertex AI (Google Cloud), authorised by the user's gcloud login — no API key.

For accounts whose organisation policy forbids API keys, and for paying with Google Cloud credits (the Gemini API in
AI Studio has its own prepay balance). The review itself — context, secrets, size limit, answer check — is the
gemini engine's (gemini.review); only the URL and the auth header differ.

Auth: `gcloud auth print-access-token` (the active gcloud account), a short-lived token, never printed. Project: the
block's `project` field, otherwise REVO_VERTEX_PROJECT, otherwise `gcloud config get-value project`; it is sent as
x-goog-user-project (billing and quota). The block field pins billing to one project whatever gcloud is switched to
and wherever revo runs from (a GUI does not see the shell profile's variables). The host is fixed: only the project and model go into the URL, both checked against a strict pattern.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from ..i18n import tr
from ..target import Target
from . import gemini
from .base import DiscoverError, Result

NAME = "vertex"
DISPLAY = "Gemini Vertex"
VENDOR = "Gemini"
EFFORTS = gemini.EFFORTS
HARD = True
# Models that answered generateContent at location "global" with every thinkingLevel in gemini.BASE_EFFORTS.
# The 2.5 and 1.5 lines are not served there (404). For the drop-down only: any other name is allowed.
MODELS = ("gemini-4-argon", "gemini-4-carbon", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.7-flash",
          "gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite",
          "gemini-3.1-pro-preview", "gemini-3-flash-preview")

API = "https://aiplatform.googleapis.com/v1"
TEST_URL_ENV = "REVO_VERTEX_TEST_URL"   # tests only, honoured for http://127.0.0.1: alone
PROJECT_ENV = "REVO_VERTEX_PROJECT"
LOCATION = "global"
READY_CHECK = "auth"   # revo doctor row: auth:vertex (gcloud), not key:
PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,61}[a-z0-9]$")
BLOCK_OPTIONS = ("project",)   # extra block fields this engine takes (revo engines --json)
NO_PROJECT = (f"нет проекта Google Cloud: revo set N project=<id>, {PROJECT_ENV} или gcloud config set project <id>",
              f"no Google Cloud project: revo set N project=<id>, {PROJECT_ENV} or gcloud config set project <id>")


def model_name(block) -> str:
    return gemini.model_name(block)


def model_efforts(name: str) -> list[str]:
    return gemini.model_efforts(name)


def base_url() -> str:
    return gemini.local_test_url(TEST_URL_ENV) or API


def _gcloud(*args: str) -> tuple[int, str]:
    try:
        p = subprocess.run(["gcloud", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""
    return p.returncode, p.stdout.decode("utf-8", "replace").strip()


def project(pinned: str | None = None) -> str | None:
    """The block's project if it has one, else REVO_VERTEX_PROJECT, else gcloud's. Checked against PROJECT_RE: the
    value goes into the request URL."""
    p = (pinned or "").strip() or os.environ.get(PROJECT_ENV, "").strip()
    if not p:
        rc, out = _gcloud("config", "get-value", "project")
        p = out.splitlines()[-1].strip() if rc == 0 and out else ""
    return p if PROJECT_RE.match(p) else None


def url(block, proj: str) -> str:
    return (f"{base_url()}/projects/{proj}/locations/{LOCATION}/publishers/google/models/"
            f"{model_name(block)}:generateContent")


def argv(block, target: Target) -> list[str]:
    """For revo dry: the request (no token). The project is not looked up here: dry runs no engine CLI."""
    return ["POST", url(block, getattr(block, "project", None) or os.environ.get(PROJECT_ENV, "")
                        or "<gcloud project>")]


def ready() -> tuple[bool, str]:
    """For revo doctor / engines: gcloud in PATH (not run: no network, no engine CLI in these commands)."""
    path = shutil.which("gcloud")
    return (True, f"gcloud: {path}") if path else (False, tr("gcloud не найден в PATH", "gcloud not found in PATH"))


def run(block, target: Target, ctx) -> Result:
    proj = project(getattr(block, "project", None))
    if not proj:
        return gemini._fail(block, ctx, 2, tr(*NO_PROJECT))
    rc, tok = _gcloud("auth", "print-access-token")
    tok = tok.splitlines()[-1].strip() if rc == 0 and tok else ""
    if not tok:
        return gemini._fail(block, ctx, 2, tr("gcloud не дал токен: gcloud auth login",
                                              "gcloud gave no token: gcloud auth login"))
    return gemini.review(block, target, ctx, url(block, proj),
                         {"Authorization": f"Bearer {tok}", "x-goog-user-project": proj}, base_url() != API)


CATALOG = "https://aiplatform.googleapis.com/v1beta1/publishers/google/models"


def catalog_url() -> str:
    u = gemini.local_test_url(TEST_URL_ENV)
    return u + "/v1beta1/publishers/google/models" if u else CATALOG


def _served(model: str, proj: str, headers: dict, local: bool) -> bool:
    """countTokens at LOCATION: free, and it answers 404 exactly where generateContent does (checked 14.11.2026 on all
    35 catalog models). Other errors (auth, quota, network) stop the refresh rather than drop the model."""
    body = json.dumps({"contents": [{"role": "user", "parts": [{"text": "OK"}]}]}).encode()
    r = urllib.request.Request(f"{base_url()}/projects/{proj}/locations/{LOCATION}/publishers/google/models/"
                               f"{model}:countTokens", data=body, method="POST",
                               headers={"Content-Type": "application/json", **headers})
    try:
        with gemini._opener(local).open(r, timeout=60):
            return True
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):
            return False
        raise DiscoverError(f"http_{e.code}", tr(f"ответ HTTP {e.code}", f"HTTP {e.code} answer")) from None
    except (urllib.error.URLError, http.client.HTTPException, OSError):
        raise DiscoverError("network", tr("нет ответа от API", "no answer from the API")) from None


def projects() -> list[dict] | None:
    """`revo models`: the active projects the gcloud account can see, for a picker ({"id", "name"}). Read-only; an
    error gives None, so a passing gcloud failure does not wipe the saved list (the picker also takes a typed id)."""
    rc, out = _gcloud("projects", "list", "--filter=lifecycleState:ACTIVE", "--format=json(projectId,name)")
    if rc != 0:
        return None
    try:
        data = json.loads(out)
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    return [{"id": p["projectId"], "name": str(p.get("name") or "")[:100]} for p in data if isinstance(p, dict)
            and isinstance(p.get("projectId"), str) and PROJECT_RE.match(p["projectId"])][:200]


def discover(pinned: str | None = None) -> list[dict]:
    """`revo models`: the Google model catalog, text models only (gemini.review_model), each kept only if countTokens
    at LOCATION answers. No generateContent, nothing billed. The token goes only in the Authorization header.
    pinned: the project of the chain's vertex block, so the list is the one that project is served."""
    proj = project(pinned)
    if not proj:
        raise DiscoverError("not_ready", tr(*NO_PROJECT))
    rc, tok = _gcloud("auth", "print-access-token")
    tok = tok.splitlines()[-1].strip() if rc == 0 and tok else ""
    if not tok:
        raise DiscoverError("not_ready", tr("gcloud не дал токен: gcloud auth login",
                                            "gcloud gave no token: gcloud auth login"))
    headers = {"Authorization": f"Bearer {tok}", "x-goog-user-project": proj}
    local = catalog_url() != CATALOG
    names, token = [], ""
    for _ in range(gemini.PAGES):
        q = "?pageSize=200" + (f"&pageToken={urllib.parse.quote(token)}" if token else "")
        d = gemini.get_json(catalog_url() + q, headers, local)
        for m in d.get("publisherModels") or []:
            name = str(m.get("name", "")).rsplit("/", 1)[-1] if isinstance(m, dict) else ""
            if gemini.review_model(name) and name not in names:
                names.append(name)
        token = d.get("nextPageToken") or ""
        if not isinstance(token, str) or not token:
            break
    return [{"id": n, "efforts": gemini.model_efforts(n)} for n in names if _served(n, proj, headers, local)]
