"""The agy hook in ~/.gemini/config/hooks.json (SECURITY.md). Without it the Gemini reviewer reads anything, so an
agy block does not run until the hook is installed (closed by default).

The hook counts as installed when an entry with matcher ".*" runs a file whose sha256 equals the package's
hookscripts/agy-review-hook.py. A stale copy does not count: it may lack later fixes. hooks.json is a hook registry
without secrets, so it may be read; no other agy settings are read.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import time

from .config import ConfigError, write_atomic
from .i18n import tr

SRC = os.path.join(os.path.dirname(os.path.realpath(__file__)), "hookscripts", "agy-review-hook.py")
ENTRY = "revolver-agy-review"
MATCHER = ".*"


def registry_path() -> str:
    return os.path.expanduser("~/.gemini/config/hooks.json")


def install_path() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "revolver", "agy-review-hook.py")


def _sha(p: str) -> str | None:
    try:
        with open(p, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except (OSError, ValueError):
        return None


def _registry() -> tuple[bytes | None, dict]:
    p = registry_path()
    try:
        with open(p, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return None, {}
    except OSError as e:
        raise ConfigError(f"{p}: {e.strerror}", "io_error")
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise ConfigError(f"{p}: {e}", "registry_invalid")
    if not isinstance(data, dict):
        raise ConfigError(f"{p}: " + tr("ожидался объект JSON", "a JSON object expected"), "registry_invalid")
    return raw, data


def _commands(data: dict):
    """(entry name, matcher, command) for every PreToolUse hook in the registry."""
    for name, entry in data.items():
        groups = entry.get("PreToolUse") if isinstance(entry, dict) else None
        for g in groups if isinstance(groups, list) else []:
            hooks = g.get("hooks") if isinstance(g, dict) else None
            for h in hooks if isinstance(hooks, list) else []:
                if isinstance(h, dict) and h.get("type") == "command" and isinstance(h.get("command"), str):
                    yield name, g.get("matcher"), h["command"]


def _words(command: str) -> list[str]:
    if "\0" in command:
        return []   # NUL in a path: open/access would raise ValueError; such an entry is simply not a hook
    try:
        return shlex.split(command)
    except ValueError:
        return []


def _scripts(command: str) -> list[str]:
    return [os.path.expanduser(w) for w in _words(command) if w.endswith(".py")]


def _runs(command: str) -> str | None:
    """The script the command really runs: only the form "<python> -I <file.py>" (as install writes it), and only if
    the interpreter is there. In "python3 -c '…' hook.py" the hook is just an argument while the -c code runs, so
    such a command does not count."""
    words = _words(command)
    # paths as python gets them: no expanduser (the shell does not expand a quoted tilde);
    # the script must be an absolute path, the interpreter an absolute path or a name from PATH
    if len(words) != 3 or words[1] != "-I" or not words[2].endswith(".py") or not os.path.isabs(words[2]):
        return None
    exe = words[0]
    # the interpreter: python/pypy of any build (python3.13t, pypy3) or exactly the one install would write
    if exe != sys.executable and (not re.match(r"^(python|pypy)[0-9.]*t?$", os.path.basename(exe))
                                  or (os.sep in exe and not os.path.isabs(exe))):
        return None
    # isfile: X_OK on a directory means search, not execute; which checks for a file itself
    ok = os.path.isfile(exe) and os.access(exe, os.X_OK) if os.sep in exe else shutil.which(exe) is not None
    return words[2] if ok else None


def status() -> dict:
    """{"ok", "code", "message", "hook", "stale"}: hook is the active hook file, stale the entries with a stale copy."""
    src = _sha(SRC)
    if src is None:
        return {"ok": False, "code": "hook_source_missing", "message": tr(f"нет {SRC}", f"missing {SRC}"), "hook": None, "stale": []}
    try:
        _, data = _registry()
    except ConfigError as e:
        return {"ok": False, "code": e.code, "message": str(e), "hook": None, "stale": []}
    hook, stale = None, []
    for name, matcher, command in _commands(data):
        run = _runs(command)
        if run and _sha(run) == src and matcher == MATCHER:
            hook = hook or run
        elif any(os.path.basename(s) == os.path.basename(SRC) for s in _scripts(command)):
            stale.append(name)
    if hook:
        return {"ok": True, "code": "ok", "message": tr(f"хук {hook}", f"hook {hook}"), "hook": hook, "stale": stale}
    if stale:
        return {"ok": False, "code": "hook_stale",
                "message": tr(f"хук в {registry_path()} ({', '.join(stale)}) не совпадает с {SRC}, matcher не «.*», "
                              "команда не «python -I <файл>» или нет интерпретатора",
                              f"the hook in {registry_path()} ({', '.join(stale)}) differs from {SRC}, its matcher is "
                              "not \".*\", its command is not \"python -I <file>\" or the interpreter is missing"),
                "hook": None, "stale": stale}
    return {"ok": False, "code": "hook_missing", "message": tr(f"хука ревью нет в {registry_path()}", f"no review hook in {registry_path()}"), "hook": None,
            "stale": []}


def plan() -> dict:
    """What install will do: the registry entry and where the hook copy goes."""
    dest = install_path()
    command = f"{shlex.quote(sys.executable)} -I {shlex.quote(dest)}"
    return {"entry": ENTRY, "dest": dest, "registry": registry_path(),
            "value": {"PreToolUse": [{"matcher": MATCHER,
                                      "hooks": [{"type": "command", "command": command, "timeout": 10}]}]}}


def install() -> dict:
    """Copies hookscripts/agy-review-hook.py to install_path() and writes ENTRY into the registry. Other entries are
    left alone; the old registry is backed up next to it. An unreadable registry is not rewritten. After writing,
    status() is checked."""
    p = plan()
    raw, data = _registry()
    backup = None
    try:
        with open(SRC, "rb") as f:
            hook = f.read()
        os.makedirs(os.path.dirname(p["dest"]), exist_ok=True)
        write_atomic(p["dest"], hook)
        os.makedirs(os.path.dirname(p["registry"]), exist_ok=True)
        # the registry is shared with agy and the user, with no common lock: if it changed since reading, do not
        # overwrite someone else's edit. A window between this check and rename remains (accepted, SECURITY.md):
        # the command is manual and one-off
        if _registry()[0] != raw:
            raise ConfigError(tr(f"{p['registry']} изменился во время установки — повторите", f"{p['registry']} changed during the install — retry"), "registry_changed", exit=4)
        if raw is not None:
            backup = f"{p['registry']}.bak-revo-{time.strftime('%Y%m%d-%H%M%S')}"
            with open(backup, "xb") as f:
                f.write(raw)
        data[ENTRY] = p["value"]
        write_atomic(p["registry"], (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())
    except OSError as e:
        raise ConfigError(tr("установка хука: ", "hook install: ") + f"{e.strerror or e}", "io_error")
    st = status()
    if not st["ok"]:
        raise ConfigError(tr("хук записан, но проверка не прошла: ", "the hook was written, but the check failed: ") + st["message"], "hook_install_failed")
    return {**p, "backup": backup, "stale": st["stale"]}
