"""Claude Code (`claude -p`), read-only: plan mode, a tool allowlist and the review hook."""
from __future__ import annotations

import json
import os
import shlex
import sys

from ..i18n import tr
from ..target import Target, answer_format, hard_task
from .base import (DEFAULT_MODEL, REVIEW_FORMAT, Result, capture_reviewer, git_root, head_bytes, reviewer_env, say,
                   timeout_message)

NAME = "claude"
DISPLAY = "Claude"
VENDOR = "Claude Code"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
HARD = True
# Claude Code has no model list to ask without reading its token (revo reads no secrets), so the list is built in.
# The aliases (fable, opus, sonnet, haiku) are resolved by Claude Code to the latest model of that family: they follow
# new releases without a revo update (checked 14.11.2026: `--model fable` answered as claude-fable-5-2).
MODELS = ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-1",
          "fable", "opus", "sonnet", "haiku")

ALLOWED = ("Read Glob Bash(git diff:*) Bash(git show:*) Bash(git log:*) Bash(git status:*) Bash(git blame:*) "
           "Bash(git grep:*) Bash(rg:*)")
# The allowlist above checks only the start of a command and does not limit paths: the reviewer read files outside
# the repository through Read and `git diff --no-index`. The hook narrows it to the repository root (SECURITY.md).
# Grep is replaced with rg / git grep: the hook checks how they walk directories.
HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "hookscripts",
                    "claude-review-hook.py")


def settings(root: str) -> str:
    """--settings for one run: a PreToolUse hook on every tool, the repository root as its argument.
    "|| exit 2": for Claude a hook that did not start or crashed is a non-blocking error (the tool runs unchecked);
    exit 2 is a blocking one. disableAllHooks: false keeps user settings from disabling the hook (the --settings
    layer wins); --setting-sources user cuts off the reviewed repository's project and local settings."""
    cmd = " ".join(shlex.quote(a) for a in (sys.executable, "-I", HOOK, root)) + " || exit 2"
    return json.dumps({"disableAllHooks": False,
                       "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": cmd}]}]}})


def model_name(block) -> str:
    return block.model


def task(target: Target) -> str:
    if target.hard:
        t = hard_task(target)
    else:
        t = tr(f"Сделай код-ревью: {target.what()}, в этом репозитории. Посмотри нужный контекст файлов. Ищи только "
               "реальные ошибки: логика, регрессии против прежнего поведения (сравни со старым кодом через git show / "
               "git log -p), SQL и экранирование, кодировки, крайние случаи, безопасность. Правила проекта — AGENTS.md, "
               "если есть. Стиль и пожелания не нужны. Ничего не меняй.",
               f"Review the code: {target.what()}, in this repository. Read the file context you need. Look only for "
               "real bugs: logic, regressions against the previous behaviour (compare with the old code via git show / "
               "git log -p), SQL and escaping, encodings, edge cases, security. Project rules — AGENTS.md, if present. "
               "No style remarks or wishes. Change nothing.")
    return f"{t} {answer_format()}"


def argv(block, target: Target) -> list[str]:
    model = [] if block.model == DEFAULT_MODEL else ["--model", block.model]
    return ["claude", "-p", task(target), *model, "--effort", block.effort,
            "--permission-mode", "plan", "--allowedTools", ALLOWED, "--disallowedTools", "Edit Write NotebookEdit",
            "--setting-sources", "user", "--settings", settings(git_root())]


def run(block, target: Target, ctx) -> Result:
    # without the hook (or the shared parser next to it) the reviewer would read the whole disk: do not start at all
    missing = [p for p in (HOOK, os.path.join(os.path.dirname(HOOK), "agy-review-hook.py")) if not os.path.isfile(p)]
    if missing:
        say(ctx.prefix, tr(f"{block.model} — нет ревью: не найден хук только-чтения {missing[0]}",
                           f"{block.model} — no review: read-only hook {missing[0]} not found"))
        return Result(ok=False, rc=2, kind="fail")
    rc, out, stopped = capture_reviewer(argv(block, target), env=reviewer_env(), timeout=ctx.review_timeout)
    if stopped:
        if stopped == "timeout":
            say(ctx.prefix, timeout_message(block.model, ctx.review_timeout))
        return Result(ok=False, rc=rc, raw=out, kind="fail")
    # an answer without review format (refusal, limit, cut-off) is not a review
    if rc != 0 or not REVIEW_FORMAT.search(out):
        say(ctx.prefix, tr(f"{block.model} — нет ревью (код {rc}): ", f"{block.model} — no review (exit {rc}): ")
            + head_bytes(out, 300))
        return Result(ok=False, rc=rc, raw=out, kind="fail")
    return Result(ok=True, rc=rc, raw=out, text=out)
