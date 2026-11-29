"""The `revo` CLI. The same code also runs as codex-review and agy-review: the wrappers set REVO_AS."""
from __future__ import annotations

import dataclasses
import difflib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback

from . import __version__, auto, chain, config, githook, hooks, models, rule, state, stats
from .config import Block, ConfigError
from .engines import ENGINES, agy, claude
from .engines import base
from .engines.base import DEFAULT_MODEL, NO_ISSUES, kill_reviewers
from .i18n import tr
from .target import Target, parse


def usage() -> str:
    return tr("""revo [--json] [--hard] [<коммит> | --base <ветка>]   ревью (по умолчанию — незакоммиченные изменения)
revo --auto [--json] [--min 1|2] [--hard] [--base <коммит>]   после коммита: уровень ревью считает revo (0 — без
                                             ревью, 1 — лёгкое, 2 — полное), от последнего ревью до HEAD
revo level [--json] [--min 1|2] [--hard] [--base <коммит>]    только расчёт уровня: причины, долг, секреты
revo hook pre-push [--yes]                   git-хук: push ждёт нужного ревью (без --yes — показать)
revo rule [--yes [AGENTS.md|CLAUDE.md]]      правило для агента: показать / дописать в файл проекта
revo accept <коммит>                         историю до коммита считать проверенной без ревью (в терминале, y/N)
revo ls [--json]                             цепочка: № / вкл / id / роль / движок / модель / effort / подхватывает / лимит
revo on N | off N | up N | down N            включить, выключить, поднять, опустить блок
revo set N model=… effort=… takes_over=… role=…   правка блока (effort проверяется по движку;
                                             role=required — обязательный, fallback — запасной;
                                             project=<id>|- — проект Google Cloud блока vertex)
revo add <engine> <model> <effort>           новый блок в конец, выключенный, запасной
revo apply [--check] < операции.json         правка цепочки операциями (для GUI, docs/json.md)
revo status [--json] | reset [движок]        лимиты; сброс
revo engines [--json] | version [--json]     движки (effort, модели, CLI); версия и схемы JSON
revo models [--refresh] [--json]             списки моделей у провайдеров (старше суток, без модели цепочки — старше часа, или --refresh — заново)
revo dry [цель]                              кого и в каком порядке вызовет, без запуска
revo trust | untrust                         применять .revolver.json этого репозитория (до правки файла) / нет
revo init [--yes]                            новая цепочка из установленных CLI (модель default; без --yes — показать)
revo rounds [N]                              сколько прогонов ревью на коммит (умолч. 2): показать / задать
revo stats [--json] [--days N] [--all]       ревью по журналу --auto: уровни, модели, отказы, 429, время, токены
revo missing [ask|note]                      обязательный без ревью: ждать вашего решения / коммит с примечанием
revo doctor [--json]                         готова ли цепочка: конфиг, CLI, хуки ревьюеров (1 — есть проблемы)
revo hook install [--yes]                    хук ревью agy (agy отключён) в ~/.gemini/config/hooks.json (без --yes — показать)
Язык: REVO_LANG=ru|en > lang в chain.json > LANG. Коды: 0 — ревью есть за каждого обязательного; 1 — ревью не
выполнено, решение за вами; 3 — ревью неполное (revo missing); 2 — ошибка запуска или проверки; 4 — конфиг
изменился (base не совпал); 5 — конфиг занят другой правкой; 6 — в коммитах секрет (--auto, level, pre-push).""",
              """revo [--json] [--hard] [<commit> | --base <branch>]   review (default: uncommitted changes)
revo --auto [--json] [--min 1|2] [--hard] [--base <commit>]   after a commit: revo picks the review level (0 — none,
                                             1 — light, 2 — full), from the last review up to HEAD
revo level [--json] [--min 1|2] [--hard] [--base <commit>]    the level only: reasons, debt, secrets
revo hook pre-push [--yes]                   git hook: a push waits for the needed review (without --yes — preview)
revo rule [--yes [AGENTS.md|CLAUDE.md]]      the agent rule: print / append to the project file
revo accept <commit>                         count the history up to the commit as reviewed (in a terminal, y/N)
revo ls [--json]                             chain: # / on / id / role / engine / model / effort / takes over / limit
revo on N | off N | up N | down N            enable, disable, move a block up or down
revo set N model=… effort=… takes_over=… role=…   edit a block (effort is checked per engine;
                                             role=required or fallback; project=<id>|- — the Google
                                             Cloud project of a vertex block)
revo add <engine> <model> <effort>           append a new disabled fallback block
revo apply [--check] < ops.json              edit the chain with operations (for GUIs, docs/json.md)
revo status [--json] | reset [engine]        limits; reset
revo engines [--json] | version [--json]     engines (efforts, models, CLI); version and JSON schemas
revo models [--refresh] [--json]             model lists from the providers (fetched when older than a day, an hour if a chain model is missing, or --refresh)
revo dry [target]                            who would be called and in which order, without running
revo trust | untrust                         apply this repo's .revolver.json (until the file changes) / stop
revo init [--yes]                            new chain from installed CLIs (model default; without --yes — preview)
revo rounds [N]                              review rounds per commit (default 2): show / set
revo stats [--json] [--days N] [--all]       reviews from the --auto journal: levels, models, failures, 429, time, tokens
revo missing [ask|note]                      required block without a review: the commit waits / commit with a note
revo doctor [--json]                         is the chain ready: config, CLIs, reviewer hooks (1 — problems)
revo hook install [--yes]                    agy review hook (agy is disabled) in ~/.gemini/config/hooks.json (without --yes — preview)
Language: REVO_LANG=ru|en > lang in chain.json > LANG. Exit codes: 0 — a review for every required block;
1 — no review, your call; 3 — incomplete review (revo missing); 2 — launch or validation error; 4 — config changed
(base mismatch); 5 — config busy; 6 — a secret in the commits (--auto, level, pre-push).""")


SUBCOMMANDS = {"ls", "on", "off", "up", "down", "set", "add", "apply", "status", "reset", "engines", "version",
               "dry", "trust", "untrust", "doctor", "hook", "rounds", "missing", "init", "help", "level", "pre-push",
               "rule", "accept", "models", "stats"}
JSON_CMDS = {"ls", "status", "engines", "version", "dry", "doctor", "apply", "level", "models", "stats"}
# schema of every --json (docs/json.md): compatible new fields keep the number. 2: required and fallback blocks
# (several reviews per run), apply add/remove
SCHEMA = 2
# engine CLIs are looked up here too: a GUI started from Finder has no PATH from ~/.zshrc
BIN_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")


class Usage(ConfigError):
    def __init__(self, msg: str, code: str = "usage", **kw):
        super().__init__(msg, code, **kw)


def err(prefix: str, msg: str) -> None:
    print(f"{prefix}: {msg}", file=sys.stderr, flush=True)


