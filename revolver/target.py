"""Review target: what to look at. The same for all engines; each adapter turns it into its own arguments."""
from __future__ import annotations

from dataclasses import dataclass

from .i18n import tr


@dataclass(frozen=True)
class Target:
    kind: str           # uncommitted | commit | base | range (range only in agy-review: "A..B")
    ref: str = ""
    hard: bool = False

    def what(self) -> str:
        """Target description for the codex --hard and claude prompts."""
        if self.kind == "uncommitted":
            return tr("незакоммиченные изменения рабочей копии (git diff HEAD, git status — новые файлы целиком)",
                      "uncommitted working-tree changes (git diff HEAD, git status — new files in full)")
        if self.kind == "base":
            return tr(f"изменения текущей ветки против {self.ref} (git diff {self.ref}...HEAD)",
                      f"changes of the current branch against {self.ref} (git diff {self.ref}...HEAD)")
        return tr(f"коммит {self.ref} (git show {self.ref})", f"commit {self.ref} (git show {self.ref})")

    def human(self) -> str:
        if self.kind == "uncommitted":
            return tr("незакоммиченные изменения", "uncommitted changes")
        if self.kind == "base":
            return tr(f"против {self.ref}", f"against {self.ref}")
        if self.kind == "range":
            return tr(f"диапазон {self.ref}", f"range {self.ref}")
        return tr(f"коммит {self.ref}", f"commit {self.ref}")


# Model prompts: ru must stay byte for byte as in the replaced scripts (the compatibility wrappers depend on it),
# en is the same in English
HARD_TASK = ("Состязательное код-ревью: {what}. Ищи самые сильные причины НЕ выпускать изменение — регрессии против "
             "прежнего поведения (сравни со старым кодом через git show / git log -p), потеря и порча данных, повторный "
             "запуск и частичный сбой, обновление посреди обмена, гонки, пустые и граничные значения, откат. Считай, что "
             "код ломается, пока не доказано обратное. Правила проекта — AGENTS.md. Ничего не меняй. Без стиля и "
             "пожеланий. Ответ по-русски: файл:строка — суть — сценарий, при котором ломается; нет ошибок — так и скажи.")
HARD_TASK_EN = ("Adversarial code review: {what}. Look for the strongest reasons NOT to ship the change — regressions "
                "against the previous behaviour (compare with the old code via git show / git log -p), data loss and "
                "corruption, re-runs and partial failures, updates in the middle of an exchange, races, empty and "
                "boundary values, rollback. Assume the code is broken until proven otherwise. Project rules — "
                "AGENTS.md. Change nothing. No style remarks or wishes. Answer in English: file:line — issue — the "
                "scenario in which it breaks; if there are no bugs, say so.")

FORMAT = ("Ответ по-русски: пронумерованный список «файл:строка — суть — сценарий, при котором ломается», "
          "или одна строка «Замечаний нет».")
FORMAT_EN = ("Answer in English: a numbered list \"file:line — issue — the scenario in which it breaks\", "
             "or a single line \"No issues found\".")


def hard_task(target: Target) -> str:
    return tr(HARD_TASK, HARD_TASK_EN).format(what=target.what())


def answer_format() -> str:
    return tr(FORMAT, FORMAT_EN)


def parse(args: list[str], allow_range: bool = False) -> Target:
    """[--hard] [<commit> | --base <branch>]; ValueError on bad arguments."""
    hard = False
    if args and args[0] == "--hard":
        hard, args = True, args[1:]
    if not args:
        return Target("uncommitted", hard=hard)
    if args[0] == "--base" and len(args) >= 2:
        # as in the replaced codex-review: extra arguments after --base <branch> are not checked
        return Target("base", args[1], hard)
    if len(args) == 1 and not args[0].startswith("-"):
        if allow_range and ".." in args[0]:
            return Target("range", args[0], hard)
        return Target("commit", args[0], hard)
    if allow_range:   # agy-review: a range but no --base (only the first argument is taken, as before)
        raise ValueError(tr("аргументы: [<коммит> | <база>..<ветка>]", "arguments: [<commit> | <base>..<branch>]"))
    raise ValueError(tr("аргументы: [--hard] [<коммит> | --base <ветка>]", "arguments: [--hard] [<commit> | --base <branch>]"))
