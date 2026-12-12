"""Chain config. Layers by priority: environment variables > .revolver.json at the repository root (only once
trusted) > the global ~/.config/revolver/chain.json > built-in defaults. A layer with a "chain" key replaces the
whole chain.

role: every enabled required block runs (in parallel); a fallback block reviews for the topmost required block above
it that gave no review yet, when its takes_over condition holds (README, "The chain"):
  limit    — that required block, or a fallback already tried for it, hit an account limit (the codex adapter
             detects one), or the change is too big for a gemini/vertex request;
  any_fail — no review for any reason;
  -        — a required block. On a fallback "-" means any_fail.
A chain where no block has a role (older configs) keeps its old meaning: the first enabled block is required, the
rest fall back. With limit blocks a non-limit failure of the first block reaches nobody (see tests/chain-legacy.json).
The built-in defaults are neutral: any failure goes to the next block.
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
from dataclasses import asdict, dataclass, field

from .engines import ENGINES, agy
from .i18n import tr

TAKES_OVER = ("-", "limit", "any_fail")
ROLES = ("required", "fallback")
# a required block nobody reviewed for while others did: the commit waits for the user (ask) or goes in with a note
MISSING_REVIEW = ("ask", "note")
MODEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")

DEFAULTS = {
    "version": 1,
    # a neutral chain: model default (the CLI uses its own), any failure goes to the next block.
    # Your own chain: revo init or chain.json
    "chain": [
        {"id": "codex", "engine": "codex", "model": "default", "effort": "high", "on": True, "takes_over": "-"},
        {"id": "claude", "engine": "claude", "model": "default", "effort": "high", "on": True,
         "takes_over": "any_fail"},
        # off: agy needs an Antigravity plan and the review hook (revo hook install), so it is only an explicit
        # choice; a constant, so the "defaults" base of apply never means two different chains
        {"id": "agy", "engine": "agy", "model": "default", "effort": "high", "on": False,
         "takes_over": "any_fail"},
    ],
    # reviewers in parallel with the main one; not supported yet
    "second": [],
    "limit_max_wait_min": 30,
    # the longest one codex or claude review may run before its process group is killed and a fallback takes over
    "review_timeout_min": 30,
    # how many review runs an agent makes per commit before writing down the remaining findings and committing.
    # revo does not repeat reviews itself: the agent's rules read the number (revo rounds)
    "review_rounds": 2,
    "missing_review": "ask",
}
ROUNDS_MAX = 20
REVIEW_TIMEOUT_MAX = 240   # minutes
# revo --auto: review level rules (README, "Auto mode"). Not part of DEFAULTS: they are not chain settings,
# and revo ls / apply keep showing and comparing the chain config as before. A path pattern without "/" matches any
# path component (a directory or the file name), one with "/" the whole path; case-insensitive.
AUTO_DEFAULTS = {
    "level0": {"max_lines": 30, "max_deleted": 5, "max_files": 3},
    "level1": {"max_lines": 80, "max_files": 3},
    "debt": {"max_commits": 3, "max_lines": 100},
    # level 0 only for these: plain-text notes
    "safe": ["*.md", "*.txt", "*.rst"],
    # never level 0: agent instructions, handoff, git service files
    "min1": ["AGENTS.md", "CLAUDE.md", "GEMINI.md", "SKILL.md", "HANDOFF*", ".claude", ".codex", ".gemini", ".agents",
             ".cursor", ".windsurf", "skills", ".gitignore", ".gitattributes"],
    # level 2 and an adversarial review: data, money, access, deployment, agent hooks, dependencies
    "force2": ["migrations", "migrate", "alembic", "*.sql", "schema.*", "*.prisma",
               "auth", "*auth.*", "*_auth*", "*-auth*", "*oauth*", "*payment*", "*billing*",
               ".github", ".gitlab-ci.yml", ".circleci", "Jenkinsfile", "Dockerfile*", "*.dockerfile",
               "docker-compose*", "compose.yml", "compose.yaml", "*nginx*", "*.service", "*.timer", "*.socket",
               "deploy*", "ansible", "terraform", "*.tf", "k8s", "helm",
               "hooks", ".husky", ".pre-commit-config.yaml", ".claude/settings*.json",
               "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock*",
               "requirements*.txt", "constraints*.txt", "pyproject.toml", "poetry.lock", "uv.lock", "Pipfile",
               "Pipfile.lock", "setup.py", "setup.cfg", "Cargo.toml", "Cargo.lock", "go.mod", "go.sum", "Gemfile",
               "Gemfile.lock", "composer.json", "composer.lock", ".gitmodules", ".revolver.json",
               ".env.example", ".env.sample", ".env.template", ".env.dist"],
    # not sent to the gemini/vertex reviewer, only named with the size: generated
    # noise. Never excluded whatever the pattern: code (by extension or #!) and force2/min1 paths. The level ignores it
    "exclude": ["*.map", "*.snap", "*.min.js", "*.min.css"],
}
AUTO_NUMS = {"level0": ("max_lines", "max_deleted", "max_files"), "level1": ("max_lines", "max_files"),
             "debt": ("max_commits", "max_lines")}
AUTO_LISTS = ("safe", "min1", "force2", "exclude")
LANGS =("en", "ru")   # lang in the config: language of messages and model prompts; default from the environment, else en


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
    role: str = "fallback"
    project: str | None = None   # vertex only: the Google Cloud project billed (docs/json.md)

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


def check_model_efforts(old: list[dict], new: list[dict]) -> None:
    """On a write: a block whose model or effort changes (or a new one) takes only the efforts of that model
    (models.efforts_for: the provider's saved list, the engine's table). Not part of validate: a config read stays
    valid when a provider later drops a level, and an edit of another field does not fail because of it."""
    from . import models   # models imports config
    prev = {b["id"]: b for b in old}
    saved = None
    for b in new:
        p = prev.get(b["id"])
        if p and (p["engine"], p["model"], p["effort"]) == (b["engine"], b["model"], b["effort"]):
            continue
        saved = models.load() if saved is None else saved
        allowed = models.efforts_for(b["engine"], b["model"], saved)
        if not allowed:
            raise ConfigError(tr(f"{b['engine']} {b['model']}: у модели нет уровней effort, которые передаёт revo "
                                 f"(список провайдера, revo models)",
                                 f"{b['engine']} {b['model']}: the model has no effort revo can send "
                                 f"(the provider's list, revo models)"),
                              "invalid_effort", block=b["id"], field="effort", value=b["effort"])
        if b["effort"] not in allowed:
            raise ConfigError(tr(f"effort {b['effort']!r} для {b['engine']} {b['model']}: допустимо {'/'.join(allowed)}",
                                 f"effort {b['effort']!r} for {b['engine']} {b['model']}: allowed {'/'.join(allowed)}"),
                              "invalid_effort", block=b["id"], field="effort", value=b["effort"])


BLOCK_FIELDS = ("id", "engine", "model", "effort", "on", "takes_over", "role", "project")


def has_roles(chain: list[dict]) -> bool:
    return any("role" in b for b in chain)


def roles(chain: list[dict]) -> list[str]:
    """The role of every block. In a chain without role fields the first enabled block is required (as before roles
    existed); in a chain with them a block without one is a fallback."""
    if has_roles(chain):
        return [b.get("role", "fallback") for b in chain]
    first = next((i for i, b in enumerate(chain) if b.get("on", True)), 0)
    return ["required" if i == first else "fallback" for i in range(len(chain))]


def materialize_roles(chain: list[dict]) -> None:
    """Write the role of every block into it, so that later edits do not move them: without this, removing the last
    block with a role would turn the chain back into one without roles, and a fallback would become required."""
    for b, r in zip(chain, roles(chain)):
        if "role" not in b:
            b["role"] = r
            if r == "required":
                b["takes_over"] = "-"


def check_required(blocks) -> None:
    """A review needs at least one enabled required block: a fallback alone reviews for nobody."""
    if not any(b.on and b.role == "required" for b in blocks):
        raise ConfigError(tr("в цепочке нет включённого обязательного блока (revo set N role=required, revo on N)",
                             "no enabled required block in the chain (revo set N role=required, revo on N)"),
                          "no_required_blocks")


def validate(data: dict, where: str | None = None) -> dict:
    where = where or tr("конфиг", "config")
    # True == 1 in Python: a bool is not a version number
    if isinstance(data.get("version", 1), bool) or data.get("version", 1) != 1:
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
        if "role" in b and b["role"] not in ROLES:
            raise ConfigError(tr(f"{where}: блок {i} — role {b['role']!r}, допустимо {', '.join(ROLES)}",
                                 f"{where}: block {i} — role {b['role']!r}, allowed {', '.join(ROLES)}"),
                              "invalid_role", block=bid, field="role", value=b["role"])
        # a required block always runs: a takeover condition on it would be silently ignored
        if b.get("role") == "required" and b.get("takes_over", "any_fail") != "-":
            raise ConfigError(tr(f"{where}: блок {i} — обязательный, takes_over только «-»",
                                 f"{where}: block {i} — required, takes_over must be \"-\""),
                              "invalid_takes_over", block=bid, field="takes_over", value=b.get("takes_over"))
        if "project" in b:
            # the project goes into the request URL: an engine without a project, or a value that is not a project
            # id, is refused (vertex checks the same pattern again before the request)
            pat = getattr(ENGINES[b["engine"]], "PROJECT_RE", None)
            if pat is None:
                raise ConfigError(tr(f"{where}: блок {i} — project только у движка vertex",
                                     f"{where}: block {i} — project is for the vertex engine only"),
                                  "invalid_project", block=bid, field="project", value=b["project"])
            if not isinstance(b["project"], str) or not pat.match(b["project"]):
                raise ConfigError(tr(f"{where}: блок {i} — project {b['project']!r}: не id проекта Google Cloud",
                                     f"{where}: block {i} — project {b['project']!r}: not a Google Cloud project id"),
                                  "invalid_project", block=bid, field="project", value=b["project"])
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
        raise ConfigError(tr(f"{where}: second (вторые ревьюеры) не поддерживается — оставьте []; несколько "
                             "ревьюеров — несколько обязательных блоков",
                             f"{where}: second (extra reviewers) is not supported — leave []; for several reviewers "
                             "use several required blocks"),
                          "unsupported_second", field="second")
    w = data.get("limit_max_wait_min", 30)
    if not isinstance(w, int) or isinstance(w, bool) or w < 1:
        raise ConfigError(tr(f"{where}: limit_max_wait_min — целое число минут ≥ 1", f"{where}: limit_max_wait_min — whole minutes ≥ 1"), "invalid_value",
                          field="limit_max_wait_min", value=w)
    t = data.get("review_timeout_min", 30)
    if not isinstance(t, int) or isinstance(t, bool) or not 1 <= t <= REVIEW_TIMEOUT_MAX:
        raise ConfigError(tr(f"{where}: review_timeout_min — целое число минут от 1 до {REVIEW_TIMEOUT_MAX}",
                             f"{where}: review_timeout_min — whole minutes from 1 to {REVIEW_TIMEOUT_MAX}"),
                          "invalid_value", field="review_timeout_min", value=t)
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
    m = data.get("missing_review", "ask")
    if m not in MISSING_REVIEW:
        raise ConfigError(tr(f"{where}: missing_review — {' или '.join(MISSING_REVIEW)}",
                             f"{where}: missing_review — {' or '.join(MISSING_REVIEW)}"), "invalid_value",
                          field="missing_review", value=m)
    if "auto" in data:
        check_auto(data["auto"], where)
    return data


def check_auto(a, where: str) -> None:
    """The auto section: known keys only, whole numbers, lists of printable patterns."""
    def bad(msg_ru: str, msg_en: str, field: str, value=None, code: str = "invalid_value"):
        raise ConfigError(tr(f"{where}: auto.{field} — {msg_ru}", f"{where}: auto.{field} — {msg_en}"), code,
                          field=f"auto.{field}", value=value)
    if not isinstance(a, dict):
        raise ConfigError(tr(f"{where}: auto должен быть объектом", f"{where}: auto must be an object"), "invalid_value",
                          field="auto")
    for k, v in a.items():
        if k in AUTO_NUMS:
            if not isinstance(v, dict):
                bad("объект", "an object", k)
            for f, n in v.items():
                if f not in AUTO_NUMS[k]:
                    bad("неизвестное поле", "unknown field", f"{k}.{f}", code="unknown_field")
                if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= 100000:
                    bad("целое число от 0 до 100000", "an integer from 0 to 100000", f"{k}.{f}", n)
        elif k in AUTO_LISTS:
            if not isinstance(v, list) or len(v) > 500:
                bad("список шаблонов путей (до 500)", "a list of path patterns (up to 500)", k)
            for s in v:
                # patterns are printed in reasons: control characters from a repository file could fake the output
                if not isinstance(s, str) or not s or len(s) > 200 or not s.isprintable():
                    bad("шаблон — непустая печатная строка до 200 символов",
                        "a pattern is a non-empty printable string up to 200 characters", k, s)
        else:
            bad("неизвестное поле", "unknown field", k, code="unknown_field")


def merge_auto(glob: dict | None, repo: dict | None) -> dict:
    """Effective auto rules: the defaults, the global config over them (it replaces what it sets), then the trusted
    repository file: its thresholds count only when lower, its patterns are added to the lists (safe ones included —
    the file is applied only after revo trust, and force2/min1 still win over safe)."""
    eff = copy.deepcopy(AUTO_DEFAULTS)
    for k, v in (glob or {}).items():
        if k in AUTO_NUMS:
            eff[k].update(v)
        else:
            eff[k] = list(v)
    for k, v in (repo or {}).items():
        if k in AUTO_NUMS:
            for f, n in v.items():
                eff[k][f] = min(eff[k][f], n)
        else:
            eff[k] += [p for p in v if p not in eff[k]]
    return eff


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
            fb = {"id": "codex-fallback", "engine": "codex", "model": env["CODEX_FALLBACK_MODEL"],
                  "effort": cx["effort"], "on": cx.get("on", True), "takes_over": "any_fail"}
            if has_roles(chain):
                fb["role"] = "fallback"
            chain.insert(chain.index(cx) + 1, fb)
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
    auto: dict = field(default_factory=dict)   # effective revo --auto rules (merge_auto)
    repo_sha: str | None = None       # sha256 of the applied .revolver.json (for the revo --auto journal)

    @property
    def limit_max_wait(self) -> int:
        return int(self.data.get("limit_max_wait_min", 30)) * 60

    @property
    def review_timeout(self) -> int:
        return int(self.data.get("review_timeout_min", 30)) * 60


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
    glob_auto = data.get("auto")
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
    blocks = [Block(**b) for b in chain_json(data["chain"])]
    # the auto section is merged rather than replaced by the repository layer: a repository can only tighten it
    auto = merge_auto(glob_auto, layer.get("auto"))
    repo_sha = hashlib.sha256(raw_repo).hexdigest() if layer else None
    return Loaded(data, blocks, sources, chain_from, used, glob, config_rev(raw), ignored, auto, repo_sha)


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


def trusted_copy_path(p: str) -> str:
    """A copy of the last trusted version of .revolver.json: revo trust shows the diff against it."""
    name = hashlib.sha256(_trust_key(p).encode()).hexdigest()[:32] + ".json"
    return os.path.join(os.path.dirname(trust_path()), "trusted", name)


def trusted_copy(p: str) -> bytes | None:
    """The last trusted version, None when there is no copy (trusted before copies were kept, or never)."""
    try:
        with open(trusted_copy_path(p), "rb") as f:
            return f.read()
    except OSError:
        return None


def read_repo_file(p: str) -> bytes:
    raw = _read_nofollow(p)
    if raw is None:
        raise ConfigError(f"{p}: " + tr("файла нет", "no such file"), "missing_file")
    return raw


def check_layer(p: str, raw: bytes) -> dict:
    """The repository file's layer, validated over the global config."""
    layer = _parse(raw, p)
    validate(dict(_with_global(_read_raw(global_path())), **layer), p)
    return layer


