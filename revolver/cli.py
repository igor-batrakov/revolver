"""The `revo` CLI. The same code also runs as codex-review and agy-review: the wrappers set REVO_AS."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import traceback

from . import __version__, chain, config, hooks, state
from .config import Block, ConfigError
from .engines import ENGINES, agy, claude
from .engines.base import DEFAULT_MODEL, NO_ISSUES
from .i18n import tr
from .target import Target, parse


def usage() -> str:
    return tr("""revo [--json] [--hard] [<коммит> | --base <ветка>]   ревью (по умолчанию — незакоммиченные изменения)
revo ls [--json]                             цепочка: № / вкл / движок / модель / effort / подхватывает / лимит
revo on N | off N | up N | down N            включить, выключить, поднять, опустить блок
revo set N model=… effort=… takes_over=… role=…   правка блока (effort проверяется по движку;
                                             role=required — обязательный, fallback — запасной)
revo add <engine> <model> <effort>           новый блок в конец, выключенный, запасной
revo apply [--check] < операции.json         правка цепочки операциями (для GUI, docs/json.md)
revo status [--json] | reset [движок]        лимиты; сброс
revo engines [--json] | version [--json]     движки (effort, модели, CLI); версия и схемы JSON
revo dry [цель]                              кого и в каком порядке вызовет, без запуска
revo trust | untrust                         применять .revolver.json этого репозитория (до правки файла) / нет
revo init [--yes]                            новая цепочка из установленных CLI (модель default; без --yes — показать)
revo rounds [N]                              сколько прогонов ревью на коммит (умолч. 2): показать / задать
revo missing [ask|note]                      обязательный без ревью: ждать вашего решения / коммит с примечанием
revo doctor [--json]                         готова ли цепочка: конфиг, CLI, хуки ревьюеров (1 — есть проблемы)
revo hook install [--yes]                    хук ревью для Gemini в ~/.gemini/config/hooks.json (без --yes — показать)
Язык: REVO_LANG=ru|en > lang в chain.json > LANG. Коды: 0 — ревью есть за каждого обязательного; 1 — ревью не
выполнено, решение за вами; 3 — ревью неполное (revo missing); 2 — ошибка запуска или проверки; 4 — конфиг
изменился (base не совпал); 5 — конфиг занят другой правкой.""",
              """revo [--json] [--hard] [<commit> | --base <branch>]   review (default: uncommitted changes)
revo ls [--json]                             chain: # / on / engine / model / effort / takes over / limit
revo on N | off N | up N | down N            enable, disable, move a block up or down
revo set N model=… effort=… takes_over=… role=…   edit a block (effort is checked per engine;
                                             role=required or fallback)
