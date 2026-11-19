"""Shared by engine adapters: the run result, the review format check, running a CLI."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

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
    kind: str = "ok"         # ok | limit (account limit, only Codex for now) | fail
    log: str | None = None
    until: int | None = None  # until when the engine is limited (only when the CLI said so)
    reset_at: str = ""       # reset time as the CLI wrote it
    notes: list[str] = field(default_factory=list)
    too_big: bool = False    # kind=fail, but the change is over the engine's size limit: limit fallbacks take it over


def capture(argv: list[str], env: dict | None = None, stdin_null: bool = True,
            cwd: str | None = None) -> tuple[int, str]:
    """Like OUT=$(cmd 2>&1) in bash: stdout and stderr together, trailing newlines stripped."""
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=cwd,
                           stdin=subprocess.DEVNULL if stdin_null else None)
    except OSError as e:
        return 127, f"{argv[0]}: {e.strerror}"
    return p.returncode, p.stdout.decode("utf-8", "replace").rstrip("\n")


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