def trust(p: str, on: bool = True, raw: bytes | None = None) -> dict:
    """Remember (on) or forget trust in .revolver.json. What gets trusted is raw — the content the user was shown
    (read here when not given). Returns the file's layer (for display), {} when trust is dropped."""
    layer = {}
    if on:
        if raw is None:
            raw = read_repo_file(p)
        layer = check_layer(p, raw)
    try:
        with _locked():
            data = _trusted()
            if on:
                data[_trust_key(p)] = hashlib.sha256(raw).hexdigest()
                # the copy before the record: a trusted file always has its copy for the next diff
                cp = trusted_copy_path(p)
                os.makedirs(os.path.dirname(cp), exist_ok=True)
                write_atomic(cp, raw)
            else:
                data.pop(_trust_key(p), None)
            write_atomic(trust_path(), (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())
    except OSError as e:
        raise ConfigError(f"{trust_path()}: {e.strerror or e}", "io_error")
    return layer


# --- editing the global config: revo apply and on/off/up/down/set/add (docs/json.md) ---

LOCK_WAIT = 3   # s; well below a GUI's process timeout (8 s): the user sees "busy" rather than "timeout"
EDITABLE = ("on", "model", "effort", "takes_over", "role", "project")
SETTINGS = ("review_rounds", "lang", "missing_review", "review_timeout_min")   # top-level fields that apply edits (settings)


def config_rev(raw: bytes | None) -> str:
    return hashlib.sha256(raw).hexdigest() if raw is not None else "defaults"


def read_global() -> tuple[dict, str]:
    """The global config over the defaults, and its config_rev."""
    raw = _read_raw(global_path())
    return _with_global(raw), config_rev(raw)


def chain_json(chain: list[dict]) -> list[dict]:
    """Blocks with the on/takes_over defaults and the role: as revo ls --json shows them and chain_diff compares them."""
    out = []
    for b, r in zip(chain, roles(chain)):
        b = dict(b)
        b.setdefault("on", True)
        b.setdefault("takes_over", "any_fail")
        b["role"] = r
        if r == "required":
            # a block that became required in a chain without roles keeps its old condition in the file; it is not
            # checked for a required block, and shown as "-" so that a client can send the block back as it got it
            b["takes_over"] = "-"
        out.append(b)
    return out


def chain_diff(old: list[dict], new: list[dict]) -> dict:
    prev = {b["id"]: b for b in chain_json(old)}
    cur = chain_json(new)
    # every field of either side: a removed optional field (project) shows up as new: null, not as no change
    changes = [{"id": b["id"], "field": k, "old": prev[b["id"]].get(k), "new": b.get(k)}
               for b in cur if b["id"] in prev
               for k in dict.fromkeys([*b, *prev[b["id"]]]) if prev[b["id"]].get(k) != b.get(k)]
    o, n = [b["id"] for b in old], [b["id"] for b in new]
    order = {"old": o, "new": n} if o != n else None
    return {"order": order, "changes": changes, "added": [b for b in cur if b["id"] not in prev],
            "removed": [x for x in o if x not in set(n)]}


NEW_BLOCK = ("id", "engine", "model", "effort", "on", "role", "takes_over", "project")


def _add(data: dict, blocks) -> None:
    if not isinstance(blocks, list) or not all(isinstance(b, dict) for b in blocks):
        raise ConfigError(tr("add — список блоков", "add: a list of blocks"), "invalid_value", field="add")
    ids = {b["id"] for b in data["chain"]}
    for b in blocks:
        bid = b.get("id") if isinstance(b.get("id"), str) else None
        unknown = set(b) - set(NEW_BLOCK)
        if unknown:
            raise ConfigError(tr(f"add: неизвестные поля {', '.join(sorted(unknown))}",
                                 f"add: unknown fields {', '.join(sorted(unknown))}"), "unknown_field",
                              block=bid, field=sorted(unknown)[0])
        # the id is checked here, not only by validate: order and set index blocks by id before validate runs, and a
        # repeated id would replace the existing block there
        if not bid:
            raise ConfigError(tr("add: у блока нет id", "add: a block has no id"), "missing_field", field="id")
        if bid in ids:
            raise ConfigError(tr(f"id {bid!r} повторяется", f"id {bid!r} is repeated"), "duplicate_id", block=bid,
                              field="id", value=bid)
        ids.add(bid)
        # validate checks the other fields together with the whole chain. The role is written explicitly: in a chain
        # where nothing else is enabled a block without one would be derived as required
        nb = dict(b)
        nb.setdefault("role", "fallback")
        if nb["role"] == "required":
            nb.setdefault("takes_over", "-")
        data["chain"].append(nb)


def _remove(data: dict, ids) -> None:
    known = {b["id"] for b in data["chain"]}
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        raise ConfigError(tr("remove — список id", "remove: a list of ids"), "invalid_value", field="remove")
    for x in ids:
        if x not in known:
            raise ConfigError(tr(f"блока {x!r} нет в цепочке", f"no block {x!r} in the chain"), "unknown_block", block=x)
    data["chain"] = [b for b in data["chain"] if b["id"] not in set(ids)]


def apply_ops(data: dict, ops: dict) -> None:
    """revo apply operations, in this order: remove, add (appended), order (a permutation of the ids after them), set
    (only EDITABLE fields), settings. Nothing else is touched, so a GUI built for an older schema cannot erase fields
    it does not know. add, remove and a set of a role first write every block's role into it (materialize_roles):
    otherwise the first block of a chain without roles would silently become a fallback, and removing the last block
    with a role would silently make a fallback required."""
    unknown = set(ops) - {"schema", "base", "order", "set", "settings", "add", "remove"}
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
    sets = ops.get("set", {})
    if not isinstance(sets, dict):
        raise ConfigError(tr("set — объект {id: {поле: значение}}", "set: an object {id: {field: value}}"), "invalid_value", field="set")
    if "add" in ops or "remove" in ops or any(isinstance(f, dict) and "role" in f for f in sets.values()):
        materialize_roles(data["chain"])
    if "remove" in ops:
        _remove(data, ops["remove"])
    if "add" in ops:
        _add(data, ops["add"])
    by_id = {b["id"]: b for b in data["chain"]}
    order = ops.get("order")
    if order is not None:
        if (not isinstance(order, list) or not all(isinstance(x, str) for x in order)
                or len(set(order)) != len(order) or set(order) != set(by_id)):
            raise ConfigError(tr(f"order — перестановка тех же id: {', '.join(by_id)}", f"order must reorder the same ids: {', '.join(by_id)}"), "order_mismatch",
                              field="order", value=order)
        data["chain"] = [by_id[x] for x in order]
    for bid, fields in sets.items():
        if bid not in by_id:
            raise ConfigError(tr(f"блока {bid!r} нет в цепочке", f"no block {bid!r} in the chain"), "unknown_block", block=bid)
        if not isinstance(fields, dict):
            raise ConfigError(tr(f"{bid}: ожидался объект полей", f"{bid}: an object of fields expected"), "invalid_value", block=bid)
        for k, v in fields.items():
            if k not in EDITABLE:
                raise ConfigError(tr(f"{bid}: поле {k!r} не правится, можно {', '.join(EDITABLE)}", f"{bid}: field {k!r} is not editable, allowed: {', '.join(EDITABLE)}"),
                                  "field_not_editable", block=bid, field=k)
            if k == "project" and v is None:
                # null removes the field: the project then comes from REVO_VERTEX_PROJECT or gcloud again
                by_id[bid].pop("project", None)
                continue
            if not (isinstance(v, bool) if k == "on" else isinstance(v, str) and v):
                raise ConfigError(tr(f"{bid}: {k} — {'true или false' if k == 'on' else 'непустая строка'}",
                                     f"{bid}: {k} — {'true or false' if k == 'on' else 'a non-empty string'}"),
                                  "invalid_value", block=bid, field=k, value=v)
            by_id[bid][k] = v
        # a role change without takes_over gets the condition that fits it: "-" for a required block, and a fallback
        # that was required falls back on any failure
        if "role" in fields and "takes_over" not in fields:
            b = by_id[bid]
            if b["role"] == "required":
                b["takes_over"] = "-"
            elif b.get("takes_over", "any_fail") == "-":
                b["takes_over"] = "any_fail"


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
            check_model_efforts(old["chain"], new["chain"])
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