revo add <engine> <model> <effort>           append a new disabled fallback block
revo apply [--check] < ops.json              edit the chain with operations (for GUIs, docs/json.md)
revo status [--json] | reset [engine]        limits; reset
revo engines [--json] | version [--json]     engines (efforts, models, CLI); version and JSON schemas
revo dry [target]                            who would be called and in which order, without running
revo trust | untrust                         apply this repo's .revolver.json (until the file changes) / stop
revo init [--yes]                            new chain from installed CLIs (model default; without --yes — preview)
revo rounds [N]                              review rounds per commit (default 2): show / set
revo missing [ask|note]                      required block without a review: the commit waits / commit with a note
revo doctor [--json]                         is the chain ready: config, CLIs, reviewer hooks (1 — problems)
revo hook install [--yes]                    Gemini review hook in ~/.gemini/config/hooks.json (without --yes — preview)
Language: REVO_LANG=ru|en > lang in chain.json > LANG. Exit codes: 0 — a review for every required block;
1 — no review, your call; 3 — incomplete review (revo missing); 2 — launch or validation error; 4 — config changed
(base mismatch); 5 — config busy.""")


SUBCOMMANDS = {"ls", "on", "off", "up", "down", "set", "add", "apply", "status", "reset", "engines", "version",
               "dry", "trust", "untrust", "doctor", "hook", "rounds", "missing", "init", "help"}
JSON_CMDS = {"ls", "status", "engines", "version", "dry", "doctor", "apply"}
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


def _review_json(win: chain.Attempt | None) -> dict:
    text = win.result.text if win else ""
    issues = [m.group(2).strip() for m in ISSUE.finditer(text)] if win else []
    verdict = None
    if win:
        verdict = "issues" if issues else ("clean" if NO_ISSUES.search(text) else "unknown")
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
    run = chain.run_chain(blocks, target, chain.Ctx(prefix, loaded.limit_max_wait))
    missing_review = loaded.data.get("missing_review", "ask")
    if run.status != "none" and repo_chain:
        run.label += tr("; цепочка из .revolver.json репозитория", "; chain from the repo's .revolver.json")
    if run.status == "partial":
        # the line goes into the commit message: who gave no review and what to do with the commit
        run.label += f" — {missing_tail(missing_review)}"
    # 0: every required block reviewed; 3: some of them (docs/SPEC-stage3-chain.md §2); 1: none
    code = {"complete": 0, "partial": 3, "none": 1}[run.status]
    if as_json:
        emit_json(run_json(run, target, code, prefix, missing_review))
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
        for e in engines:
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


def cmd_hook(rest: list[str]) -> int:
    if not rest or rest[0] != "install" or set(rest[1:]) - {"--yes"}:
        raise Usage("revo hook install [--yes]")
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
    layer = config.trust(p, on)
    if not on:
        print(tr(f"доверие снято: {p}", f"no longer trusted: {p}"))
        return 0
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
            ids = {b["id"] for b in data["chain"]}
            bid, n = engine, 2
            while bid in ids:
                bid, n = f"{engine}{n}", n + 1
            data["chain"].append({"id": bid, "engine": engine, "model": model, "effort": effort, "on": False,
                                  "takes_over": "any_fail"})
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
                raise Usage("revo set N model=… effort=… takes_over=… role=…")
            fields = {}
            for kv in rest[1:]:
                k, sep, v = kv.partition("=")
                if not sep or k not in ("model", "effort", "takes_over", "role") or not v:
                    raise Usage(tr(f"{kv!r}: можно model=…, effort=…, takes_over=…, role=required|fallback",
                                   f"{kv!r}: allowed model=…, effort=…, takes_over=…, role=required|fallback"))
                fields[k] = v
            ops["set"] = {bid: fields}
        new, _, _ = config.change_global(lambda d: config.apply_ops(d, ops), rev)
    b = config.chain_json(new["chain"])[i]
    role = tr("обязательный", "required") if b["role"] == "required" else tr("запасной", "fallback")
    print(tr(f"{i + 1}. {b['id']}: {b['engine']} {b['model']} effort {b['effort']}, "
             f"{'вкл' if b['on'] else 'выкл'}, {role}, подхватывает {b['takes_over']} — {config.global_path()}",
             f"{i + 1}. {b['id']}: {b['engine']} {b['model']} effort {b['effort']}, "
             f"{'on' if b['on'] else 'off'}, {role}, takes over {b['takes_over']} — {config.global_path()}"))
    return 0


INIT_ORDER = ("codex", "claude", "agy")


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
    rows = []
    for m in ENGINES.values():
        path = find_cli(m.NAME)
        rows.append({"name": m.NAME, "display": m.DISPLAY, "efforts": list(m.EFFORTS),
                     "models": [DEFAULT_MODEL, *m.MODELS],
                     "custom_model": True, "model_pattern": config.MODEL_RE.pattern, "hard": m.HARD,
                     "installed": path is not None, "path": path})
    if as_json:
        emit_json({"ok": True, "engines": rows, "takes_over": list(config.TAKES_OVER), "roles": list(config.ROLES),
                   "takes_over_by_role": {"required": ["-"], "fallback": ["limit", "any_fail"]},
                   "missing_review": list(config.MISSING_REVIEW)})
        return 0
    for r in rows:
        print(tr(f"{r['name']}: effort {'/'.join(r['efforts'])}; модели {', '.join(r['models'])} или своя; "
                 f"{r['path'] or 'CLI не найден'}",
                 f"{r['name']}: effort {'/'.join(r['efforts'])}; models {', '.join(r['models'])} or your own; "
                 f"{r['path'] or 'CLI not found'}"))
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
        print(f"{n}. {b.id}: {b.engine} {b.full_model()} effort {b.effort} — {cond}{note}{hard}")
    if not steps:
        print(tr("включённых блоков нет", "no enabled blocks"))
    return 0


def main(argv: list[str] | None = None) -> int:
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
            if cmd == "reset":
                return cmd_reset(rest)
            if cmd == "rounds":
                return cmd_rounds(rest)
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
            return cmd_edit(cmd, rest)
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
