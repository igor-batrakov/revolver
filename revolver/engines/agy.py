"""Gemini through the Google Antigravity CLI (`agy -p`).

Read-only is enforced by --mode plan and by the review hook (revo hook install): with AGY_REVIEW=1 the hook gives
an explicit deny to any call outside the rules, so the run is not aborted. Headless mode silently rejects compound
commands (pipes, cd, &&, $(...)), so the prompt forbids them.

Since agy 1.5.25 a hook that fails (does not start, crashes, times out) lets the call through. Two more layers:
--settings gives the run its own permission rules (they replace the user's, so no "always allow" of an interactive
agy reaches a review; a hook's allow does not replace a rule, so the hook's commands are listed) and closes reads of
secret home directories; --output-format stream-json lists every tool call, and a call the hook did not see (the
run log REVO_AGY_RUNLOG) makes the run no review. agy rules cannot say "only the repository": a deny or ask rule
beats an allow one, so read_file(/) would close the repository too, and search_web takes no rules (checked with agy 1.5.27).
"""
from __future__ import annotations

import json
import os
import re
import tempfile

from ..i18n import tr
from ..target import Target
import subprocess

from .base import (DEFAULT_MODEL, REVIEW_FORMAT, DiscoverError, Result, capture_reviewer, git_root, head_bytes,
                   reviewer_env, say, timeout_message)

NAME = "agy"
# Kill switch. Google's Antigravity terms (section 6) allow the unmodified CLI in headless mode (`agy -p`) and calls
# from another harness as a subagent; they forbid reusing its OAuth tokens and proxying raw model requests. Should the
# terms tighten again, BLOCKED = True stops the engine: no config, wrapper or environment variable turns it back on —
# only a code change. tests/test_revo.sh scenario 52 checks the switch on a blocked copy of the tree.
BLOCKED = False


def blocked_message() -> str:
    return tr("agy отключён в revolver/engines/agy.py (BLOCKED) — используйте движок vertex (Vertex AI) или gemini "
              "(Gemini API)",
              "agy is disabled in revolver/engines/agy.py (BLOCKED) — use the vertex or gemini engine (Vertex AI, "
              "Gemini API)")

DISPLAY = "Gemini"
VENDOR = "Gemini"
EFFORTS = ("low", "medium", "high", "xhigh")
HARD = False
MODELS = ("gemini-3.8-flash", "gemini-4-argon")   # for the drop-down (revo engines); any other name is allowed

# a limit message is a short answer without signs of a review (in a real review "429" may be a line number)
QUOTA = re.compile(r"quota|rate.?limit|resource.?exhausted|exhausted|429|limit|too many requests|unknown model|"
                   r"not available|unavailable", re.I)
SUFFIX = re.compile(r"-(low|medium|high|xhigh)$")
# any effort suffix agy may list, also those revo does not pass (discover groups by the name without it)
ANY_EFFORT = re.compile(r"-(minimal|low|medium|high|xhigh|max)$")


def model_name(block) -> str:
    """For agy the effort is a suffix of the model name; not repeated if the name already has it. The default model
    has no suffix: --model is not passed, and agy uses its own model with its own effort."""
    if block.model == DEFAULT_MODEL:
        return DEFAULT_MODEL
    return block.model if SUFFIX.search(block.model) else f"{block.model}-{block.effort}"


def split_model(full: str) -> tuple[str, str | None]:
    m = SUFFIX.search(full)
    return (full[:m.start()], m.group(1)) if m else (full, None)


DISCOVER_TIMEOUT = 60


