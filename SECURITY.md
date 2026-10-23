# Security

Revolver runs AI reviewers (Codex, Claude, Gemini CLIs) over code that may come from anyone. The reviewed code can
contain a prompt injection, so a reviewer is treated as untrusted: it may only read the repository under review, and
nothing it says can change what Revolver does beyond the review text itself.

## Reporting

Please report vulnerabilities privately through GitHub's "Report a vulnerability" (Security tab of the repository)
rather than in a public issue.

## Threat model

| # | Threat | Mitigation |
|---|---|---|
| S1 | The Claude reviewer reads any file on disk. `--allowedTools "Read … Bash(git diff:*)"` checks only the start of a command: `Read ~/.ssh/id_rsa` and `git diff --no-index ~/.ssh/id_rsa x` both worked. | A PreToolUse hook passed to `claude --settings` for each run (`revolver/hookscripts/claude-review-hook.py`): reads only inside the repository root (realpath), secrets refused, flag allowlists for `git`, `rg` and the rest; `Grep` is disabled in favour of `rg` / `git grep`. `--setting-sources user` keeps the reviewed repository's own Claude settings out; `"disableAllHooks": false` keeps user settings from turning the hook off; `|| exit 2` makes a crashed hook a blocking refusal. Without the hook files revo does not start Claude. |
| S2 | The stock read-only sandbox of `codex review` reads any file. | A Codex permission profile (`-c default_permissions="revo-review" -c permissions={…}`): `":root"="deny"`, the repository root read-only, network off, plus the install directories of codex, git and rg and the Command Line Tools. Secrets inside the repository are masked (`**/.env`, `**/*.pem`, `**/.ssh/**` …, the same names as the hooks). git runs without `~/.gitconfig` (`url.insteadOf` may hold tokens). |
| S3 | The Gemini (agy) reviewer is safe only with a hook in `~/.gemini/config/hooks.json`, which a new user does not have. | An agy block does not run until `revo hook install` has registered a hook whose file matches the packaged `agy-review-hook.py` by sha256 (a stale copy does not count). `revo doctor` reports it. `revo hook install` shows the change first, writes only with `--yes`, keeps a backup and leaves other entries alone. |
| S4 | `.revolver.json` in the reviewed repository changes the chain: it can switch off strong reviewers or pick a weak model. | Ignored until `revo trust` in that repository (like `direnv allow`): the path and sha256 are remembered, any edit drops trust. A symlinked `.revolver.json` is never applied. |
| S5 | A prompt injection in the reviewed code talks the reviewer into "No issues found". | Not fully preventable. After S1–S3 the reviewer at least cannot carry secrets out. Agents should write their own summary of the review into the commit, not the reviewer's raw answer. |
| S6 | A GUI that writes the config itself bypasses validation and locking, or erases fields it does not know. | The config is written only through `revo apply` and the terminal commands: operations rather than a whole chain, flock, validation, atomic rename, a `base` revision check (`docs/json.md`). |
| S7 | Raw CLI output leaks into the limit state and the JSON shown by a GUI. | The limit `reason` is built from revo's own template (model and reset time) only. |

## Known residual risks

- Codex can read `.git/config` (git needs it; a remote URL may contain a token) and the temporary directories
  (`/tmp`, `$TMPDIR`) that belong to the `:minimal` set of the Codex sandbox.
- Codex permission profiles are a beta feature. An old or changed Codex rejects them and revo reports a non-limit
  failure (exit 1) rather than reviewing without restrictions.
- `revo hook install` checks that `hooks.json` did not change since it was read, but a short window remains before
  the rename; agy has no lock to share.
- The interpreter in the agy hook command is checked as an executable file, not by running it. If it exists but does
  not start, the hook gives no answer, which agy treats as a refusal: the reviewer loses file access rather than
  protection.
- Windows is not supported (`fcntl`, `select` on pipes, bash wrappers).
