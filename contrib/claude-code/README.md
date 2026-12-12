# Revolver in Claude Code

Claude Code (or any coding agent) can run `revo` before each commit and put the last line of its output into the
commit message. Revolver is not tied to Claude Code: this directory only shows one way to wire it in.

## A rule for CLAUDE.md

With `revo --auto` (Revolver picks the review level after the commit) the rule comes from revo itself:
`revo rule` prints it, `revo rule --yes` appends it to `AGENTS.md` or `CLAUDE.md` at the repository root. Add the
pre-push hook too: `revo hook pre-push --yes`.

A rule for a review before every commit, without `--auto`:

```markdown
## Review before commit

Before each commit run `revo` from the repository root (`revo <commit>` for a commit, `revo --base <branch>` for a
branch, `revo --hard` for data changes, migrations, money and deletions). Run it in the background: a review takes
several minutes.

- Exit 0: fix the findings or write down why a finding is not fixed. Put the last output line (who reviewed) into
  the commit message.
- Exit 3: some required reviewer gave no review (the last line names it). If the line ends with "commit with a
  note about it" (in Russian «коммит с примечанием об этом»), commit and say in the message which review is missing; otherwise do not commit, ask me.
- Exit 1: nobody reviewed. Do not commit; ask me.
- At most `revo rounds` review runs per commit. Fix the findings of the last run without another run, or write down
  why they are not fixed.
- Rules for reviewers live in AGENTS.md at the repository root.
```

## Compatibility wrappers

`codex-review` and `agy-review` are for setups that already called scripts with these names. They run `revo` in the
compatibility mode (`REVO_AS`): the old arguments, exit codes and last output line are kept. In this mode output and
model prompts are in Russian, as in the original scripts. New setups should call `revo` directly.

- `codex-review [--hard] [<commit> | --base <branch>]` — the chain from your `chain.json`; exit 0, 1 or 2 (and 3
  for an incomplete review, only with several required blocks).
  `REVO_FAIL_NOTE` sets the tail of the "no review" line (default: «решение за вами»).
- `agy-review [<commit> | <base>..<branch>]` — Gemini only, with `AGY_MODEL` and `AGY_FALLBACK_MODEL`; exit 3 when
  neither model answered. Needs the agy review hook (`revo hook install`).

Both take `revo` from `REVO_BIN` or `PATH`. To install, copy or symlink them into a directory on the agent's `PATH`.