def discover() -> list[dict]:
    """Models of the Antigravity plan (`revo models`): `agy models` only lists them, no model runs. agy names a model
    with its effort as a suffix (gemini-4-neon-high), and revo passes it the same way (model_name), so the list is
    grouped by the name without the suffix. A name without an effort suffix (an orchestrator) gets efforts []: revo
    always adds a suffix, so it cannot be picked. The answer text never goes into an error."""
    try:
        p = subprocess.run(["agy", "models"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=DISCOVER_TIMEOUT, env=reviewer_env())
    except subprocess.TimeoutExpired:
        raise DiscoverError("no_answer", tr("agy models не ответил", "agy models gave no answer")) from None
    except OSError:
        raise DiscoverError("no_answer", tr("agy models не запустился", "agy models did not start")) from None
    if p.returncode != 0:
        raise DiscoverError("no_answer", tr(f"agy models: код {p.returncode}", f"agy models: exit {p.returncode}"))
    order, efforts = [], {}
    for line in p.stdout.decode("utf-8", "replace").splitlines():
        if "\t" not in line:
            continue   # "Fetching available models..." and the like
        full = line.split("\t", 1)[0].strip()
        m = ANY_EFFORT.search(full)
        base, eff = (full[:m.start()], m.group(1)) if m else (full, None)
        if base not in efforts:
            order.append(base)
            efforts[base] = []
        if eff in EFFORTS and eff not in efforts[base]:
            efforts[base].append(eff)
    from ..config import MODEL_RE   # here: config -> engines is an import cycle
    # names revo would drop anyway are dropped here: a list of only those must fail (the saved list stays), not
    # overwrite the saved one with nothing
    order = [m for m in order if MODEL_RE.match(m)]
    if not order:
        raise DiscoverError("bad_answer", tr("agy models: нет ни одной модели", "agy models: no model listed"))
    return [{"id": m, "efforts": [e for e in EFFORTS if e in efforts[m]]} for m in order]


def task(target: Target) -> str:
    # ru stays byte for byte as in the replaced agy-review, en is the same in English
    if target.kind == "uncommitted":
        t = tr("незакоммиченных изменений рабочей копии (git diff HEAD и git status — новые файлы прочитай целиком)",
               "the uncommitted working-tree changes (git diff HEAD and git status — read new files in full)")
    elif target.kind in ("range", "base"):
        r = target.ref if target.kind == "range" else f"{target.ref}..HEAD"
        t = tr(f"диапазона коммитов {r} (git log {r} и git diff {r})", f"the commit range {r} (git log {r} and git diff {r})")
    else:
        t = tr(f"коммита {target.ref} (git show {target.ref})", f"commit {target.ref} (git show {target.ref})")
    return tr(f"Сделай код-ревью {t} в этом репозитории. Посмотри нужный контекст файлов. Ищи только реальные ошибки: "
              "логика, регрессии против прежнего поведения, SQL и экранирование, кодировки, крайние случаи, безопасность. "
              "Стиль и пожелания не нужны. Ничего не меняй. Команды терминала — только по одной, без пайпов, cd, &&, "
              "перенаправлений и $(...): разрешены git show/diff/log/grep/blame/status, grep, rg, cat, head, tail, sed -n, "
              "wc, ls, php -l; файлы удобнее читать встроенным чтением. Субагентов не запускай, ревью делай сам. Ответ "
              "по-русски: пронумерованный список «файл:строка — суть — сценарий, при котором ломается», или одна строка "
              "«Замечаний нет».",
              f"Review {t} in this repository. Read the file context you need. Look only for real bugs: logic, "
              "regressions against the previous behaviour, SQL and escaping, encodings, edge cases, security. No style "
              "remarks or wishes. Change nothing. Terminal commands — one at a time, without pipes, cd, &&, redirections "
              "or $(...): git show/diff/log/grep/blame/status, grep, rg, cat, head, tail, sed -n, wc, ls, php -l are "
              "allowed; reading files with the built-in reader is easier. Do not start subagents, do the review "
              "yourself. Answer in English: a numbered list \"file:line — issue — the scenario in which it breaks\", or "
              "a single line \"No issues found\".")


# The hook's commands as agy rules. A rule matches the first words of a command, so git and sed are narrowed to the
# hook's subcommands and forms; the hook checks the rest. tests/test_hook.py keeps this list in step with the hook.
COMMANDS = ("git diff", "git log", "git show", "git status", "git blame", "git grep", "git rev-parse", "git ls-files",
            "git cat-file", "git submodule status", "sed -n", "php -l", "cat", "file", "grep", "head", "ls", "rg",
            "stat", "tail", "wc")
# home paths a reviewer never reads, closed by rules too (the hook closes everything outside the repository)
DENY_READ = (".ssh", ".gnupg", ".aws", ".kube", ".docker", ".config", ".codex", ".claude", ".netrc",
             ".git-credentials", ".gemini/config", ".gemini/antigravity-cli/settings.json", "Library/Keychains")


def settings() -> str:
    home = os.path.expanduser("~")
    return json.dumps({"permissions": {"allow": [f"command({c})" for c in COMMANDS], "ask": [],
                                       "deny": [f"read_file({os.path.join(home, p)})" for p in DENY_READ]}})


def argv(block, target: Target) -> list[str]:
    model = [] if block.model == DEFAULT_MODEL else ["--model", model_name(block)]
    return ["agy", "-p", task(target), *model, "--mode", "plan",
            "--print-timeout", os.environ.get("AGY_TIMEOUT") or "900s",
            "--settings", settings(), "--output-format", "stream-json"]


def _step(su: dict):
    conv, step = su.get("conversation_id"), su.get("step_index")
    ok = isinstance(conv, str) and isinstance(step, int) and not isinstance(step, bool)
    return (conv, step) if ok else None


EVENTS = ("init", "step_update", "result")
LINES = re.compile(r"\r\n|\r|\n")   # a raw CR or LF never sits inside a JSON string; U+2028 may, so not splitlines


def parse_stream(out: str) -> tuple[str, str, set, bool]:
    """(answer, agy's own messages, tool steps, sound) from agy --output-format stream-json. Strict on purpose:
    every line is an agy event (a JSON object with a known "event") or a plain agy message without "{" ("no output
    produced …", quota). Any other line with "{" (an event cut or glued to stderr output on the same pipe, a JSON
    error object) makes the run unsound, as does a tool step without its conversation and step: a lost step would
    hide a call the hook did not see. Only the last result event, with status SUCCESS, gives an answer; output
    without events gives none (revo always asks for the stream)."""
    answer, other, steps, sound = "", [], set(), True
    for line in LINES.split(out):
        try:
            ev = json.loads(line)
        except ValueError:
            ev = None
        if not (isinstance(ev, dict) and ev.get("event") in EVENTS):
            if "{" in line:
                sound = False
            other.append(line)
            continue
        su = ev.get("step_update")
        if isinstance(su, dict) and su.get("step_type") == "tool":
            key = _step(su)
            if key is None:
                sound = False
            else:
                steps.add(key)
        if ev["event"] == "result":
            res = ev.get("result")
            ok = isinstance(res, dict) and res.get("status") == "SUCCESS" and isinstance(res.get("response"), str)
            answer = res["response"] if ok else ""
    return answer, "\n".join(other).strip(), steps, sound


def unhooked(steps: set, runlog: str) -> set:
    """The tool steps the review hook did not answer in this run (records without a conversation and step count for
    nothing)."""
    seen = set()
    try:
        with open(runlog, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict):
                    key = _step({"conversation_id": e.get("conv"), "step_index": e.get("step")})
                    if key:
                        seen.add(key)
    except OSError:
        pass
    return steps - seen


def _once(block, target: Target, ctx) -> Result:
    # stdin is left alone, as in the replaced agy-review; its own process group, so a cancel (SIGTERM, Ctrl+C) and the
    # review_timeout_min ceiling stop agy too
    with tempfile.TemporaryDirectory(prefix="revo-agy-") as d:
        runlog = os.path.join(d, "hook.jsonl")
        rc, out, stopped = capture_reviewer(argv(block, target), env=reviewer_env(AGY_REVIEW="1", REVO_AGY_RUNLOG=runlog),
                                            timeout=ctx.review_timeout, stdin_null=False)
        answer, other, steps, sound = parse_stream(out)
        if stopped:
            if stopped == "timeout":
                say(ctx.prefix, timeout_message(model_name(block), ctx.review_timeout))
            return Result(ok=False, rc=rc, raw=other, kind="fail", stopped=True)
        missed = unhooked(steps, runlog)
    if not sound:
        why = tr("в выводе agy испорченное событие — ревью не засчитано",
                 "a broken event in agy's output — the review does not count")
        say(ctx.prefix, f"{model_name(block)}: {why}")
        return Result(ok=False, rc=rc or 1, raw=why, kind="fail")
    if missed:
        # the hook failed on these calls and agy let them through (agy 1.5.25+): whatever the answer, it is no review
        why = tr(f"{len(missed)} вызов(ов) инструментов прошли без хука ревью — ревью не засчитано",
                 f"{len(missed)} tool call(s) went past the review hook — the review does not count")
        say(ctx.prefix, f"{model_name(block)}: {why}")
        return Result(ok=False, rc=rc or 1, raw=why, kind="fail")
    # raw: agy's own messages only, so the retry on "permission" does not fire on code an event quotes
    out = (other + "\n" + answer).strip()
    res = Result(ok=False, rc=rc, raw=other)
    review = REVIEW_FORMAT.search(answer) is not None   # the answer only: agy's own messages are not a review
    quota = len(out) < 600 and not review and QUOTA.search(out) is not None
    # An answer without review format is not a review. Once Flash handed the work to a subagent and returned only
    # "waiting for the subagent" with exit 0; without this check the empty answer counted as a passed review.
    if rc != 0 or not answer.strip() or "no output produced" in out or quota or not review:
        # a model quota is a plain failure: only a Codex account limit counts as a chain limit (takes_over=limit),
        # as in the replaced codex-review; otherwise "Gemini did not answer" would read "Gemini limited"
        res.kind = "fail"
        say(ctx.prefix, tr(f"{model_name(block)} — нет ревью (код {rc}): ", f"{model_name(block)} — no review (exit {rc}): ")
            + head_bytes(out, 300))
        return res
    res.ok, res.text = True, answer
    return res


def secret_in_change(target: Target) -> str | None:
    """The first secret file in the reviewed change. The hook checks paths in arguments, but git show/diff print the
    whole patch: a committed .env would reach Antigravity inside it. The same masks as for the gemini engine (the
    hooks' is_secret and secret_file of revo --auto). A change git cannot list is not checked: agy's own git
    show/diff of it fail the same way (and the legacy wrapper ran agy there too)."""
    from . import gemini            # here: gemini -> auto -> config -> engines is an import cycle
    from ..auto import secret_file
    try:
        files, new, _, _ = gemini._changes(target, git_root())
    except gemini.ContextError:
        return None
    is_secret = gemini._hook_is_secret()
    return next((p for p in files + new if is_secret(p) or secret_file(p)), None)


def _hook_error() -> str | None:
    from .. import hooks   # here rather than at the top: hooks -> config -> engines is an import cycle
    st = hooks.status(check=True)
    return None if st["ok"] else st["message"]


def run(block, target: Target, ctx) -> Result:
    """When the model asks for a command outside the allowed ones, headless agy aborts the whole run without an
    answer ("no output produced … "command" permission"). Command choice is random: one retry with the same model."""
    if BLOCKED:
        say(ctx.prefix, f"{model_name(block)}: {blocked_message()}")
        return Result(ok=False, rc=1, raw=blocked_message(), kind="fail")
    from .. import hooks   # here rather than at the top: hooks -> config -> engines is an import cycle
    st = hooks.status(check=True)   # with a test call: a failing hook lets agy's calls through
    if not st["ok"]:
        # without the hook the Gemini reviewer reads files outside the repository (SECURITY.md): do not start it
        say(ctx.prefix, tr(f"{model_name(block)} не запущен: ", f"{model_name(block)} not started: ")
            + f"{st['message']} (revo doctor; revo hook install)")
        return Result(ok=False, rc=1, raw=st["message"], kind="fail")
    secret = secret_in_change(target)
    if secret:
        why = tr(f"в изменении секретный файл ({secret}) — agy не запущен",
                 f"the change has a secret file ({secret}) — agy not started")
        say(ctx.prefix, f"{model_name(block)}: {why}")
        return Result(ok=False, rc=1, raw=why, kind="fail")
    for name in st["stale"]:
        say(ctx.prefix, tr(f"в {hooks.registry_path()} запись {name} — устаревший хук ревью",
                           f"entry {name} in {hooks.registry_path()} — stale review hook"))
    if target.hard:
        say(ctx.prefix, tr("у Gemini нет состязательного режима — обычное ревью", "Gemini has no adversarial mode — regular review"))
    res = _once(block, target, ctx)
    if res.ok or res.stopped or "permission" not in res.raw:
        return res
    # the hook is checked again: it may have been removed or replaced during the first run
    e = _hook_error()
    if e:
        say(ctx.prefix, tr(f"{model_name(block)} — повтор не запущен: ", f"{model_name(block)} — no retry: ") + e)
        return res
    say(ctx.prefix, tr(f"{model_name(block)} — отклонена команда вне разрешённых, повтор",
                       f"{model_name(block)} — a command outside the allowed ones was refused, retrying"))
    return _once(block, target, ctx)
