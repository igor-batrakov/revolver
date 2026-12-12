"""Model lists fetched from the providers (`revo models`): ~/.local/state/revolver/models.json.

{engine: {"fetched_at": epoch, "models": [{"id": "...", "efforts": [...] | null}]}}. Only `revo models` goes to the network
and asks the engines (their discover()); `revo engines` reads this file and merges it with the built-in MODELS
offline. A fetched model is "discovered": the provider lists it, it is not built in, and no review with it has
passed on this machine (reviewed.json: {engine: [model, ...]}, written by the chain after each review that passed).
Both files are written under flock, through a temporary file and rename, like the limits.
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
from contextlib import contextmanager

from . import config, state
from .engines import ENGINES
from .engines.base import DEFAULT_MODEL, DiscoverError
from .i18n import tr

STALE = 24 * 3600   # `revo models` without --refresh fetches a list older than this
# ... and a list lacking a model of the chain's enabled blocks once it is older than this: a provider may hand out a
# stale list (codex model/list once came without the chain's model and had it again an hour later)
RECHECK = 3600
MAX_EPOCH = 4102444800   # 01.01.2100: a saved time beyond it is broken


def path() -> str:
    return os.path.join(state.state_dir(), "models.json")


def load() -> dict:
    """Saved lists per engine; anything malformed is dropped (the file is ours, but it may be broken by hand)."""
    try:
        with open(path()) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for name, rec in (data.items() if isinstance(data, dict) else ()):
        # a time that is not a sane epoch (0 .. year 2100) would break formatting it: the record is dropped
        if (name not in ENGINES or not isinstance(rec, dict) or not isinstance(rec.get("fetched_at"), int)
                or isinstance(rec["fetched_at"], bool) or not 0 <= rec["fetched_at"] <= MAX_EPOCH):
            continue
        raw = rec.get("models")
        models = [m for m in (raw if isinstance(raw, list) else []) if isinstance(m, dict)
                  and isinstance(m.get("id"), str) and config.MODEL_RE.match(m["id"])]
        # efforts: a list narrowed to the engine's — empty when the provider named none revo can send (discover saves
        # it already narrowed, so a saved [] means exactly that) — or None when the record has no list (no data: not a
        # reason to hide the model)
        out[name] = {"fetched_at": rec["fetched_at"],
                     "models": [{"id": m["id"], "efforts": [e for e in m["efforts"] if e in ENGINES[name].EFFORTS]
                                 if isinstance(m.get("efforts"), list) else None}
                                for m in models]}
        pr = rec.get("projects")
        if isinstance(pr, list) and hasattr(ENGINES[name], "PROJECT_RE"):
            out[name]["projects"] = [{"id": p["id"], "name": str(p.get("name") or "")} for p in pr
                                     if isinstance(p, dict) and isinstance(p.get("id"), str)
                                     and ENGINES[name].PROJECT_RE.match(p["id"])]
        # the project the list was fetched for, as resolved (block, REVO_VERTEX_PROJECT, gcloud); a record without
        # it (an older revo) says nothing about any block's project
        proj = rec.get("project")
        if hasattr(ENGINES[name], "PROJECT_RE") and isinstance(proj, str) and ENGINES[name].PROJECT_RE.match(proj):
            out[name]["project"] = proj
    return out


@contextmanager
def _locked():
    os.makedirs(state.state_dir(), exist_ok=True)
    with open(os.path.join(state.state_dir(), "models.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _write(p: str, data: dict) -> None:
    """Under _locked(): through a temporary file and rename."""
    fd, tmp = tempfile.mkstemp(dir=state.state_dir(), prefix=".models-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _save(name: str, models: list[dict], now: int, projects: list[dict] | None = None,
          project: str | None = None) -> None:
    """project: the resolved project the list was fetched for (engines with projects). projects None: not fetched
    this time (gcloud failed) — the saved list is kept."""
    with _locked():
        data = load()
        if projects is None:
            projects = data.get(name, {}).get("projects")
        data[name] = {"fetched_at": now, "models": models, **({"projects": projects} if projects is not None else {}),
                      **({"project": project} if project else {})}
        _write(path(), data)


def reviewed_path() -> str:
    return os.path.join(state.state_dir(), "reviewed.json")


def load_reviewed() -> dict:
    """{engine: [model, ...]}: models a review passed with; anything malformed is dropped."""
    try:
        with open(reviewed_path()) as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):   # a hint only: any unreadable file is empty
        return {}
    return {name: [m for m in ms if isinstance(m, str) and config.MODEL_RE.match(m)]
            for name, ms in (data.items() if isinstance(data, dict) else ())
            if name in ENGINES and isinstance(ms, list)}


def mark_reviewed(engine: str, model: str) -> None:
    """A review with this model passed: it is no longer "discovered". `default` names no model and is not kept."""
    if model == DEFAULT_MODEL or engine not in ENGINES or not config.MODEL_RE.match(model):
        return
    if model in load_reviewed().get(engine, []):
        return
    with _locked():
        data = load_reviewed()
        if model not in data.setdefault(engine, []):
            data[engine].append(model)
            _write(reviewed_path(), data)


def listed(mod, model: str, found: list[dict]) -> bool:
    """Is a chain's model in the provider's saved list. agy lists a model with its effort suffix grouped away, and a
    chain may name it with the suffix (gemini-4-neon-high): then that effort must be listed for it too."""
    if not hasattr(mod, "split_model"):
        return any(x["id"] == model for x in found)
    base, eff = mod.split_model(model)
    return any(x["id"] == base and (eff is None or x["efforts"] is None or eff in x["efforts"]) for x in found)


def discoverable() -> list:
    """Engines that can list their models; not agy while its kill switch is on (it is not run at all)."""
    return [m for m in ENGINES.values() if hasattr(m, "discover") and not getattr(m, "BLOCKED", False)]


def refresh(force: bool, find_cli, pinned: dict | None = None, now: int | None = None,
            wanted: dict | None = None) -> dict:
    """Fetch the lists that are missing or older than STALE (all of them with force), and those older than RECHECK
    that lack a model of wanted ({engine: [(model, project), ...]}: the chain's enabled blocks). Per engine: status
    "fresh" (saved list still young, not fetched), "refreshed", "failed" (the saved list is kept) or "skipped"
    (the engine is not ready: no key, no gcloud, no CLI). find_cli(name) -> path | None, for engines with a CLI.
    pinned: {engine: project} from the chain, for engines that take a project (vertex)."""
    now = int(time.time()) if now is None else now
    saved = load()
    out = {}
    for m in discoverable():
        rec = saved.get(m.NAME)
        takes_project = "project" in getattr(m, "BLOCK_OPTIONS", ())
        pin = (pinned or {}).get(m.NAME)
        # a list fetched for another project than the one a review would go to now (the block's, REVO_VERTEX_PROJECT,
        # gcloud's) is not this chain's list: fetched again. Resolving may run gcloud: this is `revo models`
        resolved = m.project(pin) if takes_project else None
        same_project = not takes_project or (resolved is not None and rec is not None and rec.get("project") == resolved)
        # for an engine with projects only blocks whose project resolves to the fetched one: another project's
        # catalog differs. One resolution per distinct block project (it may run gcloud)
        projs = {}
        for _, p in (wanted or {}).get(m.NAME, ()):
            if takes_project and p not in projs:
                projs[p] = resolved if p == pin else m.project(p)
        lacks = any(x != DEFAULT_MODEL and not listed(m, x, rec["models"] if rec else []) and (not takes_project or projs[p] == resolved)
                    for x, p in (wanted or {}).get(m.NAME, ()))
        age = now - rec["fetched_at"] if rec else 0
        if not force and rec and same_project and age < STALE and not (lacks and age >= RECHECK):
            out[m.NAME] = {"status": "fresh", "error": None}
            continue
        # a CLI is looked up the way a review calls it (by name, through PATH)
        ready = m.ready() if hasattr(m, "ready") else \
            (True, "") if find_cli(m.NAME) else (False, tr(f"{m.NAME}: CLI не найден в PATH",
                                                            f"{m.NAME}: CLI not found in PATH"))
        if not ready[0]:
            out[m.NAME] = {"status": "skipped", "error": {"code": "not_ready", "message": ready[1]}}
            continue
        try:
            # the project resolved above, not resolved again: the list is saved under the project it was fetched for
            found = m.discover(resolved) if takes_project else m.discover()
        except DiscoverError as e:
            out[m.NAME] = {"status": "failed", "error": {"code": e.code, "message": str(e)}}
            continue
        found = [x for x in found if config.MODEL_RE.match(x["id"])]
        _save(m.NAME, found, now, m.projects() if takes_project else None, resolved)
        out[m.NAME] = {"status": "refreshed", "error": None}
    return out


def merged(mod, saved: dict | None = None, reviewed: dict | None = None) -> dict:
    """For `revo engines`: built-in models first, then the others the provider lists. Offline. Once the provider's
    list is saved, a built-in model missing from it is left out: the provider no longer serves it. "discovered": the
    listed models that are neither built in nor reviewed with (reviewed.json)."""
    rec = (load() if saved is None else saved).get(mod.NAME)
    done = set((load_reviewed() if reviewed is None else reviewed).get(mod.NAME, []))
    found = rec["models"] if rec else []
    ids = {x["id"] for x in found}
    # a model the provider lists with no effort revo can send (codex: every review passes one) is known and unusable,
    # unlike a model there is no data on: it is not offered, and a write refuses it (efforts_for -> [])
    unusable = [] if hasattr(mod, "model_efforts") else [x["id"] for x in found if x["efforts"] == []]
    listed = [x["id"] for x in found if x["id"] not in mod.MODELS and x["id"] not in unusable]
    discovered = [x for x in listed if x not in done]
    # an empty list (a broken file, a provider glitch) says nothing about what is served: the built-ins stay
    builtin = [m for m in mod.MODELS if (not ids or m in ids) and m not in unusable]
    # an engine with its own table of efforts per model (gemini, vertex: the API does not list them) takes them from
    # the table, which also covers a list saved by an older revo and the time before the first fetch
    # default_efforts: what a model missing from model_efforts takes (one typed in by hand)
    if hasattr(mod, "model_efforts"):
        efforts = {m: mod.model_efforts(m) for m in [DEFAULT_MODEL, *builtin, *listed]}
        default_efforts = mod.model_efforts("")
    else:
        efforts = {x["id"]: x["efforts"] for x in found if x["efforts"]}
        default_efforts = list(mod.EFFORTS)
    return {"models": [*builtin, *listed], "discovered": discovered, "model_efforts": efforts,
            "default_efforts": default_efforts, "unusable": unusable, "models_fetched_at": rec["fetched_at"] if rec else None,
            "projects": rec.get("projects", []) if rec else []}


def unavailable(mod, blocks, saved: dict | None = None) -> list[str]:
    """Models of the chain's blocks ((model, project) pairs of this engine) that the provider's saved list does not
    have. The model `default` is the CLI's choice and never missing. Nothing while the engine has no saved list or an
    empty one. For an engine with projects (vertex) only a block whose own project is the one the list was fetched
    for counts: the catalog of one project says nothing about another, and a block without a project would need
    gcloud to resolve its project, which these offline commands do not run."""
    rec = (load() if saved is None else saved).get(mod.NAME)
    ids = {x["id"] for x in rec["models"]} if rec else set()
    if not ids:
        return []
    if "project" in getattr(mod, "BLOCK_OPTIONS", ()):
        blocks = [(m, p) for m, p in blocks if p and p == rec.get("project")]
    return list(dict.fromkeys(m for m, _ in blocks if m != DEFAULT_MODEL and not listed(mod, m, rec["models"])))


def efforts_for(engine: str, model: str, saved: dict | None = None) -> list[str]:
    """The efforts of one model exactly as `revo engines` shows them to a client: model_efforts[model], else
    default_efforts; [] for a model the provider lists with none revo can send. One source, so a write never refuses
    what a picker offered or takes what it did not."""
    mm = merged(ENGINES[engine], load() if saved is None else saved)
    if model in mm["unusable"]:
        return []
    return mm["model_efforts"].get(model) or mm["default_efforts"]
