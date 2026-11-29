"""revo --auto: the review level from the commits themselves (docs/SPEC-stage4-auto.md).

0 — no review (plain-text notes, small; the unreviewed level-0 commits are a debt with a limit), 1 — a light review
(the first required block, effort medium), 2 — the full chain, adversarial when a risky path or sign is found. The
level is computed from git only; an agent may raise it (--min, --hard), never lower it.

Commits come first, the review after: the range is from the newest commit a review covered (exit 0) up to HEAD.
The journal (~/.local/state/revolver/repos/<repository>/journal.jsonl) keeps every decision; covered ranges in it are
what the pre-push hook checks. Only git is run here: no network, no reviewer CLIs.
"""
from __future__ import annotations

import fcntl
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field

from . import config, state
from .i18n import tr

ZERO = re.compile(r"^0+$")


# --- git ---

# what is assessed must be what a push sends: no replace refs (refs/replace would show another tree and parents);
# no network: a partial clone must not fetch missing objects (git 2.44+; an older git ignores the variable)
GIT_ENV = dict(os.environ, GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")


def _run(args: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.quotePath=false", *args], env=GIT_ENV, **kw)


def git(*args: str, ok_codes=(0,)) -> str:
    """git output as text. Our own calls never use external diff drivers or textconv (a repository config could run
    a program), and paths come unquoted."""
    p = _run(list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode not in ok_codes:
        raise config.ConfigError(tr(f"git {' '.join(args[:2])}: {p.stderr.decode(errors='replace').strip()}",
                                    f"git {' '.join(args[:2])}: {p.stderr.decode(errors='replace').strip()}"),
                                 "git_error")
    return p.stdout.decode("utf-8", "replace")


def git_ok(*args: str) -> bool:
    return _run(list(args), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def rev(ref: str) -> str | None:
    p = _run(["rev-parse", "--verify", "--quiet", ref + "^{commit}"], stdout=subprocess.PIPE,
             stderr=subprocess.DEVNULL)
    return (p.stdout.decode().strip() or None) if p.returncode == 0 else None


def is_ancestor(a: str, b: str) -> bool:
    return git_ok("merge-base", "--is-ancestor", a, b)


def empty_tree() -> str:
    return git("hash-object", "-t", "tree", "/dev/null").strip()


def rev_list(*rng: str) -> list[tuple[str, list[str]]]:
    """(commit, parents), oldest first."""
    out = []
    for line in git("rev-list", "--reverse", "--parents", *rng, "--").splitlines():
        parts = line.split()
        if parts:
            out.append((parts[0], parts[1:]))
    return out


def commits(base: str | None, head: str) -> list[tuple[str, list[str]]]:
    """From base (exclusive; None — from the root) to head."""
    return rev_list(f"{base}..{head}") if base else rev_list(head)


# --- what one commit changes ---

@dataclass
class Change:
    path: str
    old_path: str | None
    status: str          # A M D R C T (first letter)
    old_mode: str
    new_mode: str
    added: int = 0
    deleted: int = 0
    binary: bool = False


@dataclass
class Added:
    path: str
    line: int
    text: str


def changes(parent: str, c: str) -> list[Change]:
    """git diff-tree --raw --numstat -z: raw records first, then numstat ones, in the same order."""
    # -C: copies from files changed in the same commit come as C (a copy of an unchanged file is a new file: finding
    # those needs --find-copies-harder over the whole tree for every commit)
    toks = git("diff-tree", "-r", "-z", "-M", "-C", "--raw", "--numstat", "--no-ext-diff", parent, c, "--").split("\0")
    raw: list[Change] = []
    num: list[tuple[str, str, str]] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        if not t:
            i += 1
            continue
        if t.startswith(":"):
            old_mode, new_mode, _, _, st = t[1:].split(" ")[:5]
            if st[0] in "RC":
                raw.append(Change(toks[i + 2], toks[i + 1], st[0], old_mode, new_mode))
                i += 3
            else:
                raw.append(Change(toks[i + 1], None, st[0], old_mode, new_mode))
                i += 2
        else:
            a, d, rest = t.split("\t", 2)
            if rest == "":   # a rename: "a\td\t" then the old and the new path
                num.append((a, d, toks[i + 2]))
                i += 3
            else:
                num.append((a, d, rest))
                i += 1
    by_path = {p: (a, d) for a, d, p in num}
    for ch in raw:
        a, d = by_path.get(ch.path, ("0", "0"))
        if a == "-" or d == "-":
            ch.binary = True
        else:
            ch.added, ch.deleted = int(a), int(d)
    return raw


HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def added_lines(parent: str, c: str) -> list[Added]:
    """Added lines with their numbers in the new file. Hunk lengths are counted, so an added line that looks like a
    header ("+++ b/x") is still content."""
    out = git("diff-tree", "-r", "-M", "-C", "-p", "-U0", "--no-color", "--no-ext-diff", "--no-textconv",
              "--src-prefix=a/", "--dst-prefix=b/", parent, c, "--")
    res: list[Added] = []
    path, old_left, new_left, line = None, 0, 0, 0
    for s in out.split("\n"):
        if old_left > 0 or new_left > 0:
            if s.startswith("+"):
                if path is not None:
                    res.append(Added(path, line, s[1:]))
                line += 1
                new_left -= 1
            elif s.startswith("-"):
                old_left -= 1
            elif s.startswith("\\"):
                pass   # "\ No newline at end of file"
            else:   # should not happen with -U0; leave the hunk rather than misread the rest
                old_left = new_left = 0
            continue
        if s.startswith("diff --git "):
            path = None
        elif s.startswith("+++ "):
            p = s[4:]
            if p == "/dev/null":
                path = None
            else:
                p = _unquote(p)
                path = p[2:] if p.startswith("b/") else p
        else:
            m = HUNK.match(s)
            if m:
                old_left = int(m.group(1)) if m.group(1) is not None else 1
                line = int(m.group(2))
                new_left = int(m.group(3)) if m.group(3) is not None else 1
    return res


def _unquote(p: str) -> str:
    if len(p) >= 2 and p[0] == p[-1] == '"':
        try:
            return p[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape").encode("latin-1").decode(
                "utf-8", "replace")
        except (UnicodeError, ValueError):
            return p[1:-1]
    return p


# --- path rules ---

def match(path: str, pat: str) -> bool:
    """Without "/" the pattern matches any path component; with "/" the whole path (a leading **/ is optional)."""
    path, pat = path.lower(), pat.lower()
    if "/" not in pat:
        return any(fnmatch.fnmatchcase(part, pat) for part in path.split("/"))
    return fnmatch.fnmatchcase(path, pat) or (pat.startswith("**/") and fnmatch.fnmatchcase(path, pat[3:]))


def first_match(path: str, pats: list[str]) -> str | None:
    return next((p for p in pats if match(path, p)), None)


# --- secrets: a net, not a guarantee. The value itself is never printed or stored ---

SECRETS = [
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("api_key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    ("telegram_token", re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{33}\b")),
    # a literal assigned to a secret-looking name: letters and digits, 16+ characters, no spaces
    ("assignment", re.compile(r"(?i)(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)"
                              r"[\"']?\s*[:=]\s*[\"']([^\s\"'$<>{}()]{16,})[\"']")),
]
# Files the reviewers never read are secrets here too, or they would be pushed unseen. Left out on purpose: .npmrc,
# .envrc, *secret*, credentials* — often committed without a secret (a registry, direnv `use nix`, source code);
# their added lines still go through the SECRETS detectors.
SECRET_FILES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "id_rsa", "id_rsa.*",
                "id_ed25519", "id_ed25519.*", "id_ecdsa", "id_ecdsa.*", "id_dsa", "*.kdbx", "*.ovpn", ".netrc",
                ".pgpass", ".pypirc", ".htpasswd")
SECRET_DIRS = (".ssh", ".gnupg", ".aws")
SECRET_FILES_OK = (".env.example", ".env.sample", ".env.template", ".env.dist", "*.pub")


def _assignment_ok(v: str) -> bool:
    """A real-looking value: letters and digits both, not a placeholder."""
    low = v.lower()
    return (bool(re.search(r"[A-Za-z]", v)) and bool(re.search(r"\d", v))
            and not any(w in low for w in ("example", "changeme", "placeholder", "xxxx", "your_", "dummy")))


def secret_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    if any(fnmatch.fnmatchcase(name, p) for p in SECRET_FILES_OK):
        return False
    if any(d.lower() in SECRET_DIRS for d in path.split("/")[:-1]):
        return True
    return any(fnmatch.fnmatchcase(name, p) for p in SECRET_FILES)


def secret_kind(text: str) -> str | None:
    for kind, rx in SECRETS:
        # every match: a placeholder earlier in the line must not hide a real value after it
        for m in rx.finditer(text):
            if kind != "assignment" or _assignment_ok(m.group(1)):
                return kind
    return None


# --- the assessment ---

FENCE = re.compile(r"^\s{0,3}(```|~~~)")
HTML = re.compile(r"<\s*/?\s*[A-Za-z][A-Za-z0-9-]*(\s[^<>]*)?/?\s*>|<!--")
LONG_LINE = 500


@dataclass
class Reason:
    level: int
    code: str
    text: str
    path: str | None = None
    hard: bool = False

    def json(self) -> dict:
        return {"level": self.level, "code": self.code, "text": self.text, "path": self.path, "hard": self.hard}


@dataclass
class Assessment:
    base: str | None
    head: str
    base_source: str
    commits: list[str] = field(default_factory=list)
    level: int = 0
    hard: bool = False
    reasons: list[Reason] = field(default_factory=list)
    lines: int = 0
    files: int = 0
    secrets: list[dict] = field(default_factory=list)
    debt: dict = field(default_factory=dict)
    repo_config: str = "none"     # none | trusted | untrusted
    # files that look generated (logs, big non-code text): a hint only, the level does not depend on it
    generated: list[dict] = field(default_factory=list)

    def up(self, r: Reason) -> None:
        if any(x.code == r.code and x.path == r.path for x in self.reasons):
            return
        self.reasons.append(r)
        self.level = max(self.level, r.level)
        self.hard = self.hard or r.hard

    def summary(self, n: int = 3) -> str:
        top = sorted(self.reasons, key=lambda r: (-r.level, -r.hard))
        s = "; ".join(r.text for r in top[:n])
        if len(top) > n:
            s += tr(f"; и ещё {len(top) - n}", f"; and {len(top) - n} more")
        return s

    def json(self) -> dict:
        return {"level": self.level, "hard": self.hard, "base": self.base, "head": self.head,
                "base_source": self.base_source, "commits": self.commits, "lines": self.lines, "files": self.files,
                "reasons": [r.json() for r in self.reasons], "debt": self.debt or None, "secrets": self.secrets,
                "repo_config": self.repo_config, "generated": self.generated}


def safe(s: str) -> str:
    """File names come from the repository: control characters in them could clear the screen or hide a warning
    before a y/N question (revo accept) or fake the last line. Escaped wherever a path is printed."""
    return "".join(ch if ch.isprintable() or ch == "\t" else repr(ch)[1:-1] for ch in s)


def _at(path: str, what: str) -> str:
    return safe(f"{path}: {what}")


GENERATED_EXT = (".log", ".out")
GENERATED_LINES = 3000   # added lines in one non-code text file


def looks_generated(path: str, added: int, rules: dict) -> bool:
    """A log or a big non-code text file that nothing excludes yet; force2/min1 paths (lock files) are not hinted."""
    from .engines.gemini import is_code
    if first_match(path, rules.get("exclude", [])) or first_match(path, rules["force2"] + rules["min1"]):
        return False
    return path.lower().endswith(GENERATED_EXT) or (added >= GENERATED_LINES and not is_code(path, None))


def generated_text(a: Assessment, n: int = 3) -> str:
    top = sorted(a.generated, key=lambda g: -g["lines"])
    s = ", ".join(safe(f"{g['path']} (+{g['lines']})") for g in top[:n])
    if len(top) > n:
        s += tr(f" и ещё {len(top) - n}", f" and {len(top) - n} more")
    return tr(f"похоже на сгенерированное: {s} — если так, в .gitignore или auto.exclude в .revolver.json "
              f"(ревью это не меняет)",
              f"looks generated: {s} — if so, put it in .gitignore or auto.exclude in .revolver.json "
              f"(the review is not changed by this)")


def assess_commit(a: Assessment, c: str, parents: list[str], rules: dict, tree0: str) -> tuple[int, int, set]:
    """Adds the commit's reasons to a; returns its level, its changed lines and its paths."""
    parent = parents[0] if parents else tree0
    chs = changes(parent, c)
    lvl = 0
    paths = set()

    def up(level: int, code: str, text: str, path: str | None = None, hard: bool = False) -> None:
        nonlocal lvl
        lvl = max(lvl, level)
        a.up(Reason(level, code, text, path, hard))

    if len(parents) > 1:
        up(1, "merge", tr(f"слияние {c[:12]}", f"merge commit {c[:12]}"))
    lines = deleted = 0
    safe_paths = set()
    for ch in chs:
        p = ch.path
        paths.add(p)
        lines += ch.added + ch.deleted
        deleted += ch.deleted
        if ch.status != "D" and secret_file(p):
            a.secrets.append({"commit": c, "path": p, "line": None, "kind": "secret_file"})
        if ch.status == "D":
            up(2, "deleted", _at(p, tr("файл удалён", "file deleted")), p, True)
        elif ch.status in "RC":
            up(1, "renamed", _at(p, tr(f"переименован или скопирован из {ch.old_path}",
                                       f"renamed or copied from {ch.old_path}")), p)
        if ch.binary:
            up(1, "binary", _at(p, tr("бинарный файл", "binary file")), p)
        modes = {ch.old_mode, ch.new_mode}
        if "160000" in modes:
            up(2, "submodule", _at(p, tr("сабмодуль", "submodule")), p, True)
        elif "120000" in modes:
            up(1, "symlink", _at(p, tr("симлинк", "symlink")), p)
        elif ch.status in "MT" and ch.old_mode != ch.new_mode:
            up(1, "mode", _at(p, tr(f"права {ch.old_mode} → {ch.new_mode}", f"mode {ch.old_mode} → {ch.new_mode}")), p)
        elif ch.status != "D" and ch.new_mode == "100755":
            # an executable file is a script whatever its extension (run.md with a shebang): a new one and an edit of
            # one alike — commands added to it are code, so never level 0
            up(1, "mode", _at(p, tr("исполняемый файл", "executable file")), p)
        for q in filter(None, (p, ch.old_path)):
            pat = first_match(q, rules["force2"])
            if pat:
                up(2, "force_path", _at(q, tr(f"рискованный путь ({pat})", f"risky path ({pat})")), q, True)
                break
        if ch.status != "D" and not ch.binary and looks_generated(p, ch.added, rules) \
                and not any(g["path"] == p for g in a.generated):
            a.generated.append({"path": p, "lines": ch.added})
        pat = first_match(p, rules["min1"])
        if pat:
            up(1, "min_path", _at(p, tr(f"не для уровня 0 ({pat})", f"not for level 0 ({pat})")), p)
        elif first_match(p, rules["safe"]):
            safe_paths.add(p)
        elif ch.status != "D":
            up(1, "not_safe", _at(p, tr("не текстовая заметка", "not a plain-text note")), p)
    for ad in added_lines(parent, c):
        if ad.path not in paths:
            # the patch path did not parse back to a changed file: its content checks would be skipped — never level 0
            up(1, "unparsed_path", _at(ad.path, tr("путь в патче не распознан", "path in the patch not recognised")))
        kind = secret_kind(ad.text)
        if kind:
            a.secrets.append({"commit": c, "path": ad.path, "line": ad.line, "kind": kind})
        if len(ad.text) > LONG_LINE:
            up(1, "long_line", _at(ad.path, tr(f"строка {ad.line} длиннее {LONG_LINE} символов",
                                               f"line {ad.line} longer than {LONG_LINE} characters")), ad.path)
        if ad.path in safe_paths:
            if FENCE.match(ad.text):
                up(1, "code_block", _at(ad.path, tr(f"блок кода (строка {ad.line})", f"code block (line {ad.line})")),
                   ad.path)
            elif ad.line == 1 and ad.text.strip() == "---":
                up(1, "frontmatter", _at(ad.path, "frontmatter"), ad.path)
            elif HTML.search(ad.text):
                up(1, "html", _at(ad.path, tr(f"HTML (строка {ad.line})", f"HTML (line {ad.line})")), ad.path)
    l0 = rules["level0"]
    short = c[:12]
    if lines > l0["max_lines"]:
        up(1, "size0", tr(f"{short}: {lines} строк (уровень 0 — до {l0['max_lines']})",
                          f"{short}: {lines} lines (level 0 — up to {l0['max_lines']})"))
    if deleted > l0["max_deleted"]:
        up(1, "deleted_lines", tr(f"{short}: удалено {deleted} строк (уровень 0 — до {l0['max_deleted']})",
                                  f"{short}: {deleted} lines deleted (level 0 — up to {l0['max_deleted']})"))
    if len(paths) > l0["max_files"]:
        up(1, "files0", tr(f"{short}: {len(paths)} файлов (уровень 0 — до {l0['max_files']})",
                           f"{short}: {len(paths)} files (level 0 — up to {l0['max_files']})"))
    return lvl, lines, paths


def assess(cs: list[tuple[str, list[str]]], loaded: config.Loaded, base: str | None, head: str, base_source: str,
           min_level: int = 0, hard: bool = False) -> Assessment:
    rules = loaded.auto
    a = Assessment(base, head, base_source, [c for c, _ in cs])
    a.repo_config = "untrusted" if loaded.repo_ignored else ("trusted" if loaded.repo_sha else "none")
    tree0 = empty_tree() if any(not ps for _, ps in cs) else ""
    all_paths: set = set()
    for c, ps in cs:
        _, lines, paths = assess_commit(a, c, ps, rules, tree0)
        a.lines += lines
        all_paths |= paths
    a.files = len(all_paths)
    if not cs:
        return a
    if a.level == 0:
        d = rules["debt"]
        a.debt = {"commits": len(cs), "lines": a.lines, "max_commits": d["max_commits"], "max_lines": d["max_lines"]}
        if len(cs) > d["max_commits"] or a.lines > d["max_lines"]:
            a.up(Reason(1, "debt", tr(f"долг уровня 0: {len(cs)} коммитов, {a.lines} строк (предел "
                                      f"{d['max_commits']} коммита, {d['max_lines']} строк)",
                                      f"level 0 debt: {len(cs)} commits, {a.lines} lines (limit "
                                      f"{d['max_commits']} commits, {d['max_lines']} lines)")))
    if min_level:
        a.up(Reason(min_level, "requested", tr(f"поднято вручную (--min {min_level})",
                                               f"raised by request (--min {min_level})")))
    if hard:
        a.up(Reason(2, "requested_hard", tr("поднято вручную (--hard)", "raised by request (--hard)"), hard=True))
    if a.level == 1:
        l1 = rules["level1"]
        if a.lines > l1["max_lines"] or a.files > l1["max_files"]:
            a.up(Reason(2, "size1", tr(f"{a.lines} строк, {a.files} файлов (уровень 1 — до {l1['max_lines']} строк "
                                       f"и {l1['max_files']} файлов)",
                                       f"{a.lines} lines, {a.files} files (level 1 — up to {l1['max_lines']} lines "
                                       f"and {l1['max_files']} files)")))
    if loaded.repo_ignored:
        # the project's rules may have raised levels; without trust they are unknown: never lower than the full review
        a.up(Reason(2, "untrusted_config", tr(".revolver.json не доверен (revo trust) — правила проекта неизвестны",
                                              ".revolver.json is not trusted (revo trust) — the project's rules are unknown")))
    if a.level > 0:
        a.debt = {}
    return a


def secrets_text(a: Assessment, n: int = 3) -> str:
    def one(s: dict) -> str:
        where = f"{s['path']}:{s['line']}" if s.get("line") else s["path"]
        return f"{safe(where)} ({s['kind']}, {s['commit'][:12]})"
    s = "; ".join(one(x) for x in a.secrets[:n])
    if len(a.secrets) > n:
        s += tr(f"; и ещё {len(a.secrets) - n}", f"; and {len(a.secrets) - n} more")
    return s


# --- journal: one line per decision; covered ranges are the reviews with exit 0 ---

def repo_dir() -> str:
    common = os.path.realpath(git("rev-parse", "--git-common-dir").strip())
    key = hashlib.sha256(common.encode()).hexdigest()[:16]
    return os.path.join(state.state_dir(), "repos", key)


def journal_path() -> str:
    return os.path.join(repo_dir(), "journal.jsonl")


def record(entry: dict) -> None:
    """Appended under flock with fsync: two sessions do not interleave lines; a torn last line is skipped on read."""
    d = repo_dir()
    os.makedirs(d, exist_ok=True)
    line = json.dumps({"ts": int(time.time()), **entry}, ensure_ascii=False) + "\n"
    with open(os.path.join(d, "journal.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            p = os.path.join(d, "journal.jsonl")
            with open(p, "ab+") as f:
                # a torn last line (no newline) would swallow this record on read: start a new line first
                if f.seek(0, os.SEEK_END) > 0:
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b"\n":
                        line = "\n" + line
                f.write(line.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def journal(path: str | None = None) -> list[dict]:
    """This repository's journal, or the one at path (revo stats --all)."""
    try:
        with open(path or journal_path(), "rb") as f:
            lines = f.read().split(b"\n")
    except OSError:
        return []
    out = []
    for s in lines:
        # line by line, bytes first: a record torn inside a multibyte character is skipped, not fatal
        try:
            e = json.loads(s.decode("utf-8"))
        except ValueError:   # UnicodeDecodeError is a ValueError
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def covered_ranges() -> list[tuple[str | None, str]]:
    """(base, head) of reviews with exit 0, newest first. All of them: a forgotten old cover would make a reviewed
    commit unreviewed for pre-push."""
    out = []
    for e in reversed(journal()):
        if e.get("covered") is True and isinstance(e.get("head"), str):
            b = e.get("base")
            out.append((b if isinstance(b, str) else None, e["head"]))
    return out


def anchor(head: str, ref: str | None = None) -> tuple[str | None, str]:
    """Where the unreviewed range starts. From the newest journal entry on HEAD's history: a covered review — its
    head; any other decision (level 0, a failed review, a secret) — its base, so the unreviewed range keeps growing
    and the level-0 debt adds up. Without the journal: the upstream of the branch being looked at (ref, a local
    ref from pre-push; else the current branch, only when head is HEAD — another branch's tip against HEAD's
    upstream gives a wrong merge-base), else the parent of head; None for a root commit."""
    # the whole journal: a cap could skip the entry that starts the range and shrink it
    for e in reversed(journal()):
        if e.get("kind") == "accept":
            # revo accept covers old history for pre-push only: accepting an old commit must not move the start of
            # the unreviewed range back and send reviewed commits to review again
            continue
        h, b = e.get("head"), e.get("base")
        if not isinstance(h, str) or not is_ancestor(h, head):
            continue
        if e.get("covered") is True:
            return h, "journal"
        if b is None:
            return None, "journal"
        if isinstance(b, str) and is_ancestor(b, head):
            return b, "journal"
    if ref is not None:
        # git takes <branch>@{upstream}, not refs/heads/<branch>@{upstream}; a tag or other ref has no upstream
        up = rev(ref[len("refs/heads/"):] + "@{upstream}") if ref.startswith("refs/heads/") else None
    else:
        up = rev("@{upstream}") if head == rev("HEAD") else None
    if up:
        mb = git("merge-base", head, up, ok_codes=(0, 1)).strip()
        if mb:
            return mb, "upstream"
    p = rev(head + "^")
    if p:
        return p, "parent"
    return None, "root"


def uncovered(cs: list[tuple[str, list[str]]]) -> list[tuple[str, list[str]]]:
    """The commits of cs that no review with exit 0 covered (newest reviews first; stops once all are found)."""
    left = {c for c, _ in cs}
    for b, h in covered_ranges():
        if not left:
            break
        if not rev(h) or (b and not rev(b)):
            continue   # gone after a rebase or gc
        left -= {c for c, _ in commits(b, h)}
    return [x for x in cs if x[0] in left]


def entry(a: Assessment, loaded: config.Loaded, kind: str, exit_code: int, covered: bool, label: str = "",
          blocks: list | None = None, head_moved: bool = False) -> dict:
    """One journal record. blocks: per started block of a review (cli.blocks_summary) — telemetry for revo stats,
    inside the record rather than a line of its own: anchor() takes any record with a head as a decision."""
    extra = {}
    if blocks is not None:
        extra["blocks"] = blocks
    if head_moved:
        extra["head_moved"] = True
    return {"kind": kind, "repo": git("rev-parse", "--show-toplevel").strip(), "base": a.base, "head": a.head,
            "base_source": a.base_source, "commits": len(a.commits), "lines": a.lines, "files": a.files,
            "level": a.level, "hard": a.hard,
            "reasons": [{"code": r.code, "level": r.level, "path": r.path} for r in a.reasons],
            "secrets": len(a.secrets), "config_rev": loaded.rev, "repo_config": a.repo_config,
            "repo_sha": loaded.repo_sha, "exit": exit_code, "covered": covered, "label": label, **extra}


def null_sha(s: str) -> bool:
    return bool(ZERO.match(s))
