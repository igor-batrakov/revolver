"""Codex CLI: `codex review`, with account-limit detection."""
from __future__ import annotations

import json
import os
import re
import select
import shutil
import subprocess
import time
from datetime import datetime, timedelta

from ..i18n import tr
from ..target import Target, hard_task
from .base import (DEFAULT_MODEL, DiscoverError, Result, capture_reviewer, git_root, say, tail_bytes,
                   timeout_message)

NAME = "codex"
DISPLAY = "Codex"
VENDOR = "Codex"   # the product name for a GUI (revo engines --json); DISPLAY stays in revo's own output lines
EFFORTS = ("low", "medium", "high", "xhigh", "max")
HARD = True
MODELS = ("gpt-6.1-sol", "gpt-6-astra")

# a short answer (< 800 characters) with these words is a model refusal, not a review
REFUSAL = re.compile(r"usage limit|rate.?limit|quota|exhausted|429|too many requests|not supported|unknown model|"
                     r"does not exist|unavailable", re.I)
# "try again at 12:20 PM" and the newer "try again at Oct 23rd, 2026 12:21 AM"
RESET = re.compile(r"try again at ((?:[A-Z][a-z]{2} \d{1,2}(?:st|nd|rd|th)?, \d{4} )?[0-9]{1,2}:[0-9]{2} ?[AP]M)",
                   re.I)
PROBE_TIMEOUT = 10   # s; the answer usually comes within a second


def model_name(block) -> str:
    return block.model


