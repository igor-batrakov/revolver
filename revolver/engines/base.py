"""Shared by engine adapters: the run result, the review format check, running a CLI."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

from ..i18n import tr

DEFAULT_MODEL = "default"   # no model is passed to the CLI, it uses its own

# An answer in review format: «Замечаний нет» / "No issues found" or a numbered list (for Gemini and Claude anything
# else is not a review). Both phrases in any language: the reviewer may answer in another language than asked
NO_ISSUES = re.compile(r"Замечаний нет|No issues found")
REVIEW_FORMAT = re.compile(r"Замечаний нет|No issues found|^[ \t*#>-]*1[.)]", re.M)


class DiscoverError(Exception):
    """An engine's model list could not be fetched (`revo models`). `code` is machine-readable; the message never holds
    a key, a token or the provider's answer text."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Result:
    ok: bool
    rc: int = 0
    text: str = ""           # what to print as the review
    raw: str = ""            # the whole CLI output
    kind: str = "ok"         # ok | limit (a Codex account limit, or too big for gemini/vertex) | fail
    log: str | None = None
    until: int | None = None  # until when the engine is limited (only when the CLI said so)
    reset_at: str = ""       # reset time as the CLI wrote it
    too_big: bool = False    # kind=fail, but the change is over the engine's size limit: limit fallbacks take it over
    stopped: bool = False    # the run hit the time ceiling or was cancelled: no retry
    # gemini/vertex: the outcome of each HTTP attempt (a status code or "network" / "timeout" / "cut"), e.g. [429, 200]
    http_attempts: list = field(default_factory=list)
    # gemini/vertex: usageMetadata of an HTTP 200 answer, also when it is not a review (Google billed it):
    # {"prompt", "candidates", "thoughts", "total"}
    tokens: dict = field(default_factory=dict)


def capture(argv: list[str], env: dict | None = None, stdin_null: bool = True,
            cwd: str | None = None) -> tuple[int, str]:
    """Like OUT=$(cmd 2>&1) in bash: stdout and stderr together, trailing newlines stripped."""
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=cwd,
                           stdin=subprocess.DEVNULL if stdin_null else None)
    except OSError as e:
        return 127, f"{argv[0]}: {e.strerror}"
    return p.returncode, p.stdout.decode("utf-8", "replace").rstrip("\n")


# Reviewer CLIs (codex, claude) run in their own process group, so a timeout kills the whole tree. Such a group no
# longer gets Ctrl+C from the terminal with revo: the running ones are kept here, and the CLI's signal handler kills
# them (cancel). Nothing here takes a lock (threading.Event does): the handler runs in the main thread, which may be
# inside capture_reviewer or inside the handler itself (a second signal). set add/discard, list(set) and a list item
# assignment are atomic under the GIL.
_ACTIVE: set = set()       # running reviewer Popen objects
_STARTING: set = set()     # ids of threads between "about to start a CLI" and "registered it"
_CANCEL_SIG = [0]          # the signal that cancelled the run; 0 — not cancelled
TERM_GRACE = 5   # s between SIGTERM and SIGKILL, and the longest wait for the output after SIGKILL
START_WAIT = 5   # s the handler waits for a CLI being started by another thread to be registered


