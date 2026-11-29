"""Gemini through the Gemini API (generateContent) with the user's own API key — no CLI.

The model has no access to the disk or the network: revo itself collects what it sends (docs/SPEC-stage5-gemini-api.md
§2) — the project rules (AGENTS.md), the diff of the target and the full versions of the changed files. Secret files
(the masks of the reviewer hooks and of revo --auto) are never sent, and a payload that still looks like it holds a
secret is not sent at all. Too big for SIZE_LIMIT: the diff alone; the diff does not fit either: no review.

The key: GEMINI_API_KEY, otherwise the macOS keychain (service KEYCHAIN_SERVICE, account KEYCHAIN_ACCOUNT). It goes
only in the x-goog-api-key header (never in the URL, which ends up in logs and error texts) and is never printed.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from ..i18n import tr
from ..target import Target, answer_format, hard_task
from .base import DEFAULT_MODEL, REVIEW_FORMAT, DiscoverError, Result, git_root, head_bytes, say

NAME = "gemini"
DISPLAY = "Gemini API"
VENDOR = "Gemini"
EFFORTS = ("low", "medium", "high", "xhigh")   # the thinking level of the model: every one some model takes
# The levels a model takes. The API does not list them: countTokens accepts any known level, and generateContent
# answers 400 "Thinking level is unsupported" before the model runs. Checked on Vertex AI, location global,
# 19.11.2026: gemini-4-hydrogen and gemini-4-neon take low..xhigh, gemini-4-carbon and gemini-4-argon low..high,
# none of them takes minimal. A model not in the table gets BASE_EFFORTS, which every model of vertex.MODELS took.
BASE_EFFORTS = ("low", "medium", "high")
MODEL_EFFORTS = ((re.compile(r"^gemini-4-(hydrogen|neon)(-|$)"), EFFORTS),)
HARD = True
MODELS = ("gemini-3.8-flash", "gemini-4-argon")
DEFAULT_API_MODEL = "gemini-3.8-flash"   # "default": the API has no model of its own choice

API = "https://generativelanguage.googleapis.com/v1beta"
# tests only: a local stub server; any other value is ignored, so the key never leaves for a foreign host
TEST_URL_ENV = "REVO_GEMINI_TEST_URL"
KEY_ENV = "GEMINI_API_KEY"
KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT = "revolver-gemini", "api-key"
SIZE_LIMIT = 600_000          # bytes of context (rules, diff, files) in one request
RULES_LIMIT = 60_000          # AGENTS.md beyond this is cut
TIMEOUT = 900                 # seconds for one block: the first request and its single retry together
# HTTP 429 is retried once: on Vertex it means the shared pool is busy (Dynamic Shared Quota), it is refused before the
# model runs (no double billing), and a minute later the request often goes through. Nothing else is retried: a 503
# may come after billed thinking, and a gcloud token could expire during a long pause.
RETRY_DEFAULT_S = 60          # pause when Retry-After is absent or not a positive number of seconds
RETRY_MAX_S = 120             # Retry-After is capped at this
RETRY_MIN_LEFT_S = 60         # no retry when less than this would be left for the second request
# tests only: a factor for the time actually slept (0 — no wait); the pause itself, its message and the budget check
# stay as computed. Honoured only for the local test server (the endpoint is 127.0.0.1)
RETRY_TEST_ENV = "REVO_GEMINI_TEST_SLEEP_FACTOR"
# auto.exclude never hides code: these extensions (and any file starting with #!) are always sent. Minified bundles
# and source maps are the generated exception
CODE_EXT = (".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx", ".vue", ".svelte", ".sh",
            ".bash", ".zsh", ".fish", ".ps1", ".bat", ".cmd", ".rb", ".go", ".rs", ".java", ".kt", ".kts", ".scala",
            ".swift", ".m", ".mm", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".cs", ".fs", ".php", ".pl", ".pm",
            ".lua", ".r", ".jl", ".dart", ".ex", ".exs", ".erl", ".hs", ".clj", ".sql", ".html", ".htm", ".xhtml",
            ".mk", ".gradle", ".groovy", ".tf", ".nix", ".awk", ".sed", ".vim", ".el")
GENERATED_CODE = (".min.js", ".min.css", ".map")


def model_name(block) -> str:
    return DEFAULT_API_MODEL if block.model == DEFAULT_MODEL else block.model


def local_test_url(env: str) -> str | None:
    """The test server address from env, without a trailing slash, only when it really points at 127.0.0.1 with a
    port: parsed, not matched by prefix — http://127.0.0.1:80@host.example starts the same and goes to host.example.
    Anything else (userinfo, another host or scheme, no port, a query or fragment) is ignored: None."""
    u = os.environ.get(env, "")
    try:
        p = urllib.parse.urlsplit(u)
        port = p.port
    except ValueError:
        return None
    # the netloc itself, not port normalised back: 127.0.0.1:08080 is the same local port (urllib connects to 8080)
    if (p.scheme != "http" or p.hostname != "127.0.0.1" or port is None
            or not re.fullmatch(r"127\.0\.0\.1:0*[0-9]{1,5}", p.netloc) or p.query or p.fragment):
        return None
    return u.rstrip("/")


def base_url() -> str:
    return local_test_url(TEST_URL_ENV) or API


def url(block) -> str:
    return f"{base_url()}/models/{model_name(block)}:generateContent"


def argv(block, target: Target) -> list[str]:
    """For revo dry: the request instead of a command line (no key in it)."""
    return ["POST", url(block)]


def _key() -> tuple[str | None, str]:
    """(key, where from). The key itself is never printed."""
    v = os.environ.get(KEY_ENV, "").strip()
    if v:
        return v, KEY_ENV
    if sys.platform == "darwin":
        try:
            p = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT,
                                "-w"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            p = None
        if p is not None and p.returncode == 0 and p.stdout.strip():
            return p.stdout.decode("utf-8", "replace").strip(), tr("связка ключей macOS", "macOS keychain") + \
                f" ({KEYCHAIN_SERVICE})"
    return None, ""


def key_hint() -> str:
    return tr(f"нет ключа Gemini API: {KEY_ENV} или security add-generic-password -s {KEYCHAIN_SERVICE} "
              f"-a {KEYCHAIN_ACCOUNT} -w",
              f"no Gemini API key: {KEY_ENV} or security add-generic-password -s {KEYCHAIN_SERVICE} "
              f"-a {KEYCHAIN_ACCOUNT} -w")


def ready() -> tuple[bool, str]:
    """For revo doctor / engines in place of a CLI path: is there a key (where from, never the key)."""
    k, src = _key()
    return (True, tr("ключ: ", "key: ") + src) if k else (False, key_hint())


# `revo models`: text models fit for a review; speech, images, embeddings and live audio are left out by name
NOT_TEXT = re.compile(r"tts|transcribe|live|image|embedding|banana|omni|translate|audio|robotics|computer-use")
MODEL_ID = re.compile(r"^gemini-[a-z0-9.-]+$")
PAGES = 10   # at most this many catalog pages; a catalog this long is not expected


def model_efforts(name: str) -> list[str]:
    """The thinking levels the model takes (MODEL_EFFORTS), BASE_EFFORTS for one not in the table. `default` is the
    model sent for it (DEFAULT_API_MODEL)."""
    name = DEFAULT_API_MODEL if name == DEFAULT_MODEL else name
    return list(next((e for p, e in MODEL_EFFORTS if p.match(name)), BASE_EFFORTS))


def review_model(name: str) -> bool:
    return bool(MODEL_ID.match(name)) and not NOT_TEXT.search(name)


def get_json(url: str, headers: dict, local: bool) -> dict:
    """GET with the same opener as a review (no redirects, no proxy for the local stub). DiscoverError carries only
    the HTTP status, never the answer body, the URL or the headers."""
    r = urllib.request.Request(url, headers=headers)
    try:
        with _opener(local).open(r, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise DiscoverError(f"http_{e.code}", tr(f"ответ HTTP {e.code}", f"HTTP {e.code} answer")) from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        raise DiscoverError("network", tr("нет ответа от API", "no answer from the API")) from None
    if not isinstance(data, dict):
        raise DiscoverError("bad_answer", tr("ответ API не JSON-объект", "the API answer is not a JSON object"))
    return data


def discover() -> list[dict]:
    """`revo models`: GET /models with the key in the header; models with generateContent that fit a review."""
    key, _ = _key()
    if not key:
        raise DiscoverError("not_ready", key_hint())
    out, token = [], ""
    for _ in range(PAGES):
        q = "?pageSize=1000" + (f"&pageToken={urllib.parse.quote(token)}" if token else "")
        d = get_json(f"{base_url()}/models{q}", {"x-goog-api-key": key}, base_url() != API)
        for m in d.get("models") or []:
            name = str(m.get("name", "")).removeprefix("models/") if isinstance(m, dict) else ""
            if review_model(name) and "generateContent" in (m.get("supportedGenerationMethods") or []):
                out.append({"id": name, "efforts": model_efforts(name)})
        token = d.get("nextPageToken") or ""
        if not isinstance(token, str) or not token:
            break
    return out


# --- the context ---

def _hook_is_secret():
    """is_secret of the reviewer hooks: the same masks as for the CLI reviewers (loaded from the file, as the
    Claude hook does: hookscripts is not a package)."""
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "hookscripts",
                     "agy-review-hook.py")
    spec = importlib.util.spec_from_file_location("revo_review_hook", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.is_secret


def _git(*args: str, root: str) -> tuple[int, bytes]:
    """--literal-pathspecs: a changed file named "*" must not pull the filtered-out secret files back into the diff.
    No fsmonitor hook; diff/show get --no-ext-diff --no-textconv (below): no program from the repository config runs
    and nothing it prints is sent."""
    p = subprocess.run(["git", "--literal-pathspecs", "-c", "core.quotePath=false", "-c", "core.fsmonitor=false",
                        *args], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return p.returncode, p.stdout


def _text(b: bytes) -> str | None:
    """None for binary content."""
    if b"\0" in b[:8192]:
        return None
    return b.decode("utf-8", "replace")


class ContextError(Exception):
    pass


class TooBig(ContextError):
    """The change does not fit even as the diff alone: the engine's capacity, not a failure of the change or the
    engine, so fallbacks with takes_over=limit take it over too (they read the repository themselves)."""


def _changes(target: Target, root: str) -> tuple[list[str], list[str], list[str], str]:
    """(changed tracked paths, new untracked paths, diff range args, header lines about the commits)."""
    if target.kind == "uncommitted":
        rng, head = ["HEAD"], ""
        _, out = _git("ls-files", "-z", "--others", "--exclude-standard", root=root)
        new = [p for p in out.decode("utf-8", "replace").split("\0") if p]
    elif target.kind == "commit":
        rng, new = [f"{target.ref}^!"], []
        _, h = _git("log", "-1", "--format=%H%n%an, %ad%n%n%B", target.ref, root=root)
        head = h.decode("utf-8", "replace")
    elif target.kind == "base":
        rng, new = [f"{target.ref}...HEAD"], []
        _, h = _git("log", "--format=%h %s", f"{target.ref}..HEAD", root=root)
        head = h.decode("utf-8", "replace")
    else:   # range (agy-review only; agy is blocked, kept for completeness)
        rng, new = [target.ref], []
        _, h = _git("log", "--format=%h %s", target.ref, root=root)
        head = h.decode("utf-8", "replace")
    if target.kind == "commit":
        # the root commit has no parent: git show gives its diff against the empty tree
        rc, out = _git("show", "-z", "--no-renames", "--name-only", "--format=", target.ref, root=root)
    else:
        rc, out = _git("diff", "-z", "--no-renames", "--name-only", *rng, root=root)
    if rc != 0:
        raise ContextError(tr("git не отдал список изменённых файлов", "git did not list the changed files"))
    files = [p for p in out.decode("utf-8", "replace").split("\0") if p]
    return files, new, rng, head


def _file_at(target: Target, path: str, root: str) -> bytes | None:
    """The file after the change; None if it is gone or is not a regular file inside the repository. A symlink in any
    component is refused: a tracked directory replaced by a link to .ssh would read .ssh/config under a harmless name."""
    if target.kind == "uncommitted":
        parts = path.split("/")
        if any(os.path.islink(os.path.join(root, *parts[:i + 1])) for i in range(len(parts))):
            return None
        full = os.path.join(root, path)
        if not os.path.isfile(full):
            return None
        real = os.path.realpath(full)
        if real != os.path.join(root, *parts):
            return None
        with open(real, "rb") as f:
            return f.read(SIZE_LIMIT + 1)
    ref = target.ref if target.kind == "commit" else "HEAD"
    rc, out = _git("cat-file", "blob", f"{ref}:{path}", root=root)
    return out if rc == 0 else None


def _rules(root: str) -> str:
    p = os.path.join(root, "AGENTS.md")
    if os.path.islink(p) or not os.path.isfile(p):
        return ""
    with open(p, "rb") as f:
        t = _text(f.read(RULES_LIMIT + 1)) or ""
    return t if len(t.encode()) <= RULES_LIMIT else head_bytes(t, RULES_LIMIT) + "\n[…]"


def is_code(path: str, content: bytes | None) -> bool:
    low = path.lower()
    if low.endswith(GENERATED_CODE):
        return False
    return low.endswith(CODE_EXT) or (content is not None and content[:2] == b"#!")


def context(target: Target, root: str, exclude: tuple = (), keep: tuple = ()) -> tuple[str, list[str]]:
    """(context text, notes for stderr). ContextError: nothing to send or it does not fit. exclude: path patterns
    sent only by name and size, unless the path is code or matches keep (force2/min1)."""
    is_secret = _hook_is_secret()
    from ..auto import first_match, safe, secret_file   # here: auto -> config -> engines is an import cycle

    def secret(p: str) -> bool:
        return is_secret(p) or secret_file(p)

    files, new, rng, head = _changes(target, root)
    skipped = [p for p in files + new if secret(p)]
    files = [p for p in files if not secret(p)]
    new = [p for p in new if not secret(p)]
    notes = [tr("секретные файлы не отправлены: ", "secret files not sent: ") + ", ".join(skipped)] if skipped else []
    if not files and not new:
        raise ContextError(tr("нечего отправить: изменений нет или только секретные файлы",
                              "nothing to send: no changes or only secret files"))
    content = {p: _file_at(target, p, root) for p in files + new}
    excluded = [p for p in files + new if exclude and first_match(p, list(exclude))
                and not first_match(p, list(keep)) and not is_code(p, content[p])]
    files = [p for p in files if p not in excluded]
    new = [p for p in new if p not in excluded]
    def size(p: str) -> str:
        b = content[p]
        if b is None:
            # uncommitted: a path that is still there is a symlink or not a regular file, not a deletion
            if target.kind == "uncommitted" and os.path.lexists(os.path.join(root, p)):
                return tr("не обычный файл", "not a regular file")
            return tr("удалён", "deleted")
        if len(b) > SIZE_LIMIT:   # a working-tree file is read only up to the limit
            return tr(f"больше {SIZE_LIMIT // 1000} КБ", f"over {SIZE_LIMIT // 1000} KB")
        return tr(f"{len(b) // 1000} КБ", f"{len(b) // 1000} KB")

    listed = "\n".join(f"- {safe(p)} — {size(p)}" for p in excluded)
    if excluded:
        more = tr(f" и ещё {len(excluded) - 5}", f" and {len(excluded) - 5} more") if len(excluded) > 5 else ""
        notes.append(tr(f"не отправлены по auto.exclude ({len(excluded)}): ",
                        f"not sent by auto.exclude ({len(excluded)}): ")
                     + ", ".join(safe(p) for p in excluded[:5]) + more)
    diff = ""
    if files:
        if target.kind == "commit":
            rc, out = _git("show", "--no-renames", "--no-ext-diff", "--no-textconv", "--format=", target.ref, "--",
                           *files, root=root)
        else:
            rc, out = _git("diff", "--no-renames", "--no-ext-diff", "--no-textconv", *rng, "--", *files, root=root)
        if rc != 0:
            raise ContextError(tr("git не отдал дифф", "git did not give the diff"))
        diff = out.decode("utf-8", "replace")
    full = []
    for p in files + new:
        b = content[p]
        t = _text(b) if b is not None else None
        if t is not None:
            full.append((p, t))
    for p in new:
        if not any(q == p for q, _ in full):
            notes.append(tr(f"новый файл {p} не текстовый — не отправлен", f"new file {p} is not text — not sent"))
    if not diff.strip() and not full and not excluded:
        # e.g. only an untracked binary file: a paid request with no change in it would come back "no issues"
        raise ContextError(tr("нечего отправить: в изменении нет текста (только нетекстовые файлы)",
                              "nothing to send: the change has no text (non-text files only)"))

    rules = _rules(root)
    parts = []
    if rules:
        parts.append(tr("===== Правила проекта (AGENTS.md) =====", "===== Project rules (AGENTS.md) =====") + "\n" + rules)
    if head.strip():
        parts.append(tr("===== Коммиты =====", "===== Commits =====") + "\n" + head.strip())
    if diff:
        r = " ".join(rng)
        parts.append(tr(f"===== Дифф (git diff {r}) =====", f"===== Diff (git diff {r}) =====") + "\n" + diff)
    if excluded:
        parts.append(tr("===== Изменены, но не показаны (сгенерированное по правилам проекта, auto.exclude) =====",
                        "===== Changed but not shown (generated, by the project rules, auto.exclude) =====")
                     + "\n" + listed)
    base = "\n\n".join(parts)
    new_only = "\n\n".join(tr(f"===== Новый файл: {p} =====", f"===== New file: {p} =====") + "\n" + t
                           for p, t in full if p in new)
    whole = "\n\n".join(tr(f"===== Файл после изменения: {p} =====", f"===== File after the change: {p} =====")
                        + "\n" + t for p, t in full)
    with_files = base + "\n\n" + whole
    if len(with_files.encode()) <= SIZE_LIMIT:
        return with_files, notes
    # new files have no diff: without them the change is not there at all
    diff_only = base + ("\n\n" + new_only if new_only else "")
    if len(diff_only.encode()) <= SIZE_LIMIT:
        notes.append(tr(f"полные версии файлов не поместились в {SIZE_LIMIT // 1000} КБ — отправлен только дифф",
                        f"full file versions do not fit in {SIZE_LIMIT // 1000} KB — the diff alone is sent"))
        return diff_only + "\n\n" + tr("[полные версии файлов не поместились — только дифф]",
                                       "[full file versions did not fit — the diff alone]"), notes
    heavy = ", ".join(f"{p} ({n // 1000})" for p, n in _heaviest(diff, files, full, new))
    kb = len(diff_only.encode()) // 1000
    raise TooBig(tr(f"изменение {kb} КБ — больше {SIZE_LIMIT // 1000} КБ даже без полных файлов — не отправлено; "
                          f"тяжелее всего, КБ: {heavy}. Сгенерированное — в .gitignore или auto.exclude в "
                          f".revolver.json, остальное коммитить порциями и ревьюить после каждого коммита",
                          f"the change is {kb} KB — over {SIZE_LIMIT // 1000} KB even without full files — not sent; "
                          f"heaviest, KB: {heavy}. Put generated files in .gitignore or auto.exclude in .revolver.json, "
                          f"commit the rest in parts and review after each commit"))


def _heaviest(diff: str, files: list[str], full: list[tuple[str, str]], new: list[str], n: int = 3) -> list:
    """The n paths with the most bytes in what would be sent: diff chunks by path, new files whole."""
    sizes = {}
    for chunk in re.split(r"(?m)^(?=diff --git )", diff):
        if not chunk:
            continue
        first = chunk.split("\n", 1)[0]
        path = next((p for p in files if first == f"diff --git a/{p} b/{p}"), first[len("diff --git "):])
        sizes[path] = sizes.get(path, 0) + len(chunk.encode())
    for p, t in full:
        if p in new:
            sizes[p] = sizes.get(p, 0) + len(t.encode())
    return sorted(sizes.items(), key=lambda kv: -kv[1])[:n]


def task(target: Target) -> str:
    no_repo = tr("Репозиторий тебе недоступен: ниже правила проекта, дифф и версии изменённых файлов после изменения — "
                 "работай с ними, остального кода не выдумывай.",
                 "You have no access to the repository: below are the project rules, the diff and the changed files "
                 "after the change — work with them and do not invent the rest of the code.")
    if target.hard:
        # the format line too: the hard prompt does not ask for numbering, and an unnumbered answer is not a review
        return f"{hard_task(target)} {no_repo} {answer_format()}"
    t = tr(f"Сделай код-ревью: {target.what()}. {no_repo} Ищи только реальные ошибки: логика, регрессии против "
           "прежнего поведения (по удалённым строкам диффа), SQL и экранирование, кодировки, крайние случаи, "
           "безопасность. Правила проекта — AGENTS.md, если есть. Стиль и пожелания не нужны.",
           f"Review the code: {target.what()}. {no_repo} Look only for real bugs: logic, regressions against the "
           "previous behaviour (from the removed lines of the diff), SQL and escaping, encodings, edge cases, "
           "security. Project rules — AGENTS.md, if present. No style remarks or wishes.")
    return f"{t} {answer_format()}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib follows a redirect with the same headers: the key would go to whatever host the answer names. A 3xx
    becomes an HTTPError instead."""

    def redirect_request(self, *args, **kwargs):
        return None


