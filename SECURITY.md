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
| S3 | The Gemini (agy) reviewer is safe only with a hook in `~/.gemini/config/hooks.json`, which a new user does not have. | An agy block does not run until `revo hook install` has registered a hook whose file matches the packaged `agy-review-hook.py` by sha256 (a stale copy does not count). `revo doctor` reports it. `revo hook install` shows the change first, writes only with `--yes`, keeps a backup and leaves other entries alone. The hook is checked again before the retry after a refused command. A change with a secret file (the masks of the hooks and of `--auto`) is not given to agy at all: `git show`/`git diff` print the whole patch, and the hook checks only the paths in arguments. The agy block is off in the built-in defaults and `revo init` does not offer it. |
| S3a | The Gemini API reviewer (`gemini`) sends code to Google and needs an API key. | The model gets no tools: revo itself sends the project rules (`AGENTS.md`), the diff of the target and the changed files after the change, nothing else. Files matching the secret names of the hooks and of `revo --auto` (`.env`, keys, `.ssh/` …) are left out, and if what would be sent still matches a secret pattern (`revo --auto` detectors) nothing is sent. The key comes from `GEMINI_API_KEY` or the macOS keychain, goes only in the `x-goog-api-key` header and is never printed; the URL is fixed (a test override is honoured only when it parses as exactly `http://127.0.0.1:<port>`: no userinfo, query or fragment). Over 600 KB the diff alone is sent; a bigger diff is not sent at all. Redirects are not followed (the key would go along). |
| S3b | The Vertex AI reviewer (`vertex`) uses the user's gcloud login. | The same context and checks as S3a (shared code). The token comes from `gcloud auth print-access-token` per run, goes only in the `Authorization` header and is never printed; the host is fixed (`aiplatform.googleapis.com`), and the project from the environment or gcloud must match a project-id pattern before it goes into the URL. The token carries the full rights of the gcloud account for its lifetime (about an hour), but it is sent only to Google. |
| S4 | `.revolver.json` in the reviewed repository changes the chain: it can switch off strong reviewers or pick a weak model. | Ignored until `revo trust` in that repository (like `direnv allow`): the path and sha256 are remembered, any edit drops trust. `revo trust` needs a terminal and asks y/N after showing the diff against the last trusted copy, so an agent's shell cannot give trust by accident (a determined agent with the same uid can still fake a terminal or write the file — block that in the host, e.g. with a hook on the agent's commands). A symlinked `.revolver.json` is never applied. For `revo --auto` an untrusted file means at least level 2, and a trusted one can only tighten the level thresholds. |
| S5 | A prompt injection in the reviewed code talks the reviewer into "No issues found". | Not fully preventable. After S1–S3 the reviewer at least cannot carry secrets out. Agents should write their own summary of the review into the commit, not the reviewer's raw answer. |
| S6 | A GUI that writes the config itself bypasses validation and locking, or erases fields it does not know. | The config is written only through `revo apply` and the terminal commands: operations rather than a whole chain, flock, validation, atomic rename, a `base` revision check (`docs/json.md`). |
| S7 | Raw CLI output leaks into the limit state and the JSON shown by a GUI. | The limit `reason` is built from revo's own template (model and reset time) only. |
| S8 | `revo models` sends a token or key elsewhere, or spends money. | It only lists: `model/list` of `codex app-server`, the Vertex catalog and the free `countTokens`, Gemini `GET /models`. The token and key go in headers only, on fixed hosts (a test URL is honoured for `127.0.0.1` alone), with redirects off; an error carries the HTTP status, never the answer, URL or headers. `revo engines` reads the saved file, no network. |

## Known residual risks

- The Gemini API engine collects context with git: external diff drivers, textconv and fsmonitor are off, pathspecs
  are literal, a path through a symlink is not read. A `filter.<name>.clean` program from the local git config still
  runs on `git diff HEAD` of uncommitted changes (git has no switch for it); a cloned repository does not bring its
  `.git/config`, so this needs a config the user wrote.
- Codex can read `.git/config` (git needs it; a remote URL may contain a token) and the temporary directories
  (`/tmp`, `$TMPDIR`) that belong to the `:minimal` set of the Codex sandbox.
- Codex permission profiles are a beta feature. An old or changed Codex rejects them and revo reports a non-limit
  failure (exit 1) rather than reviewing without restrictions.
- `revo hook install` checks that `hooks.json` did not change since it was read, but a short window remains before
  the rename; agy has no lock to share.
- Since agy 1.5.25 a hook that fails to start, crashes, times out or prints invalid JSON lets the tool call through.
  So before every agy run (and before its retry) revo runs the registered hook command on a test call, a read
  outside the workspace in a fresh temporary directory (its own `HOME`, so the hook's log is untouched), and starts
  agy only if the hook answers `deny` within half the entry's timeout (`revo doctor` and `revo hook install` make the same call); inside a review any failure of the hook script
  itself ends in `deny`, and its answer is printed as ASCII.
- If the hook starts failing in the middle of a run, agy falls back to the run's own permission rules (`--settings`
  replaces the user's, so an "always allow" from an interactive agy does not apply): only the review commands
  (`git diff/log/show/…`, `sed -n`, `php -l`, `cat`, `rg`, …) and no reads of secret home directories (`~/.ssh`,
  `~/.aws`, `~/.config`, `~/.gemini/config` …). agy rules cannot limit reads to the repository (a deny rule beats an
  allow one) and do not cover `search_web`, so such a call is not prevented. It is detected: agy runs with
  `--output-format stream-json`, the hook records every call it answered, and a tool call it did not answer makes
  the run no review; so does output without agy events, any other line with `{` (a cut or glued event, a JSON
  error object) or a stream without a final `SUCCESS` result. The hook records a call as its last step, after its
  answer and its own log, so a hook killed before it finished counts as unanswered.
- Outside a review (no `AGY_REVIEW=1`) the hook prints nothing, no decision: an interactive agy follows its own
  permissions and other hooks. (`{}` is not the same: agy 1.5.27 refuses the call.)
- The agy reviewer may read `~/.gemini/antigravity-cli/brain` (Antigravity keeps the plan of the current run there),
  including what other Antigravity sessions left in it. It can also `git show` an older commit that holds a
  secret: only the change under review is checked for secret files.
- Windows is not supported (`fcntl`, `select` on pipes, bash wrappers).
