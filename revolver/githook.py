"""The git pre-push hook of revo --auto: a push waits until the commits that need a review have one (exit 0 in the
journal). Installed per repository into the hooks directory git uses (core.hooksPath included). Another pre-push
hook already there is copied to pre-push.revo-prev (created exclusively) and runs first with the same input; the
hook file is replaced atomically, under a lock; nothing is overwritten."""
from __future__ import annotations

import fcntl
import os
import shlex
import shutil
import stat
import sys
import tempfile

from . import config
from .auto import git
from .i18n import tr

MARKER = "# revo pre-push hook (revolver)"
PREV = "pre-push.revo-prev"


def launcher() -> str:
    """How the hook calls revo: this very launcher (a source checkout's revo or the installed console script)."""
    exe = os.path.realpath(sys.argv[0])
    if os.path.isfile(exe) and os.access(exe, os.X_OK):
        return shlex.quote(exe)
    return f"{shlex.quote(sys.executable)} {shlex.quote(exe)}"


def script() -> str:
    return f"""#!/bin/sh
{MARKER}: installed by `revo hook pre-push --yes`
# git passes the pushed refs on stdin: the previous hook (if any) and revo get the same lines
input=$(cat)
feed() {{ if [ -n "$input" ]; then printf '%s\\n' "$input"; fi; }}
prev="$(dirname "$0")/{PREV}"
if [ -x "$prev" ]; then
  feed | "$prev" "$@" || exit $?
fi
feed | {launcher()} pre-push "$@"
"""


def hooks_dir() -> str:
    # git gives it relative to the current directory and honours core.hooksPath
    return os.path.abspath(git("rev-parse", "--git-path", "hooks").strip())


def plan() -> dict:
    d = hooks_dir()
    dest = os.path.join(d, "pre-push")
    prev = os.path.join(d, PREV)
    cur = None
    if os.path.lexists(dest):
        try:
            with open(dest, encoding="utf-8", errors="replace") as f:
                cur = f.read()
        except OSError:
            cur = ""
    ours = cur is not None and MARKER in cur
    if cur is not None and not ours and os.path.lexists(prev):
        raise config.ConfigError(tr(f"{dest} — чужой хук, а {prev} уже есть: разберитесь вручную, revo их не трогает",
                                    f"{dest} is another hook and {prev} already exists: sort it out by hand, revo "
                                    "leaves both alone"), "hook_conflict")
    top = os.path.realpath(git("rev-parse", "--show-toplevel").strip())
    real = os.path.realpath(d)
    # the default .git/hooks lies under the top level too, but git never tracks it: only a core.hooksPath in the
    # work tree is visible
    gitdirs = {os.path.realpath(git("rev-parse", k).strip()) for k in ("--git-dir", "--git-common-dir")}
    inside = real.startswith(top + os.sep) and not any(real == g or real.startswith(g + os.sep) for g in gitdirs)
    return {"dir": d, "dest": dest, "prev": prev, "exists": cur is not None, "ours": ours,
            "same": ours and cur == script(), "inside_worktree": inside}


def _keep_prev(dest: str, prev: str) -> None:
    """A copy of the other hook as prev, created exclusively (an existing prev is never overwritten); dest itself
    stays in place until the atomic replace, so there is no moment without a pre-push hook."""
    if os.path.islink(dest):
        os.symlink(os.readlink(dest), prev)   # FileExistsError if prev appeared meanwhile
        return
    st = os.stat(dest)
    with open(dest, "rb") as src, open(prev, "xb") as out:
        shutil.copyfileobj(src, out)
    os.chmod(prev, stat.S_IMODE(st.st_mode))


def install() -> dict:
    d = hooks_dir()
    os.makedirs(d, exist_ok=True)
    # one install at a time: two installers must not both see "another hook, no prev"
    with open(os.path.join(d, ".revo-pre-push.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            p = plan()   # again, under the lock
            if p["same"]:
                return p
            fd, tmp = tempfile.mkstemp(dir=d, prefix=".revo-pre-push-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(script())
                os.chmod(tmp, 0o755)
                if p["exists"] and not p["ours"]:
                    _keep_prev(p["dest"], p["prev"])
                os.replace(tmp, p["dest"])
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            return p
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