def _opener(local: bool):
    handlers = [_NoRedirect()]
    if local:
        # the local test server: an http_proxy from the environment must not receive the request with the key
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def usage_tokens(data) -> dict:
    """Token counts from usageMetadata; missing or malformed counts are 0, no metadata at all — {}."""
    u = data.get("usageMetadata") if isinstance(data, dict) else None
    if not isinstance(u, dict):
        return {}

    def n(k: str) -> int:
        v = u.get(k)
        return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0
    return {"prompt": n("promptTokenCount"), "candidates": n("candidatesTokenCount"),
            "thoughts": n("thoughtsTokenCount"), "total": n("totalTokenCount")}


def retry_pause(retry_after: str | None) -> int:
    """Seconds to wait before retrying a 429: Retry-After as whole seconds from 1, capped at RETRY_MAX_S; absent,
    zero, negative or an HTTP date — RETRY_DEFAULT_S."""
    try:
        ra = int(str(retry_after).strip())
    except ValueError:
        return RETRY_DEFAULT_S
    return min(ra, RETRY_MAX_S) if ra >= 1 else RETRY_DEFAULT_S


def retry_wait(retry_after: str | None, left: float) -> int | None:
    """The pause before the single retry, or None when the block's remaining budget (left seconds) would leave less
    than RETRY_MIN_LEFT_S for the second request. Checked before sleeping, not after."""
    pause = retry_pause(retry_after)
    return pause if left - pause >= RETRY_MIN_LEFT_S else None