def _killpg(p: subprocess.Popen, sig: int) -> None:
    """Signal p's group only while p itself is not reaped: after wait() its pid (= the group id) may be reused.
    An exited but unreaped leader (a zombie) still holds the id."""
    if p.returncode is None:
        try:
            os.killpg(p.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def _leader_exited(p: subprocess.Popen) -> bool | None:
    """Whether the CLI process has exited, without reaping it (WNOWAIT): the group id stays reserved. None where
    os.waitid is missing (macOS before Python 3.10): the caller then waits the whole grace period."""
    if not hasattr(os, "waitid"):
        return None
    try:
        return os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None
    except ChildProcessError:
        return True


def kill_reviewers() -> None:
    procs = list(_ACTIVE)
    for p in procs:
        _killpg(p, signal.SIGTERM)
    for p in procs:
        _killpg(p, signal.SIGKILL)


def cancel(signum: int) -> bool:
    """Called from the CLI's signal handler (main thread): mark the run cancelled and kill every reviewer group,
    including one a worker thread is starting right now (waited for up to START_WAIT). False when the main thread
    itself is starting a CLI: capture_reviewer sees the flag right after and stops it there."""
    if not _CANCEL_SIG[0]:
        _CANCEL_SIG[0] = signum
    main = threading.main_thread().ident
    end = time.monotonic() + START_WAIT
    while (_STARTING - {main}) and time.monotonic() < end:
        time.sleep(0.01)
    kill_reviewers()
    return main not in _STARTING


def cancelled() -> bool:
    return bool(_CANCEL_SIG[0])


def raise_cancel() -> None:
    """The exception a cancelled run ends with in the main thread."""
    if _CANCEL_SIG[0] == signal.SIGINT:
        raise KeyboardInterrupt
    raise SystemExit(128 + _CANCEL_SIG[0])


def _cancelled_here() -> tuple[int, str, str]:
    """A cancel seen by capture_reviewer: the main thread ends the run, a worker returns "cancel"."""
    if threading.get_ident() == threading.main_thread().ident:
        raise_cancel()
    return 1, "", "cancel"


def capture_reviewer(argv: list[str], env: dict | None = None, cwd: str | None = None,
                     timeout: int | None = None, stdin_null: bool = True) -> tuple[int, str, str]:
    """capture for a reviewer CLI with a time limit: (exit code, output, stopped), stopped is "" — finished,
    "timeout" or "cancel". On the timeout the whole process group gets SIGTERM, then SIGKILL; subprocess.run(timeout=)
    would kill only the CLI itself and then wait for the output its children still hold. The caller checks stopped
    before reading the output: a partial log is neither an answer nor a limit."""
    tid = threading.get_ident()
    _STARTING.add(tid)
    try:
        # checked after joining _STARTING: a cancel either waits for this start or is seen here
        if cancelled():
            return _cancelled_here()
        try:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=cwd,
                                 stdin=subprocess.DEVNULL if stdin_null else None, start_new_session=True)
        except OSError as e:
            if cancelled():
                return _cancelled_here()
            return 127, f"{argv[0]}: {e.strerror}", ""
        _ACTIVE.add(p)
    finally:
        _STARTING.discard(tid)
    stopped, out = "", b""
    try:
        if cancelled():
            # the signal came while this thread was starting the CLI
            kill_reviewers()
            return _cancelled_here()
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            stopped = "timeout"
            # the leader is not reaped until the group got its last signal: a member that ignores SIGTERM outlives
            # a CLI that obeyed it, and the group id must not be reused before the SIGKILL
            _killpg(p, signal.SIGTERM)
            end = time.monotonic() + TERM_GRACE
            # without waitid a zombie leader cannot be told from a live one without reaping it: wait the grace out
            while not _leader_exited(p) and time.monotonic() < end:
                time.sleep(0.05)
            _killpg(p, signal.SIGKILL)
            try:
                out, _ = p.communicate(timeout=TERM_GRACE)
            except subprocess.TimeoutExpired:
                # a helper that left the group (its own session) still holds the output: give up on it
                p.stdout.close()
                p.wait()
    finally:
        # Ctrl+C or another exception while waiting: the group must not outlive the wait
        if p.poll() is None:
            _killpg(p, signal.SIGKILL)
            p.wait()
        _ACTIVE.discard(p)
    if cancelled():
        stopped = "cancel"
    return p.returncode, (out or b"").decode("utf-8", "replace").rstrip("\n"), stopped


def timeout_message(model: str, seconds: int | None) -> str:
    s = seconds or 0
    ru, en = (f"{s // 60} мин", f"{s // 60} min") if s % 60 == 0 else (f"{s} с", f"{s} s")
    return tr(f"{model} — нет ревью: не ответил за {ru} (review_timeout_min), процесс остановлен",
              f"{model} — no review: no answer in {en} (review_timeout_min), the process was stopped")


def git_root() -> str:
    """Repository root (realpath): the read boundary for reviewers. revo runs only inside a git repository."""
    p = subprocess.run(["git", "rev-parse", "--show-toplevel"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return os.path.realpath(p.stdout.decode().strip() or ".")


def reviewer_env(**extra: str) -> dict:
    """Reviewer environment (agy, claude) without RIPGREP_CONFIG_PATH. A user rg config with --hidden/--no-ignore
    would read ignored secrets past the command check in the hook."""
    env = dict(os.environ, **extra)
    env.pop("RIPGREP_CONFIG_PATH", None)
    return env


def head_bytes(s: str, n: int) -> str:
    return s.encode()[:n].decode("utf-8", "ignore")


def tail_bytes(s: str, n: int) -> str:
    return s.encode()[-n:].decode("utf-8", "ignore")


def say(prefix: str, msg: str) -> None:
    print(f"{prefix}: {msg}", file=sys.stderr, flush=True)
