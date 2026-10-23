"""Engine limits: ~/.local/state/revolver/limits.json, shared by all sessions on the machine.

{engine: {"until": epoch, "reason": "...", "seen_at": epoch, "id": "…"}}. Read-modify-write under flock, written
through a temporary file and rename: two concurrent sessions neither lose each other's records nor leave a
half-written file.
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
import uuid
from contextlib import contextmanager

from . import config
from .i18n import tr


def legacy_path() -> str | None:
    """The file where an older review script kept the Codex limit (epoch): key legacy_codex_limit_file of the global
    config. Without the key the file is not read. It counts while it is in the future, so the old script and revo
    see the same limit. revo never writes it."""
    try:
        p = config.read_global()[0].get("legacy_codex_limit_file")
    except config.ConfigError:
        return None   # config.load reports a broken config
    return os.path.expanduser(p) if p else None


def state_dir() -> str:
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "revolver")


def path() -> str:
    return os.path.join(state_dir(), "limits.json")


def _read(p: str) -> dict:
    try:
        with open(p) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


@contextmanager
def _locked():
    os.makedirs(state_dir(), exist_ok=True)
    with open(os.path.join(state_dir(), "limits.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _write(data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=state_dir(), prefix=".limits-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _legacy() -> dict:
    p = legacy_path()
    if not p:
        return {}
    try:
        with open(p) as f:
            until = int(f.read().strip())
    except (OSError, ValueError):
        return {}
    # source lives only in memory (for revo ls/status --json): this record never goes into limits.json
    return {"codex": {"until": until, "reason": tr(f"{os.path.basename(p)} (прежний скрипт ревью)",
                                                   f"{os.path.basename(p)} (old review script)"), "seen_at": None,
                      "source": "legacy"}}


def all_limits(now: float | None = None, active_only: bool = True) -> dict:
    now = time.time() if now is None else now
    data = _read(path())
    for k, v in _legacy().items():
        if v["until"] > now and v["until"] > (data.get(k) or {}).get("until", 0):
            data[k] = v
    if active_only:
        data = {k: v for k, v in data.items() if isinstance(v, dict) and v.get("until", 0) > now}
    return data


def until(key: str, now: float | None = None) -> int | None:
    v = all_limits(now).get(key)
    return int(v["until"]) if v else None


def set_limit(key: str, until_ts: int, reason: str) -> None:
    with _locked():
        data = _read(path())
        # id: two equal records of different sessions within one second must differ (clear_if compares whole records)
        data[key] = {"until": int(until_ts), "reason": reason, "seen_at": int(time.time()), "id": uuid.uuid4().hex}
        _write(data)


def snapshot(key: str) -> tuple:
    """The limit record as is: (our record or None, the legacy limit or None). Comparing snapshots shows whether
    someone wrote a new limit while the server was being asked."""
    return _read(path()).get(key), (_legacy().get(key) or {}).get("until")


def clear_if(key: str, rec) -> bool:
    """Removes our record only if it is still rec (the one seen before the probe). Otherwise another session has
    written a fresh limit: leave it, return False."""
    with _locked():
        data = _read(path())
        if data.get(key) != rec:
            return False
        if rec is not None:
            del data[key]
            _write(data)
    return True


def reset(key: str | None = None) -> list[str]:
    """Removes a limit (all of them without key). Returns the removed keys. The legacy limit file is not touched:
    the old script reads it; while it is in the future the Codex limit stays visible here too, and the CLI says so."""
    with _locked():
        data = _read(path())
        keys = [k for k in data if key is None or k == key]
        for k in keys:
            del data[k]
        _write(data)
    return keys