def _sleep(seconds: float, local: bool) -> None:
    if local and os.environ.get(RETRY_TEST_ENV):
        try:
            seconds *= max(0.0, float(os.environ[RETRY_TEST_ENV]))
        except ValueError:
            pass
    time.sleep(seconds)


class BudgetSpent(TimeoutError):
    """The block's time budget (TIMEOUT) ran out while the answer was being read."""


def _read(resp, deadline: float) -> bytes:
    """The whole body, but not past the deadline: the urlopen timeout bounds each socket operation, not the request,
    so an answer trickling in small pieces could outlast the block's budget. read1 makes at most one socket read (read
would loop until it has the whole amount), and each one gets the time left."""
    out = []
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise BudgetSpent()
        # looked up before each read: http.client drops fp once the body is read to its length. Absent (another
        # response type) — the per-chunk deadline check alone
        sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
        if sock is not None:
            sock.settimeout(left)
        try:
            chunk = resp.read1(65536)
        except (TimeoutError, socket.timeout):
            if deadline - time.monotonic() <= 0.05:   # the socket timeout was the time left: the budget ran out
                raise BudgetSpent() from None
            raise
        if not chunk:
            # read1 ends quietly at an early EOF, unlike read(): a body short of its Content-Length is cut off
            if getattr(resp, "length", None):
                raise http.client.IncompleteRead(b"".join(out), resp.length)
            # the last read1 of a chunked answer may read several trailer lines in a row
            if time.monotonic() > deadline:
                raise BudgetSpent()
            return b"".join(out)
        out.append(chunk)