def is_git() -> bool:
    return subprocess.run(["git", "rev-parse", "--git-dir"], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def not_git() -> ConfigError:
    return ConfigError(tr(f"не git-репозиторий: {os.getcwd()}", f"not a git repository: {os.getcwd()}"), "not_git")


def no_args(cmd: str, rest: list[str]) -> None:
    # extra arguments are an error rather than silently ignored
    if rest:
        raise Usage(tr(f"revo {cmd}: лишние аргументы {' '.join(rest)}", f"revo {cmd}: unexpected arguments {' '.join(rest)}"))


def emit_json(obj) -> None:
    print(json.dumps({"schema": SCHEMA, **obj}, ensure_ascii=False, indent=2))


def fail(prefix: str, e: ConfigError, as_json: bool) -> int:
    err(prefix, str(e))
    if as_json:
        emit_json({"ok": False, "error": e.to_json()})
    return e.exit


ISSUE = re.compile(r"^[ \t*#>-]*(\d+)[.)]\s+(.+)$", re.M)
# the stock `codex review` lists findings as "- [P2] title — path:lines", not numbered
CODEX_FINDING = re.compile(r"^[ \t]*[-*][ \t]+\[P\d\]", re.M)


def review_verdict(text: str) -> str:
    """issues — a numbered finding; clean — «Замечаний нет»/"No issues found" and no findings; unknown — neither.
    One rule for --json and the journal (revo stats)."""
    return "issues" if ISSUE.search(text) else ("clean" if NO_ISSUES.search(text) else "unknown")


def _review_json(win: chain.Attempt | None) -> dict:
    text = win.result.text if win else ""
    issues = [m.group(2).strip() for m in ISSUE.finditer(text)] if win else []
    verdict = review_verdict(text) if win else None
    return {"reviewer": ({**config.block_dict(win.block), "full_model": win.block.full_model()} if win else None),
            "verdict": verdict, "issues": issues, "review": text, "log": win.result.log if win else None}


def _attempts_json(attempts: list[chain.Attempt]) -> list[dict]:
    return [{"id": a.block.id, "engine": a.block.engine, "model": a.block.full_model(),
             "outcome": a.outcome, "rc": a.rc, "limit_until": a.until,
             "output_tail": (a.result.raw[-400:] if a.result and not a.result.ok else None)}
            for a in attempts]


def run_json(run: chain.Run, target: Target, code: int, prefix: str, missing_review: str) -> dict:
    """Top-level reviewer/verdict/issues/review/log are the first review (with one required block, the only one);
    reviews has one entry per required block."""
    return {
        "ok": run.ok, "exit": code, "status": run.status,
        "target": {"kind": target.kind, "ref": target.ref, "hard": target.hard},
        **_review_json(run.winner),
        "label": f"[{prefix}: {run.label}]" if run.status != "none" else run.label,
        "missing": [c.required.id for c in run.missing], "missing_review": missing_review,
        "reviews": [{"required": c.required.id, "ok": c.ok, **_review_json(c.winner), "label": c.label,
                     "attempts": _attempts_json(c.attempts)} for c in run.covers],
        "attempts": _attempts_json(run.attempts),
    }


def review_ctx(prefix: str, loaded) -> chain.Ctx:
    r = loaded.auto
    return chain.Ctx(prefix, loaded.limit_max_wait, exclude=tuple(r["exclude"]), keep=tuple(r["force2"] + r["min1"]),
                     review_timeout=loaded.review_timeout)


def missing_tail(missing_review: str) -> str:
    """What the agent does with a commit when a required block got no review: wait (ask) or a note (note). A wrapper
    may set the waiting words (REVO_FAIL_NOTE)."""
    if missing_review == "note":
        return tr("коммит с примечанием об этом", "commit with a note about it")
    return os.environ.get("REVO_FAIL_NOTE") or tr("решение за вами", "your call")


def review(args: list[str], as_json: bool, prefix: str) -> int:
    if not is_git():
        raise not_git()
    target = parse(args)
    loaded = config.load()
    blocks = loaded.blocks
    if not any(b.on for b in blocks):
        raise ConfigError(tr("в цепочке нет включённых блоков (revo ls, revo on N)",
                             "no enabled blocks in the chain (revo ls, revo on N)"), "no_enabled_blocks")
    if loaded.repo_ignored:
        err(prefix, tr(f"{loaded.repo_ignored} не доверен — не применён (revo trust, чтобы применять)",
                       f"{loaded.repo_ignored} is not trusted — ignored (revo trust to apply it)"))
    # the reviewed repository set the chain itself: say so in stderr and in the line for the commit message
    repo_chain = loaded.chain_from == config.repo_path()
    if repo_chain:
        err(prefix, tr(f"цепочка из {loaded.chain_from}, а не из глобального конфига",
                       f"chain from {loaded.chain_from}, not from the global config"))
    config.check_required(blocks)
    run = chain.run_chain(blocks, target, review_ctx(prefix, loaded))
    return finish(run, target, loaded, prefix, as_json, repo_chain)


def finish(run: chain.Run, target: Target, loaded: config.Loaded, prefix: str, as_json: bool, repo_chain: bool,
           wrap=None, extra: dict | None = None) -> int:
    """Output of a review run and its exit code. wrap(label, status) decorates the label (revo --auto adds the level
    in front) before the incomplete-review tail; extra goes into the JSON answer."""
    missing_review = loaded.data.get("missing_review", "ask")
    if run.status != "none" and repo_chain:
        run.label += tr("; цепочка из .revolver.json репозитория", "; chain from the repo's .revolver.json")
    if wrap:
        run.label = wrap(run.label, run.status)
    if run.status == "partial":
        # the line goes into the commit message: who gave no review and what to do with the commit
        run.label += f" — {missing_tail(missing_review)}"
    # 0: every required block reviewed; 3: some of them (docs/SPEC-stage3-chain.md §2); 1: none
    code = {"complete": 0, "partial": 3, "none": 1}[run.status]
    if as_json:
        emit_json({**run_json(run, target, code, prefix, missing_review), **(extra or {})})
    elif run.status != "none":
        several = len(run.covers) > 1
        for c in run.covers:
            if c.ok:
                if several:
                    print(tr(f"— ревью {chain.who(c.winner.block, target)} —",
                             f"— review by {chain.who(c.winner.block, target)} —"))
                print(c.winner.result.text)
                if several:
                    print()
        print(f"[{prefix}: {run.label}]")
    if run.status == "partial":
        err(prefix, tr("ревью неполное: ", "incomplete review: ") + "; ".join(c.label for c in run.missing)
            + f" — {missing_tail(missing_review)}")
    elif run.status == "none":
        # without a single review the commit always waits (the note option is only for an incomplete review); a
        # wrapper may set the tail of the failure line (REVO_FAIL_NOTE), otherwise it is neutral
        err(prefix, f"{run.label} — {missing_tail('ask')}")
    return code


# --- revo --auto: the level from the commits (docs/SPEC-stage4-auto.md) ---

AUTO_USAGE = "revo --auto | level [--min 1|2] [--hard] [--base <commit>]"
SECRET_EXIT = 6


def parse_auto(args: list[str]) -> tuple[int, bool, str | None]:
    min_level, hard, base = 0, False, None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--min" and i + 1 < len(args) and args[i + 1] in ("1", "2"):
            min_level, i = int(args[i + 1]), i + 2
        elif a == "--hard":
            hard, i = True, i + 1
        elif a == "--base" and i + 1 < len(args):
            base, i = args[i + 1], i + 2
        else:
            raise Usage(AUTO_USAGE)
    return min_level, hard, base


def assess_head(loaded: config.Loaded, min_level: int, hard: bool, base_arg: str | None) -> auto.Assessment:
    head = auto.rev("HEAD")
    if not head:
        raise ConfigError(tr("в репозитории ещё нет коммитов", "the repository has no commits yet"), "no_commits")
    if base_arg:
        base = auto.rev(base_arg)
        if not base or not auto.is_ancestor(base, head):
            raise Usage(tr(f"--base {base_arg}: нужен коммит, который есть в истории HEAD",
                           f"--base {base_arg}: must be a commit in the history of HEAD"))
        source = "arg"
    else:
        base, source = auto.anchor(head)
    return auto.assess(auto.commits(base, head), loaded, base, head, source, min_level, hard)


def level_text(a: auto.Assessment) -> str:
    s = tr(f"уровень {a.level}", f"level {a.level}")
    if a.reasons:
        s += f" ({a.summary()})"
    return s


def base_text(a: auto.Assessment) -> str:
    return {"journal": tr("последнее ревью из журнала", "the last review in the journal"),
            "upstream": tr("upstream (запушенное не смотрится)", "upstream (pushed commits are not looked at)"),
            "parent": tr("родитель HEAD — в журнале ревью нет", "the parent of HEAD — no review in the journal"),
            "root": tr("с первого коммита", "from the first commit"),
            "arg": "--base"}.get(a.base_source, a.base_source)


def zero_text(a: auto.Assessment) -> str:
    d = a.debt
    return tr(f"уровень 0 — без ревью: {len(a.commits)} коммит(ов), {a.lines} строк; долг {d['commits']}/"
              f"{d['max_commits']} коммитов, {d['lines']}/{d['max_lines']} строк",
              f"level 0 — no review: {len(a.commits)} commit(s), {a.lines} lines; debt {d['commits']}/"
              f"{d['max_commits']} commits, {d['lines']}/{d['max_lines']} lines")


def secret_line(a: auto.Assessment) -> str:
    return tr(f"найден секрет — {auto.secrets_text(a)} — не пушить; убрать из истории — решение за вами",
              f"secret found — {auto.secrets_text(a)} — do not push; removing it from history is your call")


def light_chain(blocks: list[Block]) -> list[Block]:
    """Level 1: the first enabled required block (effort medium where the engine has it) and the fallbacks; the
    other required blocks are off."""
    out, seen = [], False
    for b in blocks:
        if b.on and b.role == "required":
            if seen:
                b = dataclasses.replace(b, on=False)
            else:
                seen = True
                # medium only where this model takes it (the provider's list, revo models): a level the provider
                # refuses is a failure of the required block, not a limit — no fallback would take over
                if "medium" in models.efforts_for(b.engine, b.model):
                    b = dataclasses.replace(b, effort="medium")
        out.append(b)
    return out


def blocks_summary(run: chain.Run) -> list[dict]:
    """Telemetry of one review for the journal (revo stats): who ran, how it ended, how long, tokens. No review
    text: the journal is never trimmed and may outlive the repository."""
    out = []
    for at in run.attempts:
        r = at.result
        verdict = None
        if at.outcome == "ok" and r is not None:
            verdict = review_verdict(r.text or "")
            # journal only: --json keeps its documented verdict; for stats a codex finding is a finding
            if verdict != "issues" and CODEX_FINDING.search(r.text or ""):
                verdict = "issues"
        out.append({"id": at.block.id, "engine": at.block.engine, "model": at.block.full_model(),
                    "effort": at.block.effort, "outcome": at.outcome, "too_big": bool(r and r.too_big),
                    "duration_s": None if at.duration is None else round(at.duration, 1),
                    "http_attempts": list(r.http_attempts) if r else [], "verdict": verdict,
                    "tokens": dict(r.tokens) if r and r.tokens else None})
    return out


def auto_review(args: list[str], as_json: bool, prefix: str) -> int:
    if not is_git():
        raise not_git()
    min_level, hard, base_arg = parse_auto(args)
    loaded = config.load()
    a = assess_head(loaded, min_level, hard, base_arg)
    info = {"auto": a.json()}
    if a.generated:
        err(prefix, auto.generated_text(a))
    if subprocess.run(["git", "diff", "--quiet", "HEAD", "--"], stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode == 1:
        err(prefix, tr("незакоммиченные изменения в ревью не входят — сначала коммит",
                       "uncommitted changes are not part of the review — commit first"))
    if a.secrets:
        line = secret_line(a)
        auto.record(auto.entry(a, loaded, "auto", SECRET_EXIT, False, line))
        err(prefix, line)
        if as_json:
            emit_json({"ok": False, "exit": SECRET_EXIT, "status": "secret", "label": f"[{prefix}: {line}]", **info})
        else:
            print(f"[{prefix}: {line}]")
        return SECRET_EXIT
    if not a.commits:
        line = tr("новых коммитов нет — ревьюить нечего", "no new commits — nothing to review")
        if as_json:
            emit_json({"ok": True, "exit": 0, "status": "nothing", "label": f"[{prefix}: {line}]", **info})
        else:
            print(f"[{prefix}: {line}]")
        return 0
    if a.level == 0:
        line = zero_text(a)
        auto.record(auto.entry(a, loaded, "auto", 0, False, line))
        if as_json:
            emit_json({"ok": True, "exit": 0, "status": "skipped", "label": f"[{prefix}: {line}]", **info})
        else:
            print(f"[{prefix}: {line}]")
        return 0
    blocks = light_chain(loaded.blocks) if a.level == 1 else loaded.blocks
    if not any(b.on for b in blocks):
        raise ConfigError(tr("в цепочке нет включённых блоков (revo ls, revo on N)",
                             "no enabled blocks in the chain (revo ls, revo on N)"), "no_enabled_blocks")
    config.check_required(blocks)
    if loaded.repo_ignored:
        err(prefix, tr(f"{loaded.repo_ignored} не доверен — не применён, уровень не ниже 2",
                       f"{loaded.repo_ignored} is not trusted — ignored, level at least 2"))
    repo_chain = loaded.chain_from == config.repo_path()
    if a.base is None and len(a.commits) > 1:
        # from the root: a reviewer sees a diff against a commit, so the root commit itself is not reviewed and the
        # journal must not claim it (the covered range starts after it; pre-push judges it on its own)
        a.base = a.commits[0]
        err(prefix, tr("первый коммит репозитория в ревью не входит — ревьюер видит изменения после него",
                       "the repository's first commit is not part of the review — the reviewer sees the changes after it"))
    target = Target("base", a.base, a.hard) if a.base else Target("commit", a.head, a.hard)
    say_level = level_text(a)
    err(prefix, say_level + tr(f"; диапазон {target.human()}, коммитов: {len(a.commits)}",
                               f"; range {target.human()}, commits: {len(a.commits)}"))
    run = chain.run_chain(blocks, target, review_ctx(prefix, loaded))
    rounds = tr("прогонов: 1", "rounds: 1") if a.level == 1 else tr(
        f"прогонов: до {loaded.data.get('review_rounds', 2)}", f"rounds: up to {loaded.data.get('review_rounds', 2)}")

    def wrap(label: str, status: str) -> str:
        return f"{say_level} — {label}" + (f"; {rounds}" if status != "none" else "")

    # a reviewer reads up to the current HEAD (codex --base even up to the working tree). Commits on top of the
    # assessed head only widen what it saw: the review covers the assessed range (the journal keeps a.head), the new
    # commits go to the next review. A switched branch or a rebase (a.head is no longer on HEAD's history) means it
    # did not see the assessed range — it covers nothing
    now = auto.rev("HEAD")
    moved = now != a.head and not (now and auto.is_ancestor(a.head, now))
    moved_msg = tr(f"HEAD сменился во время ревью (было {a.head[:12]}) — ревью не засчитано, повторите revo --auto",
                   f"HEAD moved during the review (was {a.head[:12]}) — the review does not count, run revo --auto again")
    if moved:
        info = {**info, "ok": False, "exit": 1, "head_moved": True}

        def wrap(label: str, status: str, _w=wrap) -> str:   # noqa: F811 — the same label, then the refusal
            return f"{_w(label, status)} — {moved_msg}"
    code = finish(run, target, loaded, prefix, as_json, repo_chain, wrap, info)
    if moved:
        err(prefix, moved_msg)
        code = 1
    # only a review for every required block covers the range; the pre-push hook and the next anchor rely on it
    auto.record(auto.entry(a, loaded, "auto", code, code == 0, run.label, blocks_summary(run), moved))
    return code


def cmd_level(rest: list[str], as_json: bool) -> int:
    if not is_git():
        raise not_git()
    min_level, hard, base_arg = parse_auto(rest)
    loaded = config.load()
    a = assess_head(loaded, min_level, hard, base_arg)
    code = SECRET_EXIT if a.secrets else 0
    if a.secrets:
        line = secret_line(a)
    elif not a.commits:
        line = tr("новых коммитов нет", "no new commits")
    elif a.level == 0:
        line = zero_text(a)
    else:
        line = level_text(a) + (tr(", состязательное", ", adversarial") if a.hard else "")
    if as_json:
        emit_json({"ok": not a.secrets, "exit": code, "label": f"[revo: {line}]", **a.json()})
        return code
    rng = f"{a.base[:12]}..{a.head[:12]}" if a.base else a.head[:12]
    print(tr(f"диапазон: {rng} — коммитов {len(a.commits)}, строк {a.lines}, файлов {a.files}; база: {base_text(a)}",
             f"range: {rng} — {len(a.commits)} commits, {a.lines} lines, {a.files} files; base: {base_text(a)}"))
    for r in sorted(a.reasons, key=lambda r: (-r.level, -r.hard)):
        print(f"  {r.level}{'+hard' if r.hard else ''}  {r.text}")
    for s in a.secrets:
        where = auto.safe(f"{s['path']}:{s['line']}" if s.get("line") else s["path"])
        print(tr(f"  секрет  {where} ({s['kind']}, {s['commit'][:12]})", f"  secret  {where} ({s['kind']}, {s['commit'][:12]})"))
    print(f"[revo: {line}]")
    return code


def _push_base(base: str | None, tip: str, todo: list[tuple[str, list[str]]]) -> str | None:
    """The base to record for an allowed level-0 push: one whose range to tip holds every let-through commit under
    tip, not only the anchor's range. Pushed commits can start before the anchor (a first push with no journal and
    no upstream: the anchor is tip's parent); recording that anchor would drop them from the debt.
    A range is all a record can say. When the wider range also holds a commit a review already covered, that commit
    goes to review again with the next --auto: a review too many, never a let-through commit missing from the debt
    (a level must not come out lower than the spec says)."""
    if base is None:
        return None
    mine = {c: ps for c, ps in todo if auto.is_ancestor(c, tip)}
    bases = {base}
    for c, ps in mine.items():
        if not ps:
            return None   # a root commit was let through: the range starts at the root
        bases.update(p for p in ps if p not in mine)
    if len(bases) == 1:
        return base
    return auto.git("merge-base", "--octopus", *sorted(bases), ok_codes=(0, 1)).strip() or None


def cmd_prepush(rest: list[str]) -> int:
    """git pre-push: stdin lines "<local ref> <local sha> <remote ref> <remote sha>". The pushed commits that no
    review with exit 0 covered must be level 0 within the debt; no network, no reviewers."""
    loaded = config.load()
    pushed: dict[str, list[str]] = {}
    debt: dict[str, list[str]] = {}
    ranges: list[tuple[str | None, str]] = []
    refs: list[tuple[str, str]] = []   # (local ref, its tip) of every pushed ref
    for line in sys.stdin:
        parts = line.split()
        if len(parts) != 4 or auto.null_sha(parts[1]):
            continue   # a deleted ref pushes no commits
        lsha, rsha = parts[1], parts[3]
        if not auto.null_sha(rsha) and auto.rev(rsha):
            rng = [f"{rsha}..{lsha}"]
        else:   # a new branch, or the remote tip is unknown here: what no remote-tracking ref has
            rng = [lsha, "--not", "--remotes"]
        for c, ps in auto.rev_list(*rng):
            pushed.setdefault(c, ps)
        # the unreviewed range as revo --auto sees it: level-0 commits pushed earlier still count in the debt, so
        # pushing one note at a time does not dodge the debt limit
        tip = auto.rev(lsha)
        if tip:
            base, _ = auto.anchor(tip, parts[0])
            ranges.append((base, tip))
            refs.append((parts[0], tip))
            for c, ps in auto.commits(base, tip):
                debt.setdefault(c, ps)
    if not auto.uncovered(list(pushed.items())):
        return 0
    todo = auto.uncovered(list({**debt, **pushed}.items()))
    head = todo[-1][0]
    a = auto.assess(todo, loaded, None, head, "push")
    if a.secrets:
        err("revo pre-push", secret_line(a))
        return SECRET_EXIT
    if a.level == 0:
        # the allowed unreviewed range stays in the journal with its original base: after the push the upstream
        # moves, and without this record the next anchor would start after these commits, resetting the debt
        for base, tip in ranges:
            auto.record({**auto.entry(a, loaded, "push", 0, False), "base": _push_base(base, tip, todo), "head": tip})
        err("revo pre-push", tr(f"{len(todo)} коммит(ов) уровня 0 без ревью — в пределах долга",
                                f"{len(todo)} level 0 commit(s) without a review — within the debt"))
        return 0
    err("revo pre-push", tr(f"push остановлен: {len(todo)} коммит(ов) без ревью, нужен {level_text(a)} — "
                            "запустите revo --auto",
                            f"push stopped: {len(todo)} commit(s) without a review, {level_text(a)} needed — "
                            "run revo --auto"))
    head = auto.rev("HEAD")
    for c, ps in todo:
        if not ps and c != head and head and auto.is_ancestor(c, head):
            # revo --auto (it works on HEAD) never covers a root commit with commits after it (a reviewer sees a
            # diff against a commit): without this hint the user would loop between "run revo --auto" and "nothing
            # to review". A root that is HEAD itself (the only commit) is reviewed by --auto as a commit; a root of
            # another branch is not in HEAD's history — revo accept would refuse it, --auto on that branch reviews it
            err("revo pre-push", tr(f"первый коммит {c[:12]} ревью не покрывает (ревьюер видит дифф против коммита) — "
                                    f"принять его без ревью может только пользователь: revo accept {c[:12]} в терминале",
                                    f"the first commit {c[:12]} is never covered by a review (a reviewer sees a diff "
                                    f"against a commit) — only the user can accept it: revo accept {c[:12]} in a "
                                    "terminal"))
    todo_set = {c for c, _ in todo}
    for ref, tip in refs:
        if head and auto.is_ancestor(tip, head):
            continue
        if not any(auto.is_ancestor(c, tip) for c in todo_set):
            continue   # this ref brings no unreviewed commit
        # revo --auto reviews HEAD only: from another branch it answers "nothing to review" and the push is
        # refused again
        # a tag or a sha is not a branch: git switch takes it only with --detach
        name = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        switch = f"git switch {name}" if ref.startswith("refs/heads/") else f"git switch --detach {tip[:12]}"
        err("revo pre-push", tr(f"{name} — не текущая ветка, revo --auto ревьюит HEAD: {switch}, затем revo --auto",
                                f"{name} is not the current branch, revo --auto reviews HEAD: {switch}, then "
                                "revo --auto"))
    return 1


ACCEPT_ASSESS_MAX = 200   # more not yet covered commits are only counted: two git calls per commit


def cmd_accept(rest: list[str]) -> int:
    """revo accept <commit>: the history up to the commit counts as covered without a review — the user's decision
    (docs/SPEC-stage4-auto.md §8), so only in a terminal after y/N, like revo trust. It changes what pre-push
    sees as covered, not where revo --auto starts."""
    if len(rest) != 1 or rest[0].startswith("-"):
        raise Usage("revo accept <commit>")
    if not is_git():
        raise not_git()
    head = auto.rev("HEAD")
    x = auto.rev(rest[0])
    if not x or not head or not auto.is_ancestor(x, head):
        raise Usage(tr(f"revo accept {rest[0]}: нужен коммит из истории HEAD",
                       f"revo accept {rest[0]}: must be a commit in the history of HEAD"))
    if auto.git("rev-parse", "--is-shallow-repository").strip() == "true":
        # the record covers every ancestor of the commit: after git fetch --unshallow it would silently take in
        # commits nobody was shown
        raise ConfigError(tr("revo accept в shallow-клоне — нет: сначала git fetch --unshallow",
                             "revo accept in a shallow clone is refused: git fetch --unshallow first"), "shallow")
    todo = auto.uncovered(auto.commits(None, x))
    if not todo:
        print(tr(f"история до {x[:12]} уже покрыта — нечего принимать",
                 f"the history up to {x[:12]} is already covered — nothing to accept"))
        return 0
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ConfigError(tr("revo accept — только в терминале: покажет, что принимается без ревью, и спросит y/N",
                             "revo accept needs a terminal: it shows what is accepted without a review and asks y/N"),
                          "needs_tty")
    print(tr(f"принять без ревью историю до {x[:12]}: непокрытых коммитов {len(todo)} "
             f"(с {todo[0][0][:12]} по {todo[-1][0][:12]})",
             f"accept the history up to {x[:12]} without a review: {len(todo)} commit(s) not covered "
             f"(from {todo[0][0][:12]} to {todo[-1][0][:12]})"))
    if len(todo) <= ACCEPT_ASSESS_MAX:
        a = auto.assess(todo, config.load(), None, x, "accept")
        print(tr(f"по ним: {level_text(a)}", f"their level: {level_text(a)}") if a.reasons
              else tr("по ним: уровень 0", "their level: 0"))
        if a.secrets:
            print(tr(f"ВНИМАНИЕ: секреты в принимаемой истории — {auto.secrets_text(a)}; push их отправит",
                     f"WARNING: secrets in the accepted history — {auto.secrets_text(a)}; a push will send them"))
    else:
        print(tr(f"больше {ACCEPT_ASSESS_MAX} коммитов — уровень и секреты не проверялись",
                 f"over {ACCEPT_ASSESS_MAX} commits — level and secrets not checked"))
    try:
        answer = input(tr("Принять как есть? [y/N] ", "Accept as is? [y/N] "))
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes", "д", "да"):
        print(tr("не принято — ничего не записано", "not accepted — nothing written"))
        return 1
    auto.record({"kind": "accept", "repo": auto.git("rev-parse", "--show-toplevel").strip(), "base": None,
                 "head": x, "commits": len(todo), "level": None, "exit": 0, "covered": True,
                 "label": tr("принято без ревью (revo accept)", "accepted without a review (revo accept)")})
    print(tr(f"принято: история до {x[:12]} считается покрытой", f"accepted: the history up to {x[:12]} counts as covered"))
    return 0


def cmd_rule(rest: list[str]) -> int:
    if not rest:
        print(rule.text(), end="")
        print(tr("дописать в файл проекта: revo rule --yes [AGENTS.md|CLAUDE.md]",
                 "append to the project file: revo rule --yes [AGENTS.md|CLAUDE.md]"))
        return 0
    if rest[0] != "--yes" or len(rest) > 2:
        raise Usage("revo rule [--yes [AGENTS.md|CLAUDE.md]]")
    if not is_git():
        raise not_git()
    p = rule.target(rest[1] if len(rest) == 2 else None)
    r = rule.append(p)
    if not r["added"]:
        print(tr(f"правило уже есть в {p}", f"the rule is already in {p}"))
        return 0
    for s in rule.text().splitlines():
        print(f"+ {s}")
    print(tr(f"дописано в {p}; бэкап: {r['backup'] or 'не нужен — файла не было'}",
             f"appended to {p}; backup: {r['backup'] or 'not needed — there was no file'}"))
    return 0


def show_trust_diff(p: str, raw: bytes) -> None:
    safe = auto.safe   # the file comes from the repository: control characters could fake the terminal output
    new = raw.decode("utf-8", "replace").splitlines()
    old = config.trusted_copy(p)
    if old is None:
        print(tr("доверенной копии нет — файл целиком:", "no trusted copy — the whole file:"))
        for s in new:
            print("+ " + safe(s))
        return
    print(tr("изменения с последнего доверия:", "changes since it was last trusted:"))
    for s in difflib.unified_diff(old.decode("utf-8", "replace").splitlines(), new,
                                  tr("доверенная копия", "trusted copy"), p, lineterm=""):
        print(safe(s))


# --- agy-review: the older Argon/Flash logic and exit 3; only for the wrapper, hence always in Russian ---

ARGON = "gemini-4-argon-high"
FLASH = "gemini-3.8-flash-high"


def changed_files(target: Target) -> list[str]:
    def out(*cmd):
        p = subprocess.run(["git", *cmd], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return p.stdout.decode("utf-8", "replace").splitlines()
    if target.kind == "uncommitted":
        return out("diff", "HEAD", "--name-only") + out("ls-files", "--others", "--exclude-standard")
    if target.kind == "range":
        return out("diff", "--name-only", target.ref)
    return out("show", "--name-only", "--format=", target.ref)


def agy_block(bid: str, full: str, role: str) -> Block:
    model, effort = agy.split_model(full)
    return Block(bid, "agy", model, effort or "high", True, "any_fail", role)


def agy_review(args: list[str], as_json: bool) -> int:
    prefix = "agy-review"
    if agy.BLOCKED:
        # not exit 3 ("Gemini skipped, go on"): the wrapper must not look like a working reviewer.
        # Raised, so that --json still gets its error object (main -> fail)
        raise ConfigError(agy.blocked_message(), "agy_disabled", exit=1)
    if not is_git():
        raise not_git()
    # as the old agy-review: no arguments, <commit> or <base>..<branch>; it has no --hard
    target = Target("uncommitted") if not args else parse(args[:1], allow_range=True)
    primary = os.environ.get("AGY_MODEL") or ARGON
    fallback = os.environ.get("AGY_FALLBACK_MODEL") or FLASH
    # Only documents (.md/.txt/.rst): Flash first, Argon as the fallback. Argon has its own small weekly quota,
    # kept for code. An explicit AGY_MODEL keeps the order.
    files = [f for f in changed_files(target) if f]
    if not os.environ.get("AGY_MODEL") and files and all(re.search(r"\.(md|txt|rst)$", f) for f in files):
        primary, fallback = fallback, ARGON
        err(prefix, f"изменены только документы — {primary}, запасная {fallback}")
    blocks = [agy_block("primary", primary, "required")]
    # fallback equal to the primary (how codex-review calls it on a Codex limit): no second run
    if fallback != primary:
        blocks.append(agy_block("fallback", fallback, "fallback"))
    run = chain.run_chain(blocks, target, chain.Ctx(prefix, 1800))
    code = 0 if run.ok else 3
    if as_json:
        emit_json(run_json(run, target, code, prefix, "ask"))
    elif run.ok:
        print(run.winner.result.text)
        print(f"[{prefix}: {run.label}]")
    if not run.ok:
        # Exit 3 is neither "clean" (0) nor a breakage (1/2): the Gemini review is skipped
        err(prefix, f"РЕВЬЮ GEMINI ПРОПУЩЕНО — не ответили {primary} и {fallback}; ответ Google — в строках выше")
    return code


# --- chain management ---

def ls_json(loaded: config.Loaded) -> dict:
    """Config (chain, what apply edits) and state separately; where the effective chain comes from."""
    lim = state.all_limits()
    repo = config.repo_path()
    if loaded.env:
        source = "env"
    elif loaded.chain_from == repo:
        source = "repo"
    else:
        source = "global" if loaded.chain_from == config.global_path() else "defaults"

    def st(blocks: list[dict]) -> dict:
        # by id of its own chain: in chain and effective one id may belong to blocks of different engines;
        # account is the CLI account directory; always null until revo supports several accounts
        out = {}
        for b in blocks:
            v = lim.get(b["engine"])
            out[b["id"]] = {"limit_until": v["until"] if v else None, "active": bool(v),
                            "limit_source": v.get("source", "revo") if v else None, "account": None}
        return out

    return {"ok": True, "config_path": config.global_path(), "state_path": state.path(), "config_rev": loaded.rev,
            "source": source, "env": loaded.env, "repo_path": repo if repo in loaded.sources else None,
            "repo_ignored": loaded.repo_ignored,
            "chain": config.chain_json(loaded.global_data["chain"]),
            "effective": config.chain_json(loaded.data["chain"]),
            # lang is not in the defaults: null means the language comes from the environment
            "settings": {k: loaded.global_data.get(k) for k in config.SETTINGS},
            "effective_settings": {k: loaded.data.get(k) for k in config.SETTINGS},
            "state": st(loaded.global_data["chain"]), "effective_state": st(loaded.data["chain"])}


def cmd_ls(as_json: bool) -> int:
    loaded = config.load()
    if as_json:
        emit_json(ls_json(loaded))
        return 0
    lim = state.all_limits()
    rows = [tuple(tr("№ вкл id роль движок модель effort подхватывает лимит",
                     "# on id role engine model effort takes_over limit").split())]
    for i, b in enumerate(loaded.blocks, 1):
        till = (lim.get(b.engine) or {}).get("until")
        role = tr("обязательный", "required") if b.role == "required" else tr("запасной", "fallback")
        rows.append((str(i), tr("да", "yes") if b.on else tr("нет", "no"), b.id, role, b.engine, b.full_model(),
                     b.effort, b.takes_over,
                     tr(f"до {chain.fmt_till(till)}", f"until {chain.fmt_till(till)}") if till else "—"))
    widths = [max(len(r[c]) for r in rows) for c in range(len(rows[0]))]
    for r in rows:
        print("  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip())
    saved = models.load()
    for b in loaded.blocks:
        if b.project:
            print(tr(f"{b.id}: проект Google Cloud {b.project}", f"{b.id}: Google Cloud project {b.project}"))
        if models.unavailable(ENGINES[b.engine], [(b.model, b.project)], saved):
            print(tr(f"{b.id}: модели {b.model} нет в списке провайдера (revo models) — ревью с ней может не пройти",
                     f"{b.id}: model {b.model} is not in the provider's list (revo models) — a review may fail"))
    print(tr(f"\nпрогонов ревью на коммит: {loaded.data['review_rounds']} (revo rounds N)",
             f"\nreview rounds per commit: {loaded.data['review_rounds']} (revo rounds N)"))
    print(tr("обязательный без ревью: ", "required block without a review: ")
          + (tr("коммит с примечанием", "commit with a note") if loaded.data["missing_review"] == "note"
             else tr("коммит ждёт решения", "the commit waits for your call")) + " (revo missing ask|note)")
    print(tr("конфиг: ", "config: ") + " > ".join(reversed(loaded.sources)))
    if loaded.chain_from not in (config.global_path(), config.defaults_label()):
        print(tr(f"цепочка из {loaded.chain_from}; on/off/up/down/set/add правят {config.global_path()}",
                 f"chain from {loaded.chain_from}; on/off/up/down/set/add edit {config.global_path()}"))
    if loaded.repo_ignored:
        print(tr(f"{loaded.repo_ignored} не доверен — не применён (revo trust)",
                 f"{loaded.repo_ignored} is not trusted — ignored (revo trust)"))
    return 0


def find_cli(name: str, fixed: bool = True) -> str | None:
    """Only looks for the file, the CLI is not run; relative PATH entries (an empty one means ".") are skipped.
    fixed adds BIN_DIRS (for a GUI); doctor searches without them: a review calls the CLI by name, i.e. via PATH."""
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(d)]
    return shutil.which(name, path=os.pathsep.join(dirs + ([os.path.expanduser(d) for d in BIN_DIRS] if fixed else [])))


def cmd_doctor(as_json: bool) -> int:
    """Is the chain ready: config, CLIs of enabled engines, reviewer hooks. Exit 0: all fine, 1: problems."""
    checks = []

    def check(name: str, ok: bool, detail: str, code: str = "ok") -> None:
        checks.append({"name": name, "ok": ok, "code": "ok" if ok else code, "detail": detail})

    try:
        loaded = config.load()
    except ConfigError as e:
        loaded = None
        check("config", False, str(e), e.code)
    if loaded:
        check("config", True, " > ".join(reversed(loaded.sources)))
        if loaded.repo_ignored:
            check("trust", True, tr(f"{loaded.repo_ignored} не доверен — не применён (revo trust)",
                                    f"{loaded.repo_ignored} is not trusted — ignored (revo trust)"))
        engines = list(dict.fromkeys(b.engine for b in loaded.blocks if b.on))
        if not engines:
            check("chain", False, tr("включённых блоков нет — ревью не запустится (revo on N)",
                                     "no enabled blocks — no review will run (revo on N)"), "no_enabled_blocks")
        else:
            try:
                config.check_required(loaded.blocks)
            except ConfigError as e:
                check("chain", False, str(e), e.code)
        saved = models.load()
        for b in loaded.blocks:
            if b.on and models.unavailable(ENGINES[b.engine], [(b.model, b.project)], saved):
                when = time.strftime("%d.%m.%Y", time.localtime(saved[b.engine]["fetched_at"]))
                check(f"model:{b.id}", False, tr(f"{b.engine} {b.model}: нет в списке провайдера от {when} — другая "
                                                 "модель (revo set) или revo models --refresh",
                                                 f"{b.engine} {b.model}: not in the provider's list of {when} — "
                                                 "another model (revo set) or revo models --refresh"),
                      "model_unavailable")
        for e in engines:
            if getattr(ENGINES[e], "BLOCKED", False):
                # an enabled blocked engine never reviews, whatever is installed: not "all fine". An extra row, the
                # usual cli:/hook: rows stay (schema 2 clients look them up by name)
                check(f"engine:{e}", False, agy.blocked_message(), "agy_disabled")
            if hasattr(ENGINES[e], "ready"):
                ok, detail = ENGINES[e].ready()
                name = getattr(ENGINES[e], "READY_CHECK", "key")
                check(f"{name}:{e}", ok, detail, f"{name}_missing")
                continue
            path = find_cli(e, fixed=False)
            check(f"cli:{e}", path is not None, path or tr(f"{e} не найден в PATH", f"{e} not found in PATH"),
                  "cli_missing")
        if "agy" in engines:
            st = hooks.status()
            check("hook:agy", st["ok"], st["message"] + ("" if st["ok"] else " — revo hook install"), st["code"])
            # with a bad hook the stale entries are already named in its message
            for name in st["stale"] if st["ok"] else []:
                check(f"hook:agy:{name}", True, tr(f"запись {name} в {hooks.registry_path()} — устаревший хук, можно убрать",
                                                   f"entry {name} in {hooks.registry_path()} — stale hook, can be removed"))
        if "claude" in engines:
            missing = [p for p in (claude.HOOK, hooks.SRC) if not os.path.isfile(p)]
            check("hook:claude", not missing, tr("нет ", "missing ") + ", ".join(missing) if missing else claude.HOOK,
                  "hook_source_missing")
    healthy = all(c["ok"] for c in checks)
    if as_json:
        emit_json({"ok": True, "healthy": healthy, "checks": checks})
    else:
        for c in checks:
            print(f"{'ok  ' if c['ok'] else tr('НЕТ ', 'NO  ')} {c['name']}: {c['detail']}")
        print(tr("всё готово", "all set") if healthy else tr("есть проблемы — см. НЕТ", "problems found — see NO"))
    return 0 if healthy else 1


def cmd_prepush_hook(yes: bool) -> int:
    if not is_git():
        raise not_git()
    p = githook.plan()
    if p["same"]:
        print(tr(f"хук pre-push уже установлен: {p['dest']}", f"pre-push hook already installed: {p['dest']}"))
        return 0
    if p["ours"]:
        print(tr(f"будет: обновить {p['dest']}", f"plan: update {p['dest']}"))
    elif p["exists"]:
        print(tr(f"будет: прежний {p['dest']} → {p['prev']} (вызывается первым, с тем же вводом), новый хук revo",
                 f"plan: the existing {p['dest']} → {p['prev']} (runs first, same input), a new revo hook"))
    else:
        print(tr(f"будет: новый хук {p['dest']}", f"plan: a new hook {p['dest']}"))
    if p["inside_worktree"]:
        print(tr(f"внимание: каталог хуков {p['dir']} внутри репозитория (core.hooksPath) — файл будет виден в git",
                 f"note: the hooks directory {p['dir']} is inside the repository (core.hooksPath) — git will see the file"))
    if not yes:
        print(tr("ничего не записано — повторите с --yes", "nothing written — repeat with --yes"))
        return 0
    githook.install()
    print(tr(f"установлено: {p['dest']}", f"installed: {p['dest']}"))
    return 0


def cmd_hook(rest: list[str]) -> int:
    if rest and rest[0] == "pre-push" and not set(rest[1:]) - {"--yes"}:
        return cmd_prepush_hook("--yes" in rest)
    if not rest or rest[0] != "install" or set(rest[1:]) - {"--yes"}:
        raise Usage("revo hook install [--yes] | revo hook pre-push [--yes]")
    st = hooks.status()
    if st["ok"]:
        print(tr(f"хук agy уже установлен: {st['hook']}", f"agy hook already installed: {st['hook']}"))
        return 0
    if st["code"] in ("hook_source_missing", "registry_invalid"):
        raise ConfigError(st["message"], st["code"])   # nothing to install or an unreadable registry: no --yes offer
    p = hooks.plan()
    print(tr(f"{st['message']}\nбудет: копия {hooks.SRC} → {p['dest']}\n"
             f"запись «{p['entry']}» в {p['registry']} (прежний файл — в бэкап рядом):",
             f"{st['message']}\nplan: copy {hooks.SRC} → {p['dest']}\n"
             f"entry \"{p['entry']}\" in {p['registry']} (the old file is backed up next to it):"))
    print(json.dumps({p['entry']: p['value']}, ensure_ascii=False, indent=2))
    if "--yes" not in rest:
        print(tr("ничего не записано — повторите с --yes", "nothing written — repeat with --yes"))
        return 0
    r = hooks.install()
    print(tr(f"установлено; бэкап: {r['backup'] or 'не нужен — реестра не было'}",
             f"installed; backup: {r['backup'] or 'not needed — there was no registry'}"))
    for name in r["stale"]:
        print(tr(f"запись {name} — устаревший хук ревью; revo её не трогает",
                 f"entry {name} — stale review hook; revo leaves it alone"))
    return 0


def cmd_trust(on: bool) -> int:
    p = config.repo_path()
    if not p:
        raise not_git()
    if not on:
        config.trust(p, False)
        print(tr(f"доверие снято: {p}", f"no longer trusted: {p}"))
        return 0
    raw = config.read_repo_file(p)
    config.check_layer(p, raw)   # a broken file is refused before any question
    if config.is_trusted(p, raw):
        print(tr(f"уже доверен: {p} — файл не менялся", f"already trusted: {p} — the file has not changed"))
        return 0
    # trust is the user's decision, shown the change: an agent's shell has no terminal (docs/SPEC-stage4-auto.md §5)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ConfigError(tr("revo trust — только в терминале: покажет изменения файла и спросит y/N",
                             "revo trust needs a terminal: it shows the file's changes and asks y/N"), "needs_tty")
    show_trust_diff(p, raw)
    try:
        answer = input(tr("Доверять этому файлу? [y/N] ", "Trust this file? [y/N] "))
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes", "д", "да"):
        print(tr("не доверено — ничего не записано", "not trusted — nothing written"))
        return 1
    layer = config.trust(p, True, raw)
    print(tr(f"доверено: {p} — до первой правки файла", f"trusted: {p} — until the file changes"))
    for i, b in enumerate(layer.get("chain") or [], 1):
        print(f"  {i}. {b['id']}: {b['engine']} {b['model']} effort {b['effort']}"
              f"{'' if b.get('on', True) else tr(', выкл', ', off')}")
    # block fields are checked by validate (only "._-", letters, digits); other field names are shown escaped:
    # control characters from a repository file could fake the terminal output
    rest = sorted(set(layer) - {"chain"})
    if rest:
        print(tr("  и поля: ", "  and fields: ") + ", ".join(json.dumps(k) for k in rest))
    return 0


def _index(ids: list[str], n: str) -> int:
    if not n.isdigit() or not 1 <= int(n) <= len(ids):
        raise Usage(tr(f"номер блока — от 1 до {len(ids)} (revo ls)", f"block number: 1 to {len(ids)} (revo ls)"),
                    "unknown_block")
    return int(n) - 1


def cmd_edit(cmd: str, rest: list[str]) -> int:
    if cmd == "add":
        if len(rest) != 3:
            raise Usage("revo add <engine> <model> <effort>")
        engine, model, effort = rest
        if engine not in ENGINES:
            raise ConfigError(tr(f"движок {engine!r}, известны {', '.join(ENGINES)}",
                                 f"engine {engine!r}, known: {', '.join(ENGINES)}"), "unknown_engine",
                              field="engine", value=engine)
        config.check_effort(engine, effort)

        def add(data: dict) -> None:
            # the same add as revo apply: roles written into the chain first, the new block a fallback — in a chain
            # with nothing else enabled a block without a role would be derived as required
            ids = {b["id"] for b in data["chain"]}
            bid, n = engine, 2
            while bid in ids:
                bid, n = f"{engine}{n}", n + 1
            config.apply_ops(data, {"add": [{"id": bid, "engine": engine, "model": model, "effort": effort,
                                             "on": False, "takes_over": "any_fail"}]})
        new, _, _ = config.change_global(add, None)
        i = len(new["chain"]) - 1
    else:
        # on/off/up/down/set are the same operations as revo apply; base is the config the block number was taken
        # from: an edit by another session in between gives exit 4 rather than an edit of the wrong block
        if not rest:
            raise Usage(f"revo {cmd} N")
        data, rev = config.read_global()
        ids = [b["id"] for b in data["chain"]]
        i = _index(ids, rest[0])
        bid, ops = ids[i], {}
        if cmd in ("on", "off"):
            no_args(cmd, rest[1:])
            ops["set"] = {bid: {"on": cmd == "on"}}
        elif cmd in ("up", "down"):
            no_args(cmd, rest[1:])
            j = i - 1 if cmd == "up" else i + 1
            if not 0 <= j < len(ids):
                raise Usage(tr("блок и так первый", "the block is already first") if cmd == "up"
                            else tr("блок и так последний", "the block is already last"))
            ids[i], ids[j] = ids[j], ids[i]
            ops["order"], i = ids, j
        elif cmd == "set":
            if len(rest) < 2:
                raise Usage("revo set N model=… effort=… takes_over=… role=… project=…")
            fields = {}
            for kv in rest[1:]:
                k, sep, v = kv.partition("=")
                if not sep or k not in ("model", "effort", "takes_over", "role", "project") or not v:
                    raise Usage(tr(f"{kv!r}: можно model=…, effort=…, takes_over=…, role=required|fallback, "
                                   "project=<id>|- (vertex)",
                                   f"{kv!r}: allowed model=…, effort=…, takes_over=…, role=required|fallback, "
                                   "project=<id>|- (vertex)"))
                # project=- removes the field: the project comes from REVO_VERTEX_PROJECT or gcloud again
                fields[k] = None if k == "project" and v == "-" else v
            ops["set"] = {bid: fields}
        new, _, _ = config.change_global(lambda d: config.apply_ops(d, ops), rev)
    b = config.chain_json(new["chain"])[i]
    role = tr("обязательный", "required") if b["role"] == "required" else tr("запасной", "fallback")
    proj = tr(f", проект {b['project']}", f", project {b['project']}") if b.get("project") else ""
    print(tr(f"{i + 1}. {b['id']}: {b['engine']} {b['model']} effort {b['effort']}{proj}, "
             f"{'вкл' if b['on'] else 'выкл'}, {role}, подхватывает {b['takes_over']} — {config.global_path()}",
             f"{i + 1}. {b['id']}: {b['engine']} {b['model']} effort {b['effort']}{proj}, "
             f"{'on' if b['on'] else 'off'}, {role}, takes over {b['takes_over']} — {config.global_path()}"))
    return 0


INIT_ORDER = ("codex", "claude") + (() if agy.BLOCKED else ("agy",))


def cmd_init(rest: list[str]) -> int:
    """A chain from the installed CLIs (via PATH, as a review calls them): model default, effort high, the first
    "-", the rest any_fail. Only for a new config; without --yes just a preview."""
    if set(rest) - {"--yes"}:
        raise Usage("revo init [--yes]")
    p = config.global_path()
    if os.path.exists(p):
        raise ConfigError(tr(f"{p} уже есть — revo ls; init только для нового конфига",
                             f"{p} already exists — revo ls; init is only for a new config"), "config_exists")
    found = [e for e in INIT_ORDER if find_cli(e, fixed=False)]
    if not found:
        raise ConfigError(tr(f"в PATH нет ни одного CLI ревьюера ({', '.join(INIT_ORDER)})",
                             f"no reviewer CLI in PATH ({', '.join(INIT_ORDER)})"), "cli_missing")
    chain = [{"id": e, "engine": e, "model": DEFAULT_MODEL, "effort": "high", "on": True,
              "takes_over": "-" if i == 0 else "any_fail"} for i, e in enumerate(found)]
    for i, b in enumerate(chain, 1):
        print(tr(f"{i}. {b['id']}: {b['engine']} модель {b['model']} (CLI выберет сам), effort {b['effort']}, "
                 f"{'первым' if i == 1 else 'при любом отказе до него'}",
                 f"{i}. {b['id']}: {b['engine']} model {b['model']} (the CLI picks), effort {b['effort']}, "
                 f"{'first' if i == 1 else 'after any failure before it'}"))
    missing = [e for e in INIT_ORDER if e not in found]
    if missing:
        print(tr("не найдены: ", "not found: ") + ", ".join(missing))
    if "agy" in found and not hooks.status()["ok"]:
        print(tr("для agy нужен хук ревью: revo hook install (без него Gemini не запускается)",
                 "agy needs the review hook: revo hook install (Gemini does not run without it)"))
    if "--yes" not in rest:
        print(tr(f"ничего не записано — повторите с --yes, конфиг: {p}",
                 f"nothing written — repeat with --yes, config: {p}"))
        return 0
    _, rev, _ = config.change_global(lambda d: d.update(chain=chain), "defaults")
    # the chain equals the defaults: change_global writes no file, none is needed
    print(tr(f"записано: {p}", f"written: {p}") if rev != "defaults"
          else tr("совпадает со встроенными умолчаниями — файл не нужен", "same as the built-in defaults — no file needed"))
    print(tr("агент зовёт revo только по правилу проекта: revo rule", "an agent calls revo only by a project rule: revo rule"))
    return 0


STATS_USAGE = "revo stats [--json] [--days N] [--all]"


def cmd_stats(rest: list[str], as_json: bool) -> int:
    """Review telemetry from the --auto journals: this repository, or every one with --all. Files only."""
    days, all_repos, i = stats.DAYS_DEFAULT, False, 0
    while i < len(rest):
        if rest[i] == "--all":
            all_repos, i = True, i + 1
        elif rest[i] == "--days" and i + 1 < len(rest) and rest[i + 1].isdigit() and int(rest[i + 1]) >= 1:
            days, i = int(rest[i + 1]), i + 2
        else:
            raise Usage(STATS_USAGE)
    if not all_repos and not is_git():
        raise not_git()
    d = stats.collect(all_repos, days)
    if as_json:
        emit_json({"ok": True, **d})
    else:
        print(stats.text(d))
    return 0


def cmd_rounds(rest: list[str]) -> int:
    """Review rounds per commit: without an argument show it, with a number write it (the same path as apply)."""
    if not rest:
        print(config.load().data["review_rounds"])
        return 0
    if len(rest) != 1 or not rest[0].isdigit():
        raise Usage(tr(f"revo rounds [N] — N от 1 до {config.ROUNDS_MAX}", f"revo rounds [N] — N from 1 to {config.ROUNDS_MAX}"))
    data, rev = config.read_global()
    config.change_global(lambda d: config.apply_ops(d, {"settings": {"review_rounds": int(rest[0])}}), rev)
    print(tr(f"прогонов ревью на коммит: {int(rest[0])} — {config.global_path()}",
             f"review rounds per commit: {int(rest[0])} — {config.global_path()}"))
    return 0


def cmd_missing(rest: list[str]) -> int:
    """A required block without a review: ask (the commit waits) or note (commit with a note). Without an argument
    show it, with one write it (the same path as apply)."""
    if not rest:
        print(config.load().data["missing_review"])
        return 0
    if len(rest) != 1 or rest[0] not in config.MISSING_REVIEW:
        raise Usage("revo missing [ask|note]")
    data, rev = config.read_global()
    config.change_global(lambda d: config.apply_ops(d, {"settings": {"missing_review": rest[0]}}), rev)
    print(tr(f"обязательный без ревью: {rest[0]} — {config.global_path()}",
             f"required block without a review: {rest[0]} — {config.global_path()}"))
    return 0


def cmd_apply(rest: list[str]) -> int:
    if set(rest) - {"--check"}:
        raise Usage(tr("revo apply [--check] < операции.json", "revo apply [--check] < ops.json"))
    check = "--check" in rest
    try:
        ops = json.loads(sys.stdin.read())
    except ValueError as e:
        raise ConfigError(f"stdin: {e}", "invalid_json")
    if not isinstance(ops, dict):
        raise ConfigError(tr("stdin: ожидался объект JSON", "stdin: a JSON object expected"), "invalid_json")
    if ops.get("schema") != SCHEMA:
        raise ConfigError(tr(f"schema {ops.get('schema')!r} не поддерживается, нужна {SCHEMA}",
                             f"schema {ops.get('schema')!r} is not supported, {SCHEMA} required"), "unsupported_schema",
                          field="schema", value=ops.get("schema"))
    if not isinstance(ops.get("base"), str):
        raise ConfigError(tr("нет base — config_rev из revo ls --json", "no base — take config_rev from revo ls --json"),
                          "missing_field", field="base")
    new, rev, diff = config.change_global(lambda d: config.apply_ops(d, ops), ops["base"], write=not check)
    emit_json({"ok": True, "check": check, "config_rev": rev, "chain": config.chain_json(new["chain"]),
               "diff": diff})
    return 0


def cmd_status(as_json: bool) -> int:
    lim = state.all_limits()
    if as_json:
        emit_json({"ok": True, "state_path": state.path(),
                   "limits": {k: {"until": v["until"], "reason": v.get("reason"), "seen_at": v.get("seen_at"),
                                  "source": v.get("source", "revo")} for k, v in lim.items()}})
        return 0
    if not lim:
        print(tr("действующих лимитов нет", "no active limits"))
    for k, v in lim.items():
        t = chain.fmt_till(v["until"])
        line = tr(f"{k}: в лимите до {t}", f"{k}: limited until {t}")
        print(f"{line} — {v['reason']}" if v.get("reason") else line)
    return 0


def cmd_engines(as_json: bool) -> int:
    rows, notes = [], []
    saved = models.load()   # lists fetched earlier by `revo models`: a file, no network
    try:
        blocks = config.load().blocks
    except ConfigError:
        blocks = []   # a broken config is reported by ls/doctor; the engine list does not depend on it
    for m in ENGINES.values():
        # an engine without a CLI: installed means "has its key", path stays null
        ready = m.ready() if hasattr(m, "ready") else None
        path = None if ready else find_cli(m.NAME)
        mm = models.merged(m, saved)
        rows.append({"name": m.NAME, "display": m.DISPLAY, "vendor": m.VENDOR, "efforts": list(m.EFFORTS),
                     "models": [DEFAULT_MODEL, *mm["models"]], "discovered": mm["discovered"],
                     "model_efforts": mm["model_efforts"], "models_fetched_at": mm["models_fetched_at"],
                     "default_efforts": mm["default_efforts"], "unusable": mm["unusable"],
                     "unavailable": models.unavailable(m, [(b.model, b.project) for b in blocks if b.engine == m.NAME],
                                                       saved),
                     "custom_model": True, "model_pattern": config.MODEL_RE.pattern, "hard": m.HARD,
                     "installed": ready[0] if ready else path is not None, "path": path,
                     "block_fields": list(getattr(m, "BLOCK_OPTIONS", ()))})
        if "project" in rows[-1]["block_fields"]:
            # a picker: the projects saved by `revo models`, and the pattern a typed id must match
            rows[-1]["projects"] = mm["projects"]
            rows[-1]["project_pattern"] = m.PROJECT_RE.pattern
        notes.append(ready[1] if ready else path or tr("CLI не найден", "CLI not found"))
    if as_json:
        emit_json({"ok": True, "engines": rows, "takes_over": list(config.TAKES_OVER), "roles": list(config.ROLES),
                   "takes_over_by_role": {"required": ["-"], "fallback": ["limit", "any_fail"]},
                   "missing_review": list(config.MISSING_REVIEW)})
        return 0
    for r, note in zip(rows, notes):
        print(tr(f"{r['name']}: effort {'/'.join(r['efforts'])}; модели {', '.join(r['models'])} или своя; {note}",
                 f"{r['name']}: effort {'/'.join(r['efforts'])}; models {', '.join(r['models'])} or your own; {note}"))
    return 0


def cmd_models(rest: list[str], as_json: bool) -> int:
    """Fetch the model lists from the providers (the only command besides a review that goes to the network for
    them): those older than a day, or all with --refresh. Exit 0 even when some engine failed: its saved list stays,
    the status says why. No model is called and nothing is billed."""
    force = "--refresh" in rest
    no_args("models", [a for a in rest if a != "--refresh"])
    # the project of the chain's vertex block (an enabled one first): the list is the one that project is served
    try:
        chain_blocks = config.read_global()[0]["chain"]
    except ConfigError:
        chain_blocks = []
    # the block is picked first (enabled before disabled), then its project: a block without one asks where its
    # review would go (REVO_VERTEX_PROJECT, gcloud), not in some disabled block's project
    pinned = {}
    for b in sorted(chain_blocks, key=lambda b: not b.get("on", True)):
        if b.get("engine") not in pinned:
            pinned[b.get("engine")] = b.get("project")
    # (model, project) of the enabled blocks: a saved list lacking one is fetched again sooner (models.RECHECK)
    wanted = {}
    for b in chain_blocks:
        if b.get("on", True) and isinstance(b.get("model"), str):
            wanted.setdefault(b.get("engine"), []).append((b["model"], b.get("project")))
    res = models.refresh(force, lambda name: find_cli(name, fixed=False), pinned, wanted=wanted)
    saved = models.load()
    rows = {}
    for name, r in res.items():
        mm = models.merged(ENGINES[name], saved)
        rows[name] = {**r, "fetched_at": mm["models_fetched_at"],
                      "models": [x["id"] for x in saved.get(name, {}).get("models", [])],
                      "discovered": mm["discovered"]}
        if "project" in getattr(ENGINES[name], "BLOCK_OPTIONS", ()):
            rows[name]["projects"] = mm["projects"]
    if as_json:
        emit_json({"ok": True, "engines": rows})
        return 0
    for name, r in rows.items():
        st = {"fresh": tr("свежий", "fresh"), "refreshed": tr("обновлён", "refreshed"),
              "failed": tr("не обновлён", "not refreshed"), "skipped": tr("пропущен", "skipped")}[r["status"]]
        line = f"{name}: {st}"
        if r["error"]:
            line += f" ({r['error']['message']})"
        if r["models"]:
            line += tr("; модели: ", "; models: ") + ", ".join(r["models"])
        if r["discovered"]:
            line += tr("; новые (ревью ещё не было): ", "; new (no review yet): ") + ", ".join(r["discovered"])
        print(line)
    return 0


def cmd_reset(rest: list[str]) -> int:
    key = rest[0] if rest else None
    no_args("reset", rest[1:])
    gone = state.reset(key)
    print(tr(f"сброшено: {', '.join(gone)}", f"reset: {', '.join(gone)}") if gone
          else tr("сбрасывать нечего", "nothing to reset"))
    if (key in (None, "codex")) and state.until("codex"):
        print(tr(f"codex: лимит ещё виден в {state.legacy_path()} (legacy_codex_limit_file, его пишет прежний скрипт) — "
                 "сбросить можно только там",
                 f"codex: the limit is still visible in {state.legacy_path()} (legacy_codex_limit_file, written by the "
                 "old script) — it can only be reset there"))
    return 0


def cmd_dry(rest: list[str], as_json: bool) -> int:
    target = parse(rest)
    loaded = config.load()
    lim = state.all_limits()
    steps = chain.plan(loaded.blocks)
    if as_json:
        emit_json({"ok": True, "target": {"kind": target.kind, "ref": target.ref, "hard": target.hard},
                   "steps": [{"id": b.id, "engine": b.engine, "model": b.full_model(), "effort": b.effort,
                              "role": b.role, "when": cond, "argv": b.mod.argv(b, target),
                              "limit_until": (lim.get(b.engine) or {}).get("until")} for b, cond in steps]})
        return 0
    print(tr("цель: ", "target: ") + target.human() + (tr(", состязательное", ", adversarial") if target.hard else ""))
    for n, (b, cond) in enumerate(steps, 1):
        till = (lim.get(b.engine) or {}).get("until")
        note = ""
        if till:
            note = tr(f" — в лимите до {chain.fmt_till(till)}, ", f" — limited until {chain.fmt_till(till)}, ") + (
                tr("сначала спросим сервер, не снят ли", "the server is asked first whether it was lifted")
                if hasattr(b.mod, "available") else tr("будет пропущен", "will be skipped"))
        hard = tr(" (состязательного режима нет — обычное ревью)", " (no adversarial mode — regular review)") \
            if target.hard and not b.mod.HARD else ""
        # only a block with a pinned project gets the note: other lines stay as before (and as legacy has them)
        proj = tr(f", проект {b.project}", f", project {b.project}") if b.project else ""
        print(f"{n}. {b.id}: {b.engine} {b.full_model()} effort {b.effort}{proj} — {cond}{note}{hard}")
    if not steps:
        print(tr("включённых блоков нет", "no enabled blocks"))
    return 0


def _on_signal(signum, frame) -> None:
    """Reviewer CLIs run in their own process groups and no longer get the terminal's Ctrl+C or a SIGTERM sent to
    revo: base.cancel kills them. With worker threads alive (parallel required blocks) the run ends here at once, as
    an unhandled SIGTERM ended it before: the thread pool would wait on the way out for a gemini/vertex request or
    retry pause of up to 15 min. Without them the exception unwinds normally."""
    if not base.cancel(signum):
        return   # the main thread is starting a CLI: it stops it and raises right after registering it
    if any(t is not threading.main_thread() and t.is_alive() and not t.daemon for t in threading.enumerate()):
        # no message: a write to a full or reentered stderr could block or raise here and keep revo alive
        os._exit(130 if signum == signal.SIGINT else 128 + signum)
    base.raise_cancel()


def main(argv: list[str] | None = None) -> int:
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass   # not the main thread (revo used as a library): the caller owns the signals
    try:
        return _main(argv)
    finally:
        kill_reviewers()


def _main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    mode = os.environ.get("REVO_AS", "")
    prefix = mode or "revo"
    if args and args[0] in ("-h", "--help"):
        print(usage())
        return 0
    try:
        if mode == "agy-review":
            return agy_review(args, as_json)
        if args and args[0] in SUBCOMMANDS and not mode:
            cmd, rest = args[0], args[1:]
            if as_json and cmd not in JSON_CMDS:
                # these commands answer only in text: with --json a machine error before running, not text in stdout
                raise Usage(tr(f"revo {cmd} не отвечает JSON — без --json", f"revo {cmd} has no JSON output — drop --json"),
                            field="--json")
            if cmd in ("ls", "status", "engines", "version", "doctor", "help", "trust", "untrust"):
                no_args(cmd, rest)
            if cmd == "help":
                print(usage())
                return 0
            if cmd == "apply":
                as_json = True   # apply always answers in JSON, whatever the outcome
                return cmd_apply(rest)
            if cmd == "version":
                if as_json:
                    emit_json({"ok": True, "version": __version__, "schemas": [SCHEMA]})
                else:
                    print(f"revo {__version__}")
                return 0
            if cmd == "ls":
                return cmd_ls(as_json)
            if cmd == "status":
                return cmd_status(as_json)
            if cmd == "engines":
                return cmd_engines(as_json)
            if cmd == "models":
                return cmd_models(rest, as_json)
            if cmd == "reset":
                return cmd_reset(rest)
            if cmd == "rounds":
                return cmd_rounds(rest)
            if cmd == "stats":
                return cmd_stats(rest, as_json)
            if cmd == "missing":
                return cmd_missing(rest)
            if cmd == "init":
                return cmd_init(rest)
            if cmd == "doctor":
                return cmd_doctor(as_json)
            if cmd == "hook":
                return cmd_hook(rest)
            if cmd in ("trust", "untrust"):
                return cmd_trust(cmd == "trust")
            if cmd == "dry":
                return cmd_dry(rest, as_json)
            if cmd == "level":
                return cmd_level(rest, as_json)
            if cmd == "pre-push":
                return cmd_prepush(rest)
            if cmd == "rule":
                return cmd_rule(rest)
            if cmd == "accept":
                return cmd_accept(rest)
            return cmd_edit(cmd, rest)
        if args and args[0] == "--auto" and not mode:
            return auto_review(args[1:], as_json, prefix)
        return review(args, as_json, prefix)
    except ConfigError as e:
        return fail(prefix, e, as_json)
    except ValueError as e:
        return fail(prefix, ConfigError(str(e), "usage"), as_json)
    except Exception as e:  # noqa: BLE001 — JSON mode only: the client gets a machine error, not a broken parse
        if not as_json:
            raise
        traceback.print_exc()
        return fail(prefix, ConfigError(f"{type(e).__name__}: {e}", "internal"), as_json)
