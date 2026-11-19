"""revo rule: the agent rule for revo --auto. Without it an agent never calls revo. Printed, or appended to the
project's AGENTS.md / CLAUDE.md with a backup next to it; the section marker keeps it from being added twice, and
the rest of the file is not touched."""
from __future__ import annotations

import os
import shutil
import time

from . import config
from .auto import git
from .i18n import tr

BEGIN = "<!-- revo rule -->"
END = "<!-- /revo rule -->"
FILES = ("AGENTS.md", "CLAUDE.md")


def text() -> str:
    body = tr(
        """## Код-ревью (Revolver)

Коммить, как закончен кусок работы. После коммита (или нескольких) из корня репозитория запусти `revo --auto`:
Revolver сам решает, нужно ли ревью и какое — 0 без ревью, 1 лёгкое, 2 полное. Уровень можно поднять
(`--min 1|2`, `--hard`), опустить нельзя.

- Поступи, как сказано в последней строке вывода. Код 0 — готово (ревью есть или не нужно); 3 — ревью неполное;
  1 — ревью нет, решение за пользователем; 6 — в коммитах секрет: не пушить, сообщить пользователю.
- Замечания исправь новым коммитом и снова `revo --auto`. Прогонов: уровень 1 — один, уровень 2 — не больше
  `revo rounds`.
- Не запускай `revo trust`, не правь конфиг и состояние Revolver, не пушь с `--no-verify`: это решает пользователь.""",
        """## Code review (Revolver)

Commit when a piece of work is done. After the commit (or several) run `revo --auto` from the repository root:
Revolver decides whether a review is needed and which — 0 none, 1 light, 2 full. You may raise the level
(`--min 1|2`, `--hard`), never lower it.

- Do what the last output line says. Exit 0 — done (reviewed, or no review needed); 3 — incomplete review;
  1 — no review, the user decides; 6 — a secret in the commits: do not push, tell the user.
- Fix findings in a new commit and run `revo --auto` again. Rounds: level 1 — one, level 2 — at most `revo rounds`.
- Never run `revo trust`, never edit Revolver's config or state, never push with `--no-verify`: the user decides.""")
    return f"{BEGIN}\n{body}\n{END}\n"


def target(name: str | None) -> str:
    top = git("rev-parse", "--show-toplevel").strip()
    if name is None:
        name = next((f for f in FILES if os.path.isfile(os.path.join(top, f))), FILES[0])
    if name not in FILES:
        raise config.ConfigError(tr(f"файл правила — {' или '.join(FILES)} в корне репозитория",
                                    f"the rule file is {' or '.join(FILES)} at the repository root"), "usage")
    p = os.path.join(top, name)
    if os.path.islink(p):
        raise config.ConfigError(tr(f"{p} — симлинк: revo в него не пишет", f"{p} is a symlink: revo does not write to it"),
                                 "symlink")
    return p


def append(p: str) -> dict:
    """Appends the rule; returns {"added": bool, "backup": path | None}."""
    try:
        with open(p, encoding="utf-8") as f:
            cur = f.read()
    except FileNotFoundError:
        cur = None
    if cur is not None and BEGIN in cur:
        return {"added": False, "backup": None}
    backup = None
    if cur is not None:
        backup = p + ".revo-bak"
        if os.path.exists(backup):
            backup = f"{p}.revo-bak-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(p, backup)
    if cur is None:
        with open(p, "x", encoding="utf-8") as f:   # appeared meanwhile — FileExistsError, nothing lost
            f.write(text())
        return {"added": True, "backup": None}
    # appended, not rewritten from the snapshot: an edit by someone else since the read is kept
    with open(p, "ab+") as f:
        end = f.seek(0, os.SEEK_END)
        last = b""
        if end:
            f.seek(-1, os.SEEK_END)
            last = f.read(1)
        sep = b"" if not end else (b"\n" if last == b"\n" else b"\n\n")
        f.write(sep + text().encode())
    return {"added": True, "backup": backup}