def permissions() -> str:
    """-c permissions=…: a Codex permission profile "read only the repository root" (SECURITY.md).

    The stock read-only sandbox of `codex review` reads any file, outside the repository and in $HOME alike. With
    this profile `cat ~/…` gives "Operation not permitted" while repository files are readable. Besides the root and
    the system minimum (:minimal): the install directories of codex, git and rg (the sandbox cannot start codex
    and git without them) and the Command Line Tools (/usr/bin/git on macOS is an xcrun shim). A whole install
    directory only outside $HOME: next to a binary in $HOME there may be tokens (~/.cargo/credentials.toml), so
    there only the binary's own directory."""
    home = os.path.realpath(os.path.expanduser("~"))

    def in_home(d: str) -> bool:
        return d == home or d.startswith(home + "/")

    def opens_home(d: str) -> bool:
        """The root, $HOME or its ancestor (/Users): opening such a directory opens every home directory."""
        return d == "/" or d == home or home.startswith(d.rstrip("/") + "/")

    dirs = set()
    for tool in ("codex", "git", "rg"):
        p = shutil.which(tool)
        if not p:
            continue
        real = os.path.realpath(p)
        # a binary right in $HOME (/Users/u/codex): only the file itself, not the directory.
        # Compare by realpath: otherwise $HOME behind a symlink (/var -> /private/var) is not recognised
        pdir = os.path.realpath(os.path.dirname(p))
        dirs.add(os.path.join(pdir, os.path.basename(p)) if opens_home(pdir) else pdir)
        brew = next((real.split(m)[0] for m in ("/Cellar/", "/Caskroom/") if m in real), None)
        bindir = os.path.dirname(real)
        prefix = os.path.dirname(bindir)
        if brew and not in_home(brew) and not opens_home(brew):
            # Homebrew: a binary loads libraries of neighbouring packages (git needs pcre2, gettext).
            # Packages hold no user data; the prefix's etc/ and var/ stay closed
            dirs.update(os.path.join(brew, d) for d in ("Cellar", "Caskroom", "opt", "lib"))
        elif os.path.basename(bindir) == "bin" and not in_home(prefix) and not opens_home(prefix):
            dirs.add(prefix)   # …/bin/<tool> outside $HOME: the install directory (libraries, libexec)
        else:
            dirs.add(real if opens_home(bindir) else bindir)
    try:
        xs = subprocess.run(["xcode-select", "-p"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=5).stdout.decode().strip()
    except (OSError, subprocess.SubprocessError):
        xs = ""
    xs = os.path.realpath(xs) if xs else ""
    if xs and not opens_home(xs):   # with DEVELOPER_DIR=$HOME, xcode-select -p returns $HOME
        dirs.add(xs)
    ex = excludes_file()
    if ex:
        dirs.add(ex)   # global git excludes, so that git status in the sandbox does not show excluded files
    # linked worktree and submodule: the git directory is outside the root, and git status/diff/show need it
    root = git_root()
    for flag in ("--git-dir", "--git-common-dir"):
        try:
            d = subprocess.run(["git", "rev-parse", "--path-format=absolute", flag], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=5).stdout.decode().strip()
        except (OSError, subprocess.SubprocessError):
            d = ""
        d = os.path.realpath(d) if d else ""
        if d and not (d == root or d.startswith(root + "/")) and not opens_home(d):
            dirs.add(d)
    extra = "".join(f", {toml_str(d)}=\"read\"" for d in sorted(dirs))
    secrets = "".join(f", {toml_str(g)}=\"deny\"" for g in SECRET_GLOBS)
    return ('permissions={revo-review={filesystem={":root"="deny", ":minimal"="read", '
            f'":workspace_roots"={{"."="read"{secrets}}}{extra}}}, network={{enabled=false}}}}}}')


# Secrets inside the repository: the root is readable, these are not. The same names and directories as
# SECRET_NAME and SECRET_DIRS of the agy and claude hooks (tests/test_codex_profile.py keeps them in sync), except
# .git: git does not work without it. The Codex sandbox is case-insensitive here (`codex sandbox`: UPPER.PEM is
# closed by **/*.pem).
SECRET_GLOBS = ("**/.env", "**/.env.*", "**/.envrc", "**/*.pem", "**/*.key", "**/*.p12", "**/*.pfx", "**/*.jks",
                "**/*.keystore", "**/*.kdbx", "**/*.ovpn", "**/id_rsa*", "**/id_dsa*", "**/id_ecdsa*",
                "**/id_ed25519*", "**/.netrc", "**/.pgpass", "**/.npmrc", "**/.pypirc", "**/.htpasswd",
                "**/credentials", "**/credentials.*", "**/*secret", "**/*secret.*", "**/*secrets", "**/*secrets.*",
                "**/.ssh/**", "**/.gnupg/**", "**/.aws/**", "**/.kube/**", "**/.docker/**")


def _git_config(key: str) -> str:
    """The effective value with git's usual precedence (environment > repository > global > system): moving it into
    the sandbox must not override the repository's own core.excludesFile."""
    try:
        return subprocess.run(["git", "config", "--get", key], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=5).stdout.decode().strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def toml_str(s: str) -> str:
    """A TOML basic string. json.dumps(ensure_ascii=False): characters outside the BMP (an emoji in a worktree name)
    stay as they are; with ensure_ascii they would become a surrogate pair \\ud83e\\uddea, which TOML rejects. DEL is
    not allowed in a TOML basic string, so it is escaped."""
    return json.dumps(s, ensure_ascii=False).replace("\x7f", "\\u007f")


def excludes_file() -> str | None:
    """git excludes file: core.excludesFile or the default $XDG_CONFIG_HOME/git/ignore. git resolves a relative path
    from the work tree root, not from the current directory."""
    ex = os.path.expanduser(_git_config("core.excludesFile")) or os.path.join(
        os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "git", "ignore")
    ex = os.path.join(git_root(), ex)   # join keeps an absolute ex as is
    return os.path.realpath(ex) if os.path.isfile(ex) else None


def git_env() -> dict:
    """codex environment: git without ~/.gitconfig and the system config. The sandbox denies reading them and git
    fails ("fatal: unable to access ~/.gitconfig"), while ~/.gitconfig must stay closed (url.insteadOf may hold
    tokens). The user's own core.excludesFile is passed separately (git finds the default path itself): otherwise
    Codex would show the model files excluded only globally. Through GIT_CONFIG_PARAMETERS (like `git -c`), not
    GIT_CONFIG_COUNT/KEY_n: Codex strips variables with KEY in the name from command environments, the counter
    stays, and git fails with "missing config key GIT_CONFIG_KEY_0"."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    ex = _git_config("core.excludesFile")
    if ex:
        # git's format: 'key'='value', always in single quotes (shlex.quote leaves "simple" paths unquoted)
        item = "'core.excludesFile'='" + os.path.expanduser(ex).replace("'", "'\\''") + "'"
        env["GIT_CONFIG_PARAMETERS"] = " ".join(x for x in (os.environ.get("GIT_CONFIG_PARAMETERS"), item) if x)
    return env


def argv(block, target: Target) -> list[str]:
    # mcp_servers={}: the review needs no MCP servers from ~/.codex/config.toml (docker, playwright…), it is faster
    # without them. `codex review` does not take its own prompt together with a target flag: a regular review is the
    # built-in reviewer with a flag (rules come from AGENTS.md); --hard is our own prompt with the target in the text.
    if target.hard:
        tgt = [hard_task(target)]
    elif target.kind == "uncommitted":
        tgt = ["--uncommitted"]
    elif target.kind == "base":
        tgt = ["--base", target.ref]
    else:
        tgt = ["--commit", target.ref]
    model = [] if block.model == DEFAULT_MODEL else ["-c", f'model="{block.model}"']
    return ["codex", "review", *model, "-c", f'model_reasoning_effort="{block.effort}"',
            "-c", "mcp_servers={}", "-c", 'default_permissions="revo-review"', "-c", permissions()] + tgt


def reset_until(reset_at: str, now: float, max_wait: int) -> int:
    """The reset time is local, today; if it has passed, tomorrow. Codex does not give a time zone, and it has been
    seen not to match the local one (said 12:20 PM when it was 11:55 local) — hence at most max_wait seconds."""
    until = None
    if reset_at:
        try:
            dated = re.match(r"([A-Za-z]{3}) (\d{1,2})(?:st|nd|rd|th)?, (\d{4}) (.+)$", reset_at)
            if dated:   # with a date, the date sets the day
                mon, day, year, hm = dated.groups()
                hm = re.sub(r"\s+", "", hm).upper()
                t = datetime.strptime(f"{mon} {day} {year} {hm}", "%b %d %Y %I:%M%p")
                until = t.timestamp()
                if until <= now:   # the date has passed (time zone mismatch): max_wait, as for an undated time
                    until = None
            else:
                t = datetime.strptime(re.sub(r"\s+", "", reset_at).upper(), "%I:%M%p")
                d = datetime.fromtimestamp(now).replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
                until = d.timestamp()
                if until <= now:
                    until = (d + timedelta(days=1)).timestamp()
        except ValueError:
            until = None
    if until is None or until > now + max_wait:
        until = now + max_wait
    return int(until)


def _rpc(method: str, params: dict | None = None):
    """One read-only request to `codex app-server` (initialize, initialized, the request); its `result` object, or
    None on an error, a timeout or no answer. Only the methods named by the callers below are ever sent."""
    try:
        p = subprocess.Popen(["codex", "app-server", "-c", "mcp_servers={}"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    end = time.monotonic() + PROBE_TIMEOUT
    buf = b""
    req = {"id": 2, "method": method, **({"params": params} if params is not None else {})}
    try:
        for msg in ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "revolver", "version": "1"}}},
                    {"method": "initialized"}, req):
            p.stdin.write(json.dumps(msg).encode() + b"\n")
        p.stdin.flush()
        while time.monotonic() < end:
            if not select.select([p.stdout], [], [], max(0.0, end - time.monotonic()))[0]:
                break
            chunk = os.read(p.stdout.fileno(), 65536)
            if not chunk:
                break
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for ln in lines:
                try:
                    m = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(m, dict) and m.get("id") == 2:
                    r = m.get("result")
                    return r if isinstance(r, dict) else None
    except OSError:
        pass
    finally:
        p.kill()
        p.wait()
    return None


def available() -> bool | None:
    """Whether the account limit is lifted, according to the server: `codex app-server` -> initialize ->
    `account/rateLimits/read`, field `ordinaryUsageAllowed`. One request, no model call, no quota spent. None means
    unknown (no field, error, timeout); recovery is not inferred from percentages or reset times, as the protocol
    schema says. Manual limit resets (`account/rateLimitResetCredit/consume`) are never touched: spending them is
    the user's decision. Only this field is read from the answer — not the account, plan or balance."""
    v = (_rpc("account/rateLimits/read") or {}).get("ordinaryUsageAllowed")
    return v if isinstance(v, bool) else None


def discover() -> list[dict]:
    """Models the account can pick (`revo models`): `model/list` of `codex app-server`, hidden ones left out, one page
    of up to 100. Read-only, no model call. Efforts are those of the model that revo also allows (EFFORTS)."""
    r = _rpc("model/list", {"includeHidden": False, "limit": 100})
    if r is None or not isinstance(r.get("data"), list):
        raise DiscoverError("no_answer", tr("codex app-server не ответил на model/list",
                                            "codex app-server gave no answer to model/list"))
    out = []
    for m in r["data"]:
        if not isinstance(m, dict) or m.get("hidden") is True or not isinstance(m.get("model"), str):
            continue
        eff = [e.get("reasoningEffort") for e in m.get("supportedReasoningEfforts") or []
               if isinstance(e, dict) and isinstance(e.get("reasoningEffort"), str) and e["reasoningEffort"]]
        # None: the provider gave no efforts (no data, default_efforts); [] only when it gave some and none is ours
        out.append({"id": m["model"], "efforts": [e for e in EFFORTS if e in eff] if eff else None})
    return out


def run(block, target: Target, ctx) -> Result:
    # from the repository root: it becomes the Codex workspace root, and the profile opens exactly it for reading
    rc, out, stopped = capture_reviewer(argv(block, target), env=git_env(), cwd=git_root(),
                                        timeout=ctx.review_timeout)
    res = Result(ok=False, rc=rc, raw=out)
    if stopped:
        # before the "ERROR:" parsing: the partial log may hold "usage limit" text from the code it read, and a
        # stopped run is not a limit (a limit would open the limit fallbacks and keep Codex out for every session)
        res.kind = "fail"
        if stopped == "timeout":
            say(ctx.prefix, timeout_message(block.model, ctx.review_timeout))
        return res
    refused = len(out) < 800 and REFUSAL.search(out) is not None
    # an account limit (not a model refusal): "ERROR: You've hit your usage limit … try again at 12:20 PM". Only the
    # last "ERROR:" line counts, the final codex error: `codex review` output also contains the code it read, and that
    # code may have its own "usage limit" and "try again at …" (both have been taken for a limit before: a reset time
    # from revo's own tests and a "model is at capacity" error next to such a comment)
    err = [ln for ln in out.split("\n") if ln.startswith("ERROR:")]
    if rc != 0 and err and re.search("usage limit", err[-1], re.I):
        found = RESET.findall(err[-1])
        res.reset_at = found[-1] if found else ""
        res.until = reset_until(res.reset_at, time.time(), ctx.limit_max_wait)
        res.kind = "limit"
    if rc != 0 or not out or refused:
        if res.kind != "limit":
            res.kind = "fail"
        say(ctx.prefix, tr(f"{block.model} — нет ревью (код {rc}): ", f"{block.model} — no review (exit {rc}): ")
            + tail_bytes(out, 400))
        return res
    # `codex review` prints its whole work log (hundreds of KB): all of it goes to a log file, the screen gets the
    # summary after the last "codex" line. Joined with "/" rather than os.path.join: the path in the output stays
    # byte for byte as in the replaced script (`${TMPDIR:-/tmp}/…`, with `//`)
    tag = f"-{block.id}" if ctx.tag_logs else ""
    log = (os.environ.get("TMPDIR") or "/tmp") + f"/{ctx.prefix}-{os.getpid()}-{block.model}{tag}.log"
    with open(log, "w") as f:
        f.write(out + "\n")
    lines = out.split("\n")
    idx = max((i for i, ln in enumerate(lines) if ln == "codex"), default=-1)
    summary = "\n".join(lines[idx + 1:]).rstrip("\n")
    if not summary:
        summary = tail_bytes(out + "\n", 3000).rstrip("\n")
    res.ok, res.kind, res.log = True, "ok", log
    res.text = f"{summary}\n" + tr(f"(полный ход ревью: {log})", f"(full review log: {log})")
    return res
