"""Gemini through the Google Antigravity CLI (`agy -p`).

Read-only is enforced by --mode plan and by the review hook (revo hook install): with AGY_REVIEW=1 the hook gives
an explicit deny to any call outside the rules, so the run is not aborted. Headless mode silently rejects compound
commands (pipes, cd, &&, $(...)), so the prompt forbids them.
"""
from __future__ import annotations

import os
import re

from ..i18n import tr
from ..target import Target
from .base import DEFAULT_MODEL, REVIEW_FORMAT, Result, capture, head_bytes, reviewer_env, say

NAME = "agy"
# Antigravity must not be driven by third-party tools on consumer plans (Google's terms; an account was suspended for
# it). The engine never starts while BLOCKED: no config, wrapper or environment variable turns it back on — only a
# code change. The tests flip it in a copy of the tree to keep checking the chain logic. Gemini: the gemini engine.
BLOCKED = True


def blocked_message() -> str:
    return tr("agy отключён: Google запрещает вызывать Antigravity из сторонних программ (ToS) — используйте движок "
              "vertex (Vertex AI) или gemini (Gemini API)",
              "agy is disabled: Google forbids driving Antigravity from third-party tools (ToS) — use the gemini "
              "or vertex engine (Gemini API, Vertex AI)")

DISPLAY = "Gemini"
VENDOR = "Gemini"
EFFORTS = ("low", "medium", "high")
HARD = False
MODELS = ("gemini-3.8-flash", "gemini-4-argon")   # for the drop-down (revo engines); any other name is allowed

# a limit message is a short answer without signs of a review (in a real review "429" may be a line number)
QUOTA = re.compile(r"quota|rate.?limit|resource.?exhausted|exhausted|429|limit|too many requests|unknown model|"
                   r"not available|unavailable", re.I)
SUFFIX = re.compile(r"-(low|medium|high)$")


def model_name(block) -> str:
    """For agy the effort is a suffix of the model name; not repeated if the name already has it. The default model
    has no suffix: --model is not passed, and agy uses its own model with its own effort."""
    if block.model == DEFAULT_MODEL:
        return DEFAULT_MODEL
    return block.model if SUFFIX.search(block.model) else f"{block.model}-{block.effort}"


def split_model(full: str) -> tuple[str, str | None]:
    m = SUFFIX.search(full)
    return (full[:m.start()], m.group(1)) if m else (full, None)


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


def argv(block, target: Target) -> list[str]:
    model = [] if block.model == DEFAULT_MODEL else ["--model", model_name(block)]
    return ["agy", "-p", task(target), *model, "--mode", "plan",
            "--print-timeout", os.environ.get("AGY_TIMEOUT") or "900s"]


def _once(block, target: Target, ctx) -> Result:
    # stdin is left alone, as in the replaced agy-review
    rc, out = capture(argv(block, target), env=reviewer_env(AGY_REVIEW="1"), stdin_null=False)
    res = Result(ok=False, rc=rc, raw=out)
    review = REVIEW_FORMAT.search(out) is not None
    quota = len(out) < 600 and not review and QUOTA.search(out) is not None
    # An answer without review format is not a review. Once Flash handed the work to a subagent and returned only
    # "waiting for the subagent" with exit 0; without this check the empty answer counted as a passed review.
    if rc != 0 or not out or "no output produced" in out or quota or not review:
        # a model quota is a plain failure: only a Codex account limit counts as a chain limit (takes_over=limit),
        # as in the replaced codex-review; otherwise "Gemini did not answer" would read "Gemini limited"
        res.kind = "fail"
        say(ctx.prefix, tr(f"{model_name(block)} — нет ревью (код {rc}): ", f"{model_name(block)} — no review (exit {rc}): ")
            + head_bytes(out, 300))
        return res
    res.ok, res.text = True, out
    return res


def run(block, target: Target, ctx) -> Result:
    """When the model asks for a command outside the allowed ones, headless agy aborts the whole run without an
    answer ("no output produced … "command" permission"). Command choice is random: one retry with the same model."""
    if BLOCKED:
        say(ctx.prefix, f"{model_name(block)}: {blocked_message()}")
        return Result(ok=False, rc=1, raw=blocked_message(), kind="fail")
    from .. import hooks   # here rather than at the top: hooks -> config -> engines is an import cycle
    st = hooks.status()
    if not st["ok"]:
        # without the hook the Gemini reviewer reads files outside the repository (SECURITY.md): do not start it
        say(ctx.prefix, tr(f"{model_name(block)} не запущен: ", f"{model_name(block)} not started: ")
            + f"{st['message']} (revo doctor; revo hook install)")
        return Result(ok=False, rc=1, raw=st["message"], kind="fail")
    for name in st["stale"]:
        say(ctx.prefix, tr(f"в {hooks.registry_path()} запись {name} — устаревший хук ревью",
                           f"entry {name} in {hooks.registry_path()} — stale review hook"))
    if target.hard:
        say(ctx.prefix, tr("у Gemini нет состязательного режима — обычное ревью", "Gemini has no adversarial mode — regular review"))
    res = _once(block, target, ctx)
    if res.ok or "permission" not in res.raw:
        return res
    say(ctx.prefix, tr(f"{model_name(block)} — отклонена команда вне разрешённых, повтор",
                       f"{model_name(block)} — a command outside the allowed ones was refused, retrying"))
    return _once(block, target, ctx)
