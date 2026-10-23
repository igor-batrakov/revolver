"""Chain config. Layers by priority: environment variables > .revolver.json at the repository root (only once
trusted) > the global ~/.config/revolver/chain.json > built-in defaults. A layer with a "chain" key replaces the
whole chain.

takes_over: when a block takes over the review if there is no review yet before it:
  limit    — someone earlier in the chain hit an account limit (only the codex adapter detects one for now);
  any_fail — someone earlier failed for any reason;
  -        — the first block. The condition is not checked for the first enabled block; "-" elsewhere is any_fail.
With limit blocks a non-limit failure of the first block reaches nobody (see tests/chain-legacy.json). The built-in
defaults are neutral: any failure goes to the next block.
"""
from __future__ import annotations

import copy
import errno
import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass

from .engines import ENGINES, agy
from .i18n import tr

TAKES_OVER = ("-", "limit", "any_fail")
MODEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")

DEFAULTS = {
    "version": 1,
    # a neutral chain: model default (the CLI uses its own), any failure goes to the next block.
    # Your own chain: revo init or chain.json
    "chain": [
        {"id": "codex", "engine": "codex", "model": "default", "effort": "high", "on": True, "takes_over": "-"},
        {"id": "claude", "engine": "claude", "model": "default", "effort": "high", "on": True,
         "takes_over": "any_fail"},
        {"id": "agy", "engine": "agy", "model": "default", "effort": "high", "on": True, "takes_over": "any_fail"},
    ],
    # reviewers in parallel with the main one; not supported yet
    "second": [],
    "limit_max_wait_min": 30,
    # how many review runs an agent makes per commit before writing down the remaining findings and committing.
    # revo does not repeat reviews itself: the agent's rules read the number (revo rounds)
    "review_rounds": 2,
}
ROUNDS_MAX = 20
LANGS = ("en", "ru")   # lang in the config: language of messages and model prompts; default from the environment, else en


class ConfigError(Exception):
    """An error with a machine code (docs/json.md): a GUI translates by code, the text is a fallback. exit is revo's exit code."""

    def __init__(self, msg: str, code: str = "invalid_config", exit: int = 2, block: str | None = None,
                 field: str | None = None, value=None):
        super().__init__(msg)
        self.code, self.exit, self.block, self.field, self.value = code, exit, block, field, value

    def to_json(self) -> dict:
        return {"code": self.code, "block": self.block, "field": self.field, "value": self.value,
                "message": str(self)}


@dataclass
class Block:
    id: str
    engine: str
    model: str
    effort: str
    on: bool = True
    takes_over: str = "any_fail"

    @property
    def mod(self):
        return ENGINES[self.engine]

    def full_model(self) -> str:
        return self.mod.model_name(self)


def global_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "revolver", "chain.json")


