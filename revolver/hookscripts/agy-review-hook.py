#!/usr/bin/env python3
"""agy PreToolUse hook (~/.gemini/config/hooks.json) for headless reviews by revo (and agy-review).

Why: in `agy -p` a call outside permissions.allow is not refused but needs confirmation; there is nobody to ask,
and agy aborts the whole run. The hook answers with an explicit allow or deny with a reason, so the model gets the
refusal and goes on with the review. Active only with AGY_REVIEW=1. Any other agy gets an empty answer, no decision:
agy 1.5.27 then leaves the call to its own permissions and other hooks. "{}" is not that: agy 1.5.27 refuses the
call (checked with agy -p). "ask" there (as for agy 1.4) made agy 1.5.27+ prompt on every call, "always allow"
included. Since 1.5.25 a hook that fails, times out or prints invalid JSON
lets the call through, so in a review every failure of this script still ends in an explicit deny.

Rules in settings.json (command(cat), command(rg)…) check only the start of a command, and a hook that repeats them
lets through:
  - rg --pre / --pre-glob (running programs); git diff/show --output=… and sed -n 'w file' (writing files);
  - any paths in arguments (cat ~/.ssh/id_rsa, .env) and a working directory Cwd outside the repository;
  - a symlink from the repository to the outside (a path checked without realpath);
  - read_url_content with file:///…, list_dir and others, unless the matcher in hooks.json is ".*".
So: only reading inside the root of the current repository (realpath) is allowed; secret files and directories
(.env*, *.pem, id_*, .git/…) are refused; every command has a flag allowlist; unquoted $, ~, globs and
substitutions are refused, since the shell would expand them after the check.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys

AGY_BRAIN = os.path.realpath(os.path.expanduser("~/.gemini/antigravity-cli/brain"))
LOG = os.path.expanduser("~/.gemini/antigravity-cli/agy-review-hook.log")
ALLOW = {"decision": "allow"}

# agy rules do not let compound commands through: refuse them explicitly
COMPOUND = re.compile(r"[|;&<>`\n\r]|\$\(")
# Secrets inside the repository: a file or directory name in the path
SECRET_NAME = re.compile(
    r"^(\.env(\..+)?|\.envrc|.+\.(pem|key|p12|pfx|jks|keystore|kdbx|ovpn)|id_(rsa|dsa|ecdsa|ed25519)(\..+)?|"
    r"\.netrc|\.pgpass|\.npmrc|\.pypirc|\.htpasswd|credentials(\..+)?|.*secrets?(\.[a-z]+)?)$", re.I)
SECRET_OK = re.compile(r"^\.env\.(example|sample|dist|template)$", re.I)
SECRET_DIRS = {".git", ".ssh", ".gnupg", ".aws", ".kube", ".docker"}

ONLY_REPO = ("Only files of the current repository may be read. Do not request files outside it; go on with the "
             "review using the repository files.")
NO_SECRET = "Secret files (.env, keys, .git/…) are not needed for the review. Go on without them."
STDIN = "There is no stdin in this run: name a file."


def deny(reason: str) -> dict:
    return {"decision": "deny", "reason": reason}


def unquote(v) -> str:
    """In agy logs arguments also appear as "\\"/path\\"": strip the extra JSON layer."""
    s = str(v or "")
    if len(s) >= 2 and s[0] == s[-1] == '"':
        try:
            s = json.loads(s)
        except ValueError:
            pass
    return s


def git_toplevel(cwd: str) -> str | None:
    try:
        p = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    top = p.stdout.decode().strip() if p.returncode == 0 else ""
    return os.path.realpath(top) if top else None


def repo_root(cwd: str) -> str:
    return git_toplevel(cwd) or os.path.realpath(cwd)


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def norm(raw: str, cwd: str) -> str:
    """The model writes the same file in different ways: "README.md", "//Users/…", "/System/Volumes/Data/Users/…".
    No normpath before realpath: the kernel resolves "symlink/../.." physically, and lexical collapsing would give
    another path (.claude/skills/x/../../../.gitconfig escaped to $HOME that way)."""
    p = raw if os.path.isabs(raw) else os.path.join(cwd, raw)
    p = "/" + p.lstrip("/")
    if p.startswith("/System/Volumes/Data/"):
        p = p[len("/System/Volumes/Data"):]
    return os.path.realpath(p)


def is_secret(rel: str) -> bool:
    for part in rel.split("/"):
        # APFS is case-insensitive by default: .Git/config is the same .git/config
        if part.lower() in SECRET_DIRS or (SECRET_NAME.match(part) and not SECRET_OK.match(part)):
            return True
    return False


def path_error(raw: str, cwd: str, root: str, brain_ok: bool = False) -> str | None:
    if raw.startswith("~") or "$" in raw:
        return ONLY_REPO
    if raw == "-":
        return STDIN
    real = norm(raw, cwd)
    if brain_ok and inside(real, AGY_BRAIN):
        return None
    if not inside(real, root):
        return ONLY_REPO
    if is_secret(os.path.relpath(real, root)):
        return NO_SECRET
    return None


def walk_secret(tops: list[str], root: str) -> str | None:
    """The first secret in the rg search area, from the file system itself. What rg will see cannot be guessed from
    git: .ignore/.rgignore with "!" open both git-excluded and hidden files to it; git ls-files does not enter nested
    repositories and submodules, rg does. So walk everything, hidden files included, without following symlinks
    (rg without -L does not follow them either); .git (of the root or of a nested repository) is a secret too."""
    for top in tops:
        if os.path.isfile(top) or os.path.islink(top):
            if is_secret(os.path.relpath(top, root)):
                return top
            continue
        for d, dirs, files in os.walk(top, followlinks=False):
            for n in dirs + files:
                p = os.path.join(d, n)
                if is_secret(os.path.relpath(p, root)):
                    return p
    return None


def secret_files(root: str) -> list[str]:
    """Tracked secret files: git grep (and git history) would show them."""
    cmd = ["git", "-C", root, "ls-files", "-z"]
    try:
        out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [os.path.join(root, f) for f in out.decode("utf-8", "replace").split("\0") if f and is_secret(f)]


def search_error(roots: list[str], cwd: str, root: str) -> str | None:
    """git grep over a directory with a tracked secret would read it (for rg see walk_secret)."""
    tops = [norm(r, cwd) for r in roots] or [norm(cwd, cwd)]
    hit = [s for s in secret_files(root) if any(inside(s, t) for t in tops)]
    if hit:
        return (f"the search area contains secret files ({os.path.relpath(hit[0], root)}): search specific "
                "files or directories without them")
    return None


def unquoted_special(cmd: str) -> bool:
    """$, ~, globs, braces and a backslash outside quotes would be expanded by the shell after the hook's check;
    $ is expanded inside double quotes too. For zsh also ( ) grouping in globs and "=command" at a word start."""
    q, prev = "", " "
    for ch in cmd:
        if q == "'":
            if ch == "'":
                q = ""
        elif q == '"':
            if ch == '"':
                q = ""
            elif ch in "$\\`":
                return True
        elif ch in "'\"":
            q = ch
        elif ch in "$*?[{\\()" or (ch == "=" and prev.isspace()):
            return True
        elif ch == "~" and (prev.isspace() or prev in "=:"):
            # a tilde expands at a word start and after = or : (HEAD~1 is a revision, leave it)
            return True
        prev = ch
    return False


# --- command flags ---
# Spec: (short without value, short with value, long without value, long with value, numbers)
Spec = tuple


def parse(args: list[str], spec: Spec):
    """Returns (positionals, flag values {flag: [values]}) or an error string."""
    s_noval, s_val, l_noval, l_val, numeric = spec
    pos, vals, i = [], {}, 0
    while i < len(args):
        a = args[i]
        if a == "--":
            pos += args[i + 1:]
            break
        if a.startswith("--"):
            name, eq, val = a.partition("=")
            if name in l_noval and not eq:
                vals.setdefault(name, [])
            elif name in l_val:
                if not eq:
                    i += 1
                    if i >= len(args):
                        return f"flag {name} has no value"
                    val = args[i]
                vals.setdefault(name, []).append(val)
            else:
                return f"flag {name} is not allowed"
        elif a.startswith("-") and len(a) > 1:
            if numeric and re.fullmatch(r"-\d+", a):
                i += 1
                continue
            j = 1
            while j < len(a):
                c = a[j]
                if c in s_noval:
                    vals.setdefault("-" + c, [])
                    j += 1
                elif c in s_val:
                    val = a[j + 1:]
                    if not val:
                        i += 1
                        if i >= len(args):
                            return f"flag -{c} has no value"
                        val = args[i]
                    vals.setdefault("-" + c, []).append(val)
                    break
                else:
                    return f"flag -{c} is not allowed"
        else:
            pos.append(a)
        i += 1
    return pos, vals


SPECS = {
    "cat": ("nbsvetAu", "", set(), set(), False),
    "head": ("qv", "nc", set(), {"--lines", "--bytes"}, True),
    "tail": ("qvr", "nc", set(), {"--lines", "--bytes"}, True),
    "wc": ("lcmwL", "", {"--lines", "--bytes", "--chars", "--words"}, set(), False),
    "ls": ("lahAtSrRd1FpsiGnoT@e", "", set(), set(), False),
    "stat": ("LnqrsxF", "ft", set(), set(), False),
    "file": ("bLhiIzkpNrs", "", {"--mime", "--mime-type", "--mime-encoding", "--brief"}, set(), False),
    # no -r/-R/-d (recursion would pick up .env), -f (patterns from a file)
    "grep": ("nivwxFEGlLcohHsqIUZa", "ABCem", {"--line-number", "--ignore-case", "--word-regexp", "--line-regexp",
             "--fixed-strings", "--extended-regexp", "--files-with-matches", "--files-without-match", "--count",
             "--only-matching", "--no-filename", "--with-filename", "--invert-match", "--quiet", "--text"},
             {"--context", "--after-context", "--before-context", "--regexp", "--max-count", "--color",
              "--colour", "--binary-files"}, True),
    # no --pre/--pre-glob (running programs), -z (decompressors), -L (symlinks), -u/--hidden/--no-ignore and
    # -g/--glob (they lift .gitignore, where .env files go), -f (patterns from a file)
    "rg": ("niSswxFlcovHNUPIq", "ABCemtTM", {"--line-number", "--no-line-number", "--ignore-case", "--smart-case",
           "--case-sensitive", "--word-regexp", "--line-regexp", "--fixed-strings", "--files-with-matches",
           "--files-without-match", "--count", "--count-matches", "--only-matching", "--invert-match",
           "--with-filename", "--no-filename", "--no-heading", "--heading", "--column", "--multiline", "--pcre2",
           "--files", "--vimgrep", "--json", "--stats", "--trim", "--quiet"},
           {"--context", "--after-context", "--before-context", "--regexp", "--max-count", "--type", "--type-not",
            "--max-columns", "--sort", "--sortr", "--max-depth", "--color"}, True),
}

GIT_SUBS = {"diff", "log", "show", "status", "blame", "grep", "rev-parse", "ls-files", "cat-file", "submodule"}
# A flag allowlist per subcommand rather than a denylist of dangerous ones: reviews kept finding new bypasses
# (abbreviated long flags, joined short ones, -L<range>:<file>, -e<pattern>). A flag not in the list is refused.
_LOG_NOVAL_L = {"--patch", "--no-patch", "--stat", "--numstat", "--shortstat", "--name-only", "--name-status",
                "--oneline", "--graph", "--decorate", "--no-decorate", "--all", "--reverse", "--first-parent",
                "--no-merges", "--merges", "--ignore-all-space", "--ignore-space-change", "--ignore-blank-lines",
                "--word-diff", "--no-color", "--color", "--cached", "--staged", "--text", "--no-ext-diff",
                "--no-textconv", "--summary", "--compact-summary", "--full-index", "--abbrev-commit",
                "--no-abbrev-commit", "--raw", "--exit-code", "--quiet", "--find-renames", "--find-copies",
                "--relative", "--minimal", "--histogram", "--patience", "--follow", "--source", "--all-match",
                "--regexp-ignore-case", "--pickaxe-all", "--pickaxe-regex", "--no-renames", "--date-order",
                "--topo-order", "--left-right", "--boundary", "--full-diff", "--no-walk", "--branches", "--tags",
                "--remotes", "--abbrev", "--submodule", "--dirstat", "--pretty"}
# git takes a value for a flag with an optional value (--color[=…], --stat[=…]) only after "=". Such flags are in
# both lists: without "=" parse treats them as flags without a value and does not eat the next word; otherwise the
# hook and git would disagree on which word is the pattern and which the revision (git grep --color x HEAD:secret).
_LOG_VAL_L = {"--diff-filter", "--date", "--pretty", "--format", "--since", "--until", "--after", "--before",
              "--author", "--committer", "--grep", "--max-count", "--skip", "--unified", "--stat", "--word-diff",
              "--color", "--abbrev", "--decorate", "--submodule", "--dirstat", "--inter-hunk-context"}
_LOG = ("pusawbRWzEFiMC", "nUSG", _LOG_NOVAL_L, _LOG_VAL_L, True)
GIT_SPECS = {
    "diff": _LOG, "log": _LOG, "show": _LOG,
    "blame": ("wsflntpeMC", "L", {"--porcelain", "--line-porcelain", "--show-name", "--show-number", "--root",
                                  "--show-stats", "--color-lines", "--color-by-age", "--abbrev"},
              {"--date", "--abbrev"}, False),
    "grep": ("nivlLchHEFPGoqIwWp", "eABCm", {"--line-number", "--ignore-case", "--invert-match",
             "--files-with-matches", "--files-without-match", "--count", "--no-filename", "--extended-regexp",
             "--fixed-strings", "--perl-regexp", "--basic-regexp", "--only-matching", "--quiet", "--heading",
             "--break", "--column", "--cached", "--full-name", "--name-only", "--all-match", "--and", "--or",
             "--not", "--word-regexp", "--show-function", "--function-context", "--text", "--color"},
             {"--regexp", "--after-context", "--before-context", "--context", "--max-count", "--max-depth",
              "--color"}, True),
    "status": ("sbzvu", "", {"--short", "--branch", "--porcelain", "--long", "--ignored", "--untracked-files",
               "--show-stash", "--ahead-behind", "--no-ahead-behind", "--renames", "--no-renames", "--column"},
               {"--porcelain", "--untracked-files", "--ignored", "--column"}, False),
    "rev-parse": ("q", "", {"--abbrev-ref", "--short", "--verify", "--show-toplevel", "--git-dir",
                  "--is-inside-work-tree", "--symbolic-full-name", "--quiet", "--show-prefix", "--show-cdup",
                  "--absolute-git-dir"}, {"--short", "--abbrev-ref"}, False),
    "ls-files": ("cmodszt", "", {"--cached", "--modified", "--others", "--deleted", "--stage",
                 "--exclude-standard", "--full-name", "--error-unmatch", "--directory", "--no-empty-directory",
                 "--eol"}, set(), False),
    "cat-file": ("ptse", "", set(), set(), False),
}
# values of these flags are numbers
GIT_NUMERIC = {"-n", "-U", "-A", "-B", "-C", "-m", "--max-count", "--skip", "--unified", "--after-context",
               "--before-context", "--context", "--max-depth", "--abbrev", "--inter-hunk-context"}
NEED_FILE = {"cat", "head", "tail", "wc", "grep", "file", "stat"}


def git_arg_error(a: str, root: str) -> str | None:
    """Any git argument (a flag, its value, a revision, a path): secrets stay hidden, from history too."""
    if a == "-":
        return STDIN
    # a magic pathspec (:(top), :(literal), :!…) bypasses the name check, and a review does not need it
    if ":(" in a or re.match(r"^:[!^/]", a):
        return f"magic pathspec {a} is not allowed"
    # rev:path, -L<range>:<file>, pathspec
    p = re.sub(r"^(\./|/)+", "", a.rsplit(":", 1)[-1])
    if p and is_secret(p):
        return NO_SECRET
    if any(ch in p for ch in "*?["):
        # a quoted glob pathspec: git matches it against all files itself, secrets included
        if any(fnmatch.fnmatch(os.path.relpath(s, root), p) or fnmatch.fnmatch(os.path.basename(s), p)
               for s in secret_files(root)):
            return NO_SECRET
    return None


def git_error(args: list[str], cwd: str, root: str) -> str | None:
    sub, rest = args[0], args[1:]
    # git only in the work tree of the reviewed repository itself. In a nested repository (or outside git) a path to
    # a neighbouring directory is "outside the tree", and git diff falls back to --no-index, recursively, with .env
    # files inside directories.
    if git_toplevel(cwd) != root:
        return "git only in the work tree of the reviewed repository, not in a nested repository"
    if sub == "submodule":
        return None if rest == ["status"] else "of git submodule only status is allowed"
    parsed = parse(rest, GIT_SPECS[sub])
    if isinstance(parsed, str):
        return f"git {sub}: {parsed}"
    pos, vals = parsed
    # A git grep pattern ('/api/v1', '$user') is not a path, so the path check does not apply to it. Only an explicit
    # -e/--regexp pattern skips the secret check; an implicit one (the first positional) is checked: the hook's guess
    # of which word is the pattern may differ from git's, and then a revision HEAD:secret would pass as a "pattern".
    explicit = vals.get("-e", []) + vals.get("--regexp", []) if sub == "grep" else []
    if sub == "grep" and not explicit and pos:
        pos = pos[1:]
    unchecked = list(explicit)
    for a in rest:
        # the pattern as a separate word, joined to -e or after --regexp=
        bare = a[2:] if a.startswith("-e") else a[len("--regexp="):] if a.startswith("--regexp=") else a
        if sub == "grep" and bare in unchecked:
            unchecked.remove(bare)
            continue
        e = git_arg_error(a, root)
        if e:
            return e
    bad = [v for f in GIT_NUMERIC & set(vals) for v in vals[f] if not v.isdigit()]
    if bad:
        return f"git {sub}: value {bad[0]!r} must be a number"
    # git diff with a path outside the work tree switches to --no-index by itself and reads any file
    # (git diff /etc/hosts a.php). Revisions (HEAD~1, origin/main, HEAD:a.php) resolve inside the root and pass.
    for w in pos:
        e = path_error(w, cwd, root)
        if e:
            return e
    if sub == "grep":
        # git grep searches tracked files. The area is the existing paths (from cwd); a word that is not a path is a
        # revision, and it covers the whole tree.
        roots = [w if os.path.exists(norm(w, cwd)) else root for w in pos]
        return search_error(roots, cwd, root)
    return None


SED_SCRIPT = re.compile(r"^((\d+|\$)(,(\d+|\$|\+\d+))?|/[^/\\]*/(,/[^/\\]*/)?)p$")


def command_error(argv: list[str], cwd: str, root: str) -> str | None:
    cmd, args = argv[0], argv[1:]
    if cmd == "git":
        if not args or args[0] not in GIT_SUBS:
            return "allowed: git diff/log/show/status/blame/grep/rev-parse/ls-files/cat-file/submodule status"
        return git_error(args, cwd, root)
    if cmd == "sed":
        # GNU sed permutes arguments: "sed -n '1p' -i a.php" edits in place; files starting with "-" are refused
        if len(args) < 3 or args[0] != "-n" or not SED_SCRIPT.match(args[1]) or \
                any(a.startswith("-") for a in args[2:]):
            return "sed only in the form: sed -n '10,20p' file"
        files = args[2:]
    elif cmd == "php":
        if len(args) < 2 or args[0] != "-l" or any(a.startswith("-") for a in args[1:]):
            return "php only as: php -l file"
        files = args[1:]
    elif cmd in SPECS:
        if cmd == "rg" and os.environ.get("RIPGREP_CONFIG_PATH"):
            # an rg config with --hidden/--no-ignore would bypass the argument check; revo removes it
            return "rg with a user config (RIPGREP_CONFIG_PATH) is not allowed: search with git grep"
        parsed = parse(args, SPECS[cmd])
        if isinstance(parsed, str):
            return parsed
        pos, vals = parsed
        files = pos
        if cmd in ("grep", "rg") and not ({"-e", "--regexp"} & set(vals)) and "--files" not in vals:
            files = pos[1:]  # the first positional is the pattern
        # without a file these commands wait for stdin, and the headless run hangs until the timeout
        if cmd in NEED_FILE and not files:
            return f"{cmd}: name a file"
    else:
        return "command not allowed"
    for f in files:
        e = path_error(f, cwd, root)
        if e:
            return e
    if cmd == "rg" and "--files" not in vals:
        # rg walks directories: it may read a secret in the search area (git-excluded, hidden or in a nested
        # repository too)
        hit = walk_secret([norm(f, cwd) for f in files] or [cwd], root)
        if hit:
            return (f"the search area contains secret files or .git ({os.path.relpath(hit, root)}): use rg on "
                    "specific files and directories without them, and git grep for the whole repository")
    return None


ALLOWED_TEXT = ("Only single read commands are allowed, without pipes, cd, &&, redirections, $(...), $ and ~: "
                "git diff/log/show/status/blame/grep, rg, grep (no -r), cat, head, tail, sed -n 'N,Mp', wc, ls, "
                "stat, file, php -l, and only on files of the current repository.")


def decide(name: str, args: dict, workspace: str):
    """Returns (target for the log, hook answer)."""
    root = repo_root(workspace)
    if name in ("view_file", "read_file"):
        raw = unquote(args.get("AbsolutePath") or args.get("Path"))
        e = path_error(raw, workspace, root, brain_ok=True)
        return raw, (deny(e) if e else ALLOW)
    if name == "list_dir":
        raw = unquote(args.get("DirectoryPath"))
        e = path_error(raw, workspace, root, brain_ok=True)
        return raw, (deny(e) if e else ALLOW)
    if name == "run_command":
        cmd = unquote(args.get("CommandLine")).strip()
        cwd = unquote(args.get("Cwd")) or workspace
        e = path_error(cwd, workspace, root)
        if e:
            return cmd, deny("The command's working directory must be inside the repository. " + ALLOWED_TEXT)
        cwd = norm(cwd, workspace)
        if not cmd or COMPOUND.search(cmd) or unquoted_special(cmd):
            return cmd, deny("This command is not allowed in this review. " + ALLOWED_TEXT)
        try:
            argv = shlex.split(cmd)
        except ValueError:
            return cmd, deny("The command could not be parsed. " + ALLOWED_TEXT)
        e = command_error(argv, cwd, root) if argv else "empty command"
        return cmd, (deny(f"Command not allowed ({e}). " + ALLOWED_TEXT) if e else ALLOW)
    return "", deny("This tool is not needed for the review: only reading repository files and the allowed "
                    "commands. No network, subagents or writing.")


def main():
    if os.environ.get("AGY_REVIEW") != "1":
        return   # no output: no decision (see the docstring)
    call, data = {}, {}
    try:
        data = json.load(sys.stdin)
        call = data.get("toolCall") or {}
        workspace = os.path.realpath((data.get("workspacePaths") or [os.environ.get("PWD", "/")])[0])
        target, out = decide(call.get("name", ""), call.get("args") or {}, workspace)
    except Exception as e:  # a hook failure is a refusal: agy would let a crashed hook's call through
        target, out = "", deny(f"Internal check error: {type(e).__name__}. Go on with the review using the repository files.")
    if not isinstance(call, dict):
        call = {}
    # the answer first, the run log record last (below).
    # ASCII escapes: printing must not fail on a lone surrogate or an ASCII locale, or agy lets the call through
    print(json.dumps(out), flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(json.dumps({"tool": call.get("name"), "target": str(target)[:200],
                                "decision": out.get("decision", "pass")}, ensure_ascii=False) + "\n")
    except (OSError, ValueError):   # ValueError: UnicodeEncodeError on a lone surrogate or an ASCII locale
        pass
    runlog = os.environ.get("REVO_AGY_RUNLOG")
    if runlog:
        # revo checks after the run that every tool call agy reports was answered here (a failed hook lets it
        # through). The last thing the hook does: a hook killed by agy's timeout before it exits (in the log write
        # above, say) leaves no record, so its call counts as unanswered
        try:
            with open(runlog, "a") as f:
                f.write(json.dumps({"conv": data.get("conversationId") if isinstance(data, dict) else None,
                                    "step": data.get("stepIdx") if isinstance(data, dict) else None,
                                    "decision": out.get("decision")}) + "\n")
        except (OSError, ValueError):
            pass

if __name__ == "__main__":
    main()