def _fail(block, ctx, rc: int, why: str, raw: str = "") -> Result:
    say(ctx.prefix, tr(f"{model_name(block)} — нет ревью: ", f"{model_name(block)} — no review: ") + why)
    return Result(ok=False, rc=rc, raw=raw or why, kind="fail")


def _answer(data: dict) -> tuple[str | None, str]:
    """(review text, why not). Thought parts are not the answer."""
    block = (data.get("promptFeedback") or {}).get("blockReason")
    if block:
        return None, tr(f"запрос отклонён ({block})", f"request blocked ({block})")
    cands = data.get("candidates") or []
    if not cands:
        return None, tr("пустой ответ", "empty answer")
    c = cands[0]
    text = "".join(p.get("text", "") for p in (c.get("content") or {}).get("parts") or []
                   if isinstance(p, dict) and not p.get("thought"))
    reason = c.get("finishReason", "")
    if reason != "STOP":
        # MAX_TOKENS: a review cut off in the middle is not a review
        return None, tr(f"ответ оборван ({reason})", f"answer cut off ({reason})")
    return text.strip(), ""


def run(block, target: Target, ctx) -> Result:
    key, _ = _key()
    if not key:
        return _fail(block, ctx, 2, key_hint())
    return review(block, target, ctx, url(block), {"x-goog-api-key": key}, base_url() != API)