def repo_root() -> str | None:
    try:
        p = subprocess.run(["git", "rev-parse", "--show-toplevel"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL)
    except OSError:
        return None
    return p.stdout.decode().strip() or None if p.returncode == 0 else None


def repo_path() -> str | None:
    root = repo_root()
    return os.path.join(root, ".revolver.json") if root else None


def _parse(raw: bytes | None, p: str | None) -> dict:
    if raw is None:
        return {}
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise ConfigError(f"{p}: {e}", "invalid_json")
    if not isinstance(data, dict):
        raise ConfigError(f"{p}: " + tr("ожидался объект JSON", "a JSON object expected"), "invalid_json")
    return data


def _read_raw(p: str | None) -> bytes | None:
    if not p or not os.path.exists(p):
        return None
    try:
        with open(p, "rb") as f:
            return f.read()
    except OSError as e:
        raise ConfigError(f"{p}: {e.strerror}", "io_error")


def _read_nofollow(p: str) -> bytes | None:
    """A repository file (.revolver.json): a symlink is not read (ConfigError with code symlink). Otherwise a symlink
    to another trusted file would apply it here without revo trust."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise ConfigError(f"{p}: " + tr("симлинк — не применяется", "a symlink — not applied"), "symlink")
        raise ConfigError(f"{p}: {e.strerror}", "io_error")
    try:
        with os.fdopen(fd, "rb") as f:
            return f.read()
    except OSError as e:
        raise ConfigError(f"{p}: {e.strerror}", "io_error")


def check_effort(engine: str, effort: str, block: str | None = None) -> None:
    allowed = ENGINES[engine].EFFORTS
    if effort not in allowed:
        raise ConfigError(tr(f"effort {effort!r} для {engine}: допустимо {'/'.join(allowed)}",
                             f"effort {effort!r} for {engine}: allowed {'/'.join(allowed)}"), "invalid_effort",
                          block=block, field="effort", value=effort)


BLOCK_FIELDS = ("id", "engine", "model", "effort", "on", "takes_over")


def validate(data: dict, where: str | None = None) -> dict:
    where = where or tr("конфиг", "config")
    if data.get("version", 1) != 1:
        raise ConfigError(tr(f"{where}: версия {data.get('version')} не поддерживается",
                             f"{where}: version {data.get('version')} is not supported"), "unsupported_version",
                          field="version", value=data.get("version"))
    chain = data.get("chain")
    if not isinstance(chain, list):
        raise ConfigError(tr(f"{where}: chain должен быть списком", f"{where}: chain must be a list"), "invalid_value", field="chain")
    ids = set()
    for i, b in enumerate(chain, 1):
        if not isinstance(b, dict):
            raise ConfigError(tr(f"{where}: блок {i} — не объект", f"{where}: block {i} is not an object"), "invalid_value", field="chain")
        bid = b.get("id") if isinstance(b.get("id"), str) else None
        for key in ("id", "engine", "model", "effort"):
            if not isinstance(b.get(key), str) or not b.get(key):
                raise ConfigError(tr(f"{where}: блок {i} — нет поля {key}", f"{where}: block {i} has no {key}"), "missing_field", block=bid, field=key)
        # id is printed to the terminal (revo ls, revo trust): control characters could fake the output
        if not MODEL_RE.match(b["id"]):
            raise ConfigError(tr(f"{where}: блок {i} — id {b['id']!r}: допустимы буквы, цифры, «._-»",
                                 f"{where}: block {i} — id {b['id']!r}: only letters, digits and ._- allowed"), "invalid_id",
                              block=None, field="id", value=b["id"])
        # the model name goes to the CLI (for codex into a TOML value -c model="…"): safe characters only
        if not MODEL_RE.match(b["model"]):
            raise ConfigError(tr(f"{where}: блок {i} — имя модели {b['model']!r}: допустимы буквы, цифры, «._-»",
                                 f"{where}: block {i} — model name {b['model']!r}: only letters, digits and ._- allowed"),
                              "invalid_model", block=bid, field="model", value=b["model"])
        if b["engine"] not in ENGINES:
            raise ConfigError(tr(f"{where}: блок {i} — движок {b['engine']!r}, известны {', '.join(ENGINES)}",
                                 f"{where}: block {i} — engine {b['engine']!r}, known: {', '.join(ENGINES)}"),
                              "unknown_engine", block=bid, field="engine", value=b["engine"])
        try:
            check_effort(b["engine"], b["effort"], bid)
        except ConfigError as e:
            raise ConfigError(tr(f"{where}: блок {i} — {e}", f"{where}: block {i} — {e}"), e.code, block=bid, field=e.field, value=e.value)
        if not isinstance(b.get("on", True), bool):
            raise ConfigError(tr(f"{where}: блок {i} — on: true или false", f"{where}: block {i} — on: true or false"), "invalid_value", block=bid, field="on",
                              value=b.get("on"))
        if b.get("takes_over", "any_fail") not in TAKES_OVER:
            raise ConfigError(tr(f"{where}: блок {i} — takes_over {b.get('takes_over')!r}, допустимо {', '.join(TAKES_OVER)}",
                                 f"{where}: block {i} — takes_over {b.get('takes_over')!r}, allowed {', '.join(TAKES_OVER)}"),
                              "invalid_takes_over", block=bid, field="takes_over", value=b.get("takes_over"))
        if b["id"] in ids:
            raise ConfigError(tr(f"{where}: id {b['id']!r} повторяется", f"{where}: id {b['id']!r} is repeated"), "duplicate_id", block=bid, field="id",
                              value=bid)
        ids.add(b["id"])
        unknown = set(b) - set(BLOCK_FIELDS)
        if unknown:
            raise ConfigError(tr(f"{where}: блок {i} — неизвестные поля {', '.join(sorted(unknown))}",
                                 f"{where}: block {i} — unknown fields {', '.join(sorted(unknown))}"), "unknown_field",
                              block=bid, field=sorted(unknown)[0])
    if data.get("second"):
        raise ConfigError(tr(f"{where}: second (вторые ревьюеры) на этапе 1 не поддерживается — оставьте []",
                             f"{where}: second (extra reviewers) is not supported yet — leave []"),
                          "unsupported_second", field="second")
    w = data.get("limit_max_wait_min", 30)
    if not isinstance(w, int) or w < 1:
        raise ConfigError(tr(f"{where}: limit_max_wait_min — целое число минут ≥ 1", f"{where}: limit_max_wait_min — whole minutes ≥ 1"), "invalid_value",
                          field="limit_max_wait_min", value=w)
    if data.get("lang", "en") not in LANGS:
        raise ConfigError(tr(f"{where}: lang — {' или '.join(LANGS)}", f"{where}: lang — {' or '.join(LANGS)}"), "invalid_value", field="lang", value=data.get("lang"))
    lf = data.get("legacy_codex_limit_file")
    if lf is not None and (not isinstance(lf, str) or not lf):
        raise ConfigError(tr(f"{where}: legacy_codex_limit_file — путь к файлу", f"{where}: legacy_codex_limit_file — a file path"),
                          "invalid_value", field="legacy_codex_limit_file", value=lf)
    r = data.get("review_rounds", 2)
    if not isinstance(r, int) or isinstance(r, bool) or not 1 <= r <= ROUNDS_MAX:
        raise ConfigError(tr(f"{where}: review_rounds — целое число от 1 до {ROUNDS_MAX}", f"{where}: review_rounds — an integer from 1 to {ROUNDS_MAX}"), "invalid_value",
                          field="review_rounds", value=r)
    return data


def _first(chain: list[dict], engine: str) -> dict | None:
    return next((b for b in chain if b["engine"] == engine), None)


def apply_env(data: dict, env=os.environ) -> list[str]:
    """Variables of the older codex-review script. They change the first block of their engine. Returns those applied."""
    chain, used = data["chain"], []
    cx = _first(chain, "codex")
    if cx is not None:
        if env.get("CODEX_MODEL"):
            cx["model"] = env["CODEX_MODEL"]; used.append("CODEX_MODEL")
        if env.get("CODEX_EFFORT"):
            cx["effort"] = env["CODEX_EFFORT"]; used.append("CODEX_EFFORT")
        if env.get("CODEX_FALLBACK_MODEL"):
            # a Codex fallback model right after the main one, same effort, on any failure (as in the old script)
            chain.insert(chain.index(cx) + 1, {"id": "codex-fallback", "engine": "codex",
                                               "model": env["CODEX_FALLBACK_MODEL"], "effort": cx["effort"],
                                               "on": cx.get("on", True), "takes_over": "any_fail"})
            used.append("CODEX_FALLBACK_MODEL")
    g = _first(chain, "agy")
    if g is not None and env.get("CODEX_LIMIT_GEMINI_MODEL"):
        g["model"], eff = agy.split_model(env["CODEX_LIMIT_GEMINI_MODEL"])
        if eff:
            g["effort"] = eff
        used.append("CODEX_LIMIT_GEMINI_MODEL")
    c = _first(chain, "claude")
    if c is not None:
        if env.get("CODEX_LIMIT_CLAUDE_MODEL"):
            c["model"] = env["CODEX_LIMIT_CLAUDE_MODEL"]; used.append("CODEX_LIMIT_CLAUDE_MODEL")
        if env.get("CODEX_LIMIT_CLAUDE_EFFORT"):
            c["effort"] = env["CODEX_LIMIT_CLAUDE_EFFORT"]; used.append("CODEX_LIMIT_CLAUDE_EFFORT")
    return used


@dataclass
class Loaded:
    data: dict
    blocks: list[Block]
    sources: list[str]     # which layers applied, for revo ls
    chain_from: str        # where the chain comes from
    env: list[str]         # environment variables that changed the chain
    global_data: dict      # the global config over the defaults, from the same file read as data
    rev: str               # its config_rev
    repo_ignored: str | None = None   # .revolver.json exists but is not trusted (revo trust): not applied

    @property
    def limit_max_wait(self) -> int:
        return int(self.data.get("limit_max_wait_min", 30)) * 60


def _with_global(raw: bytes | None) -> dict:
    """Defaults with the global chain.json over them (raw is its content or None), validated."""
    p = global_path()
    data = copy.deepcopy(DEFAULTS)
    data.update(_parse(raw, p))
    return validate(data, p)


def defaults_label() -> str:
    return tr("встроенные умолчания", "built-in defaults")


def load(env=os.environ, with_repo: bool = True) -> Loaded:
    sources, chain_from = [defaults_label()], defaults_label()
    # the global file is read once: chain and effective in revo ls --json come from one snapshot
    g = global_path()
    raw = _read_raw(g)
    glob = _with_global(raw)
    top = _parse(raw, g)
    if top:
        sources.append(g)
        if "chain" in top:
            chain_from = g
    data = copy.deepcopy(glob)
    p = repo_path() if with_repo else None
    raw_repo, ignored = None, None
    if p:
        try:
            raw_repo = _read_nofollow(p)
        except ConfigError as e:
            if e.code != "symlink":
                raise
            ignored = p
    # .revolver.json is written by the reviewed code itself and could switch off strong reviewers: it is not used
    # without revo trust
    if raw_repo is not None and not is_trusted(p, raw_repo):
        raw_repo, ignored = None, p
    layer = _parse(raw_repo, p)
    if layer:
        validate(dict(data, **layer), p)
        data.update(layer)
        sources.append(p)
        if "chain" in layer:
            chain_from = p
    used = apply_env(data, env)
    if used:
        sources.append(tr("окружение: ", "environment: ") + ", ".join(used))
    validate(data, tr("итоговый конфиг (с переменными окружения)", "final config (with environment variables)"))
    blocks = [Block(**{"on": True, "takes_over": "any_fail", **b}) for b in data["chain"]]
    return Loaded(data, blocks, sources, chain_from, used, glob, config_rev(raw), ignored)


# --- trust in .revolver.json (revo trust, like direnv allow): path and sha256 of the file; any edit drops trust ---

def trust_path() -> str:
    return os.path.join(os.path.dirname(global_path()), "trusted.json")


def _trusted() -> dict:
    try:
        return _parse(_read_raw(trust_path()), trust_path())
    except ConfigError:
        return {}   # a broken trust file means nothing is trusted


def _trust_key(p: str) -> str:
    """The repository directory by realpath, the file name as is (the file itself is never a symlink, see _read_nofollow)."""
    return os.path.join(os.path.realpath(os.path.dirname(p)), os.path.basename(p))


def is_trusted(p: str, raw: bytes) -> bool:
    return _trusted().get(_trust_key(p)) == hashlib.sha256(raw).hexdigest()


def trust(p: str, on: bool = True) -> dict:
    """Remember (on) or forget trust in .revolver.json. The content checked here is what gets trusted.
    Returns the file's layer (for display), {} when trust is dropped."""
    layer = {}
    if on:
        raw = _read_nofollow(p)
        if raw is None:
            raise ConfigError(f"{p}: " + tr("файла нет", "no such file"), "missing_file")
        layer = _parse(raw, p)
        validate(dict(_with_global(_read_raw(global_path())), **layer), p)
    try:
        with _locked():
            data = _trusted()
            if on:
                data[_trust_key(p)] = hashlib.sha256(raw).hexdigest()
            else:
                data.pop(_trust_key(p), None)
            write_atomic(trust_path(), (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())
    except OSError as e:
        raise ConfigError(f"{trust_path()}: {e.strerror or e}", "io_error")
    return layer


# --- editing the global config: revo apply and on/off/up/down/set/add (docs/json.md) ---

LOCK_WAIT = 3   # s; well below a GUI's process timeout (8 s): the user sees "busy" rather than "timeout"
EDITABLE = ("on", "model", "effort", "takes_over")
SETTINGS = ("review_rounds", "lang")   # top-level fields that apply edits (settings)


def config_rev(raw: bytes | None) -> str:
    return hashlib.sha256(raw).hexdigest() if raw is not None else "defaults"


def read_global() -> tuple[dict, str]:
    """The global config over the defaults, and its config_rev."""
    raw = _read_raw(global_path())
    return _with_global(raw), config_rev(raw)


def block_json(b: dict) -> dict:
    """A block with the on/takes_over defaults: as revo ls --json shows it and chain_diff compares it."""
    out = dict(b)
    out.setdefault("on", True)
    out.setdefault("takes_over", "any_fail")
    return out


def chain_diff(old: list[dict], new: list[dict]) -> dict:
    prev = {b["id"]: block_json(b) for b in old}
    changes = [{"id": b["id"], "field": k, "old": prev[b["id"]].get(k), "new": v}
               for b in map(block_json, new) if b["id"] in prev
               for k, v in b.items() if prev[b["id"]].get(k) != v]
    o, n = [b["id"] for b in old], [b["id"] for b in new]
    return {"order": {"old": o, "new": n} if o != n else None, "changes": changes}


def apply_ops(data: dict, ops: dict) -> None:
    """revo apply operations: order reorders the same ids, set touches only EDITABLE fields. Nothing else is
    touched, so a GUI built for an older schema cannot erase fields it does not know."""
    unknown = set(ops) - {"schema", "base", "order", "set", "settings"}
    if unknown:
        raise ConfigError(tr(f"неизвестные операции: {', '.join(sorted(unknown))}", f"unknown operations: {', '.join(sorted(unknown))}"), "unknown_field",
                          field=sorted(unknown)[0])
    settings = ops.get("settings", {})
    if not isinstance(settings, dict):
        raise ConfigError(tr("settings — объект {поле: значение}", "settings: an object {field: value}"), "invalid_value", field="settings")
    for k, v in settings.items():
        if k not in SETTINGS:
            raise ConfigError(tr(f"настройка {k!r} не правится, можно {', '.join(SETTINGS)}", f"setting {k!r} is not editable, allowed: {', '.join(SETTINGS)}"), "field_not_editable",
                              field=k)
        if k == "lang" and v is None:
            # null means "not set": the key is removed and the language comes from the environment again (a
            # "system default" choice in a GUI). For review_rounds null is an error: it has a default
            data.pop(k, None)
        else:
            data[k] = v   # validate checks the value
    by_id = {b["id"]: b for b in data["chain"]}
    order = ops.get("order")
    if order is not None:
        if (not isinstance(order, list) or not all(isinstance(x, str) for x in order)
                or len(set(order)) != len(order) or set(order) != set(by_id)):
            raise ConfigError(tr(f"order — перестановка тех же id: {', '.join(by_id)}", f"order must reorder the same ids: {', '.join(by_id)}"), "order_mismatch",
                              field="order", value=order)
        data["chain"] = [by_id[x] for x in order]
    sets = ops.get("set", {})
    if not isinstance(sets, dict):
        raise ConfigError(tr("set — объект {id: {поле: значение}}", "set: an object {id: {field: value}}"), "invalid_value", field="set")
    for bid, fields in sets.items():
        if bid not in by_id:
            raise ConfigError(tr(f"блока {bid!r} нет в цепочке", f"no block {bid!r} in the chain"), "unknown_block", block=bid)
        if not isinstance(fields, dict):
            raise ConfigError(tr(f"{bid}: ожидался объект полей", f"{bid}: an object of fields expected"), "invalid_value", block=bid)
        for k, v in fields.items():
            if k not in EDITABLE:
                raise ConfigError(tr(f"{bid}: поле {k!r} не правится, можно {', '.join(EDITABLE)}", f"{bid}: field {k!r} is not editable, allowed: {', '.join(EDITABLE)}"),
                                  "field_not_editable", block=bid, field=k)
            if not (isinstance(v, bool) if k == "on" else isinstance(v, str) and v):
                raise ConfigError(tr(f"{bid}: {k} — {'true или false' if k == 'on' else 'непустая строка'}",
                                     f"{bid}: {k} — {'true or false' if k == 'on' else 'a non-empty string'}"),
                                  "invalid_value", block=bid, field=k, value=v)
            by_id[bid][k] = v


@contextmanager
def _locked():
    d = os.path.dirname(global_path())
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, ".chain.lock"), "a") as lock:
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ConfigError(tr(f"{global_path()} правит другой процесс — повторите", f"{global_path()} is being edited by another process — retry"), "busy", exit=5)
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _write(data: dict) -> str:
    raw = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()
    write_atomic(global_path(), raw)
    return config_rev(raw)


def write_atomic(p: str, raw: bytes) -> None:
    """A temporary file next to it and rename: a reader sees either the old file or the whole new one."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".revo-", suffix=".json")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def change_global(mutate, base: str | None, write: bool = True) -> tuple[dict, str, dict]:
    """The only way chain.json is written. Under flock (at most LOCK_WAIT, else exit 5) compare base with config_rev
    (mismatch: exit 4), apply mutate, validate, write through a temporary file and rename. Returns
    (new config, its config_rev, diff). write=False: the same checks without writing or locking (--check)."""
    try:
        with _locked() if write else nullcontext():
            old, rev = read_global()
            if base is not None and base != rev:
                raise ConfigError(tr(f"{global_path()} изменился — перечитайте (revo ls)", f"{global_path()} has changed — reload (revo ls)"), "config_changed", exit=4,
                                  field="base", value=base)
            new = copy.deepcopy(old)
            mutate(new)
            validate(new, tr("новый конфиг", "new config"))
            if write and new != old:
                rev = _write(new)
            diff = chain_diff(old["chain"], new["chain"])
            diff["settings"] = [{"field": k, "old": old.get(k), "new": new.get(k)} for k in SETTINGS
                                if old.get(k) != new.get(k)]
            return new, rev, diff
    except OSError as e:
        raise ConfigError(f"{global_path()}: {e.strerror or e}", "io_error")


def block_dict(b: Block) -> dict:
    return asdict(b)