def review(block, target: Target, ctx, endpoint: str, auth: dict, local: bool) -> Result:
    """The context, the request and the answer check; shared with the vertex engine (another URL and auth header).
    local: the endpoint is the test server on 127.0.0.1."""
    root = git_root()
    try:
        body, notes = context(target, root, ctx.exclude, ctx.keep)
    except TooBig as e:
        res = _fail(block, ctx, 1, str(e))
        res.too_big = True
        return res
    except ContextError as e:
        return _fail(block, ctx, 1, str(e))
    from ..auto import secret_kind   # here: auto -> config -> engines is an import cycle
    kind = secret_kind(body)
    if kind:
        # the value itself is never printed: only its kind
        return _fail(block, ctx, 1, tr(f"в отправляемом похоже на секрет ({kind}) — в Google не отправлено",
                                       f"what would be sent looks like a secret ({kind}) — not sent to Google"))
    for n in notes:
        say(ctx.prefix, f"{model_name(block)}: {n}")
    if target.hard:
        say(ctx.prefix, tr(f"{model_name(block)}: состязательное ревью — заданием, отдельного режима у API нет",
                           f"{model_name(block)}: adversarial review by the prompt, the API has no mode for it"))
    req = {"contents": [{"role": "user", "parts": [{"text": task(target) + "\n\n" + body}]}],
           "generationConfig": {"thinkingConfig": {"thinkingLevel": block.effort}}}
    data = json.dumps(req).encode()
    tried: list = []   # the outcome of each HTTP attempt: a status code or "network" / "timeout" / "cut"

    tokens: dict = {}

    def fail(why: str, raw: str = "") -> Result:
        res = _fail(block, ctx, 1, why, raw)
        res.http_attempts, res.tokens = tried, tokens
        return res

    deadline = time.monotonic() + TIMEOUT
    while True:
        r = urllib.request.Request(endpoint, data=data, method="POST",
                                   headers={"Content-Type": "application/json", **auth})
        try:
            with _opener(local).open(r, timeout=max(1.0, deadline - time.monotonic())) as resp:
                raw = _read(resp, deadline).decode("utf-8", "replace")
                tried.append(resp.status)
            break
        except urllib.error.HTTPError as e:
            tried.append(e.code)
            try:
                msg = e.read().decode("utf-8", "replace")
            except (http.client.HTTPException, OSError):
                msg = ""   # the error body was cut off: the status alone
            retry_after = e.headers.get("Retry-After") if e.headers else None
            e.close()   # do not hold the socket through the pause
            try:
                err = json.loads(msg).get("error") or {}
                msg = f"{err.get('status', '')} {err.get('message', '')}".strip() or msg
            except (ValueError, AttributeError):
                pass
            wait = (retry_wait(retry_after, deadline - time.monotonic())
                    if e.code == 429 and len(tried) == 1 else None)
            if wait is not None:
                say(ctx.prefix, tr(f"{model_name(block)}: HTTP 429 — повтор через {wait} с",
                                   f"{model_name(block)}: HTTP 429 — retrying in {wait} s"))
                _sleep(wait, local)
                continue
            # 429 is not a limit record, as for agy: no available() probe is needed
            return fail(f"HTTP {e.code}: {head_bytes(msg, 300)}", msg)
        except BudgetSpent:
            tried.append("timeout")
            return fail(tr(f"время блока вышло ({TIMEOUT} с)", f"the block's time ran out ({TIMEOUT} s)"))
        except (urllib.error.URLError, OSError) as e:
            # socket.timeout is TimeoutError only from Python 3.10; urllib wraps a connect timeout in URLError
            timeout = (TimeoutError, socket.timeout)
            tried.append("timeout" if isinstance(e, timeout) or isinstance(getattr(e, "reason", None), timeout)
                         else "network")
            return fail(tr(f"сеть: {e}", f"network: {e}"))
        except http.client.HTTPException as e:
            # IncompleteRead and the like: the answer was cut off mid-way. A plain engine failure, so the chain goes
            # on to its fallback instead of the whole run crashing (and losing the other required reviews)
            tried.append("cut")
            return fail(tr(f"ответ оборван: {type(e).__name__}", f"the answer was cut off: {type(e).__name__}"))
    try:
        data = json.loads(raw)
        tokens.update(usage_tokens(data))
        text, why = _answer(data)
    except (ValueError, AttributeError):
        text, why = None, tr("ответ не JSON", "the answer is not JSON")
    if text is None:
        return fail(why, raw)
    if not REVIEW_FORMAT.search(text):
        return fail(tr("ответ без формата ревью: ", "answer without the review format: ") + head_bytes(text, 300), text)
    return Result(ok=True, rc=0, raw=text, text=text, http_attempts=tried, tokens=tokens)
