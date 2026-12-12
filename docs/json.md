# `revo … --json` and `revo apply` format (schema 2)

The contract for GUIs and scripts. A client never reads or writes Revolver's files itself: only these commands.

## General

- Every answer has `"schema": 2` and `"ok"`. Compatible new fields keep the schema number; an incompatible change
  gets a new number. A client must skip fields it does not know.
- `revo version --json` → `{"schema": 2, "ok": true, "version": "0.2.0.dev0", "schemas": [2]}`. If the schema is not
  supported, the client shows "update revo" rather than a parse error.
- Schema 2 (from schema 1): blocks have a `role` (`required` | `fallback`), several required blocks give several
  reviews per run (exit 3 for an incomplete review), `apply` has `add` and `remove`, the `missing_review` setting.
- Times are epoch seconds only (integers). The client formats them.
- JSON goes to stdout whatever the outcome, non-zero exit codes included. A human-readable error line is repeated in
  stderr.
- JSON comes from `version`, `ls`, `status`, `engines`, `models`, `dry`, `doctor`, `apply`, `level`, the review and
  `revo --auto`. The other commands (`on/off/up/down/set/add`, `rounds`, `missing`, `reset`, `init`, `trust`, `untrust`,
  `hook`, `rule`, `pre-push`, `accept`, `help`) answer `--json` with a `usage` error right away and do nothing.
- `version`, `ls`, `status`, `engines` and `apply` use no network and run no engine CLIs. They take tens of
  milliseconds plus the Python start-up.
- A GUI runs revo with cwd `/`. A project's `.revolver.json` is then not visible, and the GUI edits only the global
  `chain.json`.

### Exit codes

| Code | When |
|---|---|
| 0 | success |
| 2 | validation or argument error, broken `chain.json` |
| 4 | `config_changed`: `base` does not match the current `config_rev`. Re-read `revo ls --json` and show what changed |
| 5 | `busy`: the config lock was not taken within 3 s (well below a typical GUI process timeout of 8 s). "Busy, retry" |

A review has its own codes: 0 — a review for every required block, 3 — some of them (incomplete), 1 — none,
2 — a launch error; for `agy-review` 3 means the Gemini review was skipped. `revo --auto` and `revo level` add 6 —
a secret in the commits (no review is run). See the README.

### Error

```json
{"schema": 2, "ok": false,
 "error": {"code": "invalid_effort", "block": "gemini", "field": "effort", "value": "max",
           "message": "new config: block 3 — effort 'max' for agy: allowed low/medium/high/xhigh"}}
```

`block`, `field` and `value` are always present, `null` when they do not apply. The client translates by `code`;
`message` is a fallback text. Language of `message`: `REVO_LANG` (`en` or `ru`; a GUI sets it itself) > `lang` in
the global `chain.json` > `LC_ALL` / `LC_MESSAGES` / `LANG` > English. Codes do not depend on the language. Extra
arguments to `ls`, `status`, `engines`, `version`, `doctor` give `usage`. An unexpected crash in JSON mode gives code
`internal` with exit code 2, and the traceback goes to stderr.

| `code` | What |
|---|---|
| `usage` | bad command arguments |
| `invalid_json` | `apply` stdin or `chain.json` is not a JSON object |
| `unsupported_schema` | the operations' `schema` is not 2 (or missing) |
| `unsupported_version` | `version` in `chain.json` is not 1 |
| `missing_field` | a required field is missing (`base` for `apply`; a block's `id`/`engine`/`model`/`effort`) |
| `config_changed` | exit 4, see above; `value` is the `base` sent |
| `busy` | exit 5, see above |
| `unknown_block` | no block with this `id` (or number) |
| `order_mismatch` | `order` is not a permutation of the same `id`s (missing, extra, repeated) |
| `field_not_editable` | a field in `set` that `apply` does not edit |
| `unknown_field` | an unknown `apply` operation or an unknown block field in `chain.json` |
| `invalid_value` | a value of the wrong type (`on` not a bool, `model` not a non-empty string, etc.) |
| `invalid_effort` | the effort is not allowed for the engine (`revo engines --json`) |
| `invalid_model` | the model name does not match `model_pattern` |
| `invalid_takes_over` | `takes_over` is not one of `-`, `limit`, `any_fail`, or a required block has one other than `-` |
| `invalid_role` | `role` is not `required` or `fallback` |
| `invalid_project` | `project` on a block whose engine takes none, or not a Google Cloud project id |
| `unknown_engine` | the engine is not one of `codex`, `agy`, `claude`, `gemini`, `vertex` |
| `duplicate_id` | a repeated `id` |
| `unsupported_second` | a non-empty `second` (extra reviewers are not supported yet) |
| `invalid_id` | a block `id` with characters other than letters, digits and `._-` |
| `missing_file`, `symlink` | `revo trust`: no `.revolver.json`; the file is a symlink (never trusted or applied) |
| `needs_tty` | `revo trust` / `revo accept` without a terminal: the user decides, shown the change |
| `shallow` | `revo accept` in a shallow clone: the accepted history would grow after `git fetch --unshallow` |
| `no_commits`, `git_error` | `revo --auto` / `level`: the repository has no commits; a git call failed |
| `hook_conflict` | `revo hook pre-push`: another `pre-push` and `pre-push.revo-prev` both exist |
| `registry_invalid` | `revo hook install`: `~/.gemini/config/hooks.json` cannot be parsed and is not rewritten |
| `hook_install_failed` | the hook was written, but the check after writing failed |
| `registry_changed` | exit 4: `hooks.json` changed during `revo hook install`; someone else's edit was not overwritten, retry |
| `not_git`, `no_enabled_blocks`, `no_required_blocks` | review only: not a git repository; no enabled blocks; no enabled required block (`apply` allows such a chain, `doctor` reports it) |
| `agy_disabled` | exit 1: the `agy-review` wrapper (`REVO_AS=agy-review`) while agy is switched off in code (`BLOCKED`, README) — agy is not started |
| `config_exists`, `cli_missing` | `revo init`: a config already exists; no reviewer CLI in `PATH` |
| `internal` | an unexpected revo crash (a bug in revo itself); the traceback is in stderr |
| `io_error` | the config file cannot be read or written |

## `revo ls --json`

```json
{"schema": 2, "ok": true,
 "config_path": "/Users/u/.config/revolver/chain.json",
 "state_path": "/Users/u/.local/state/revolver/limits.json",
 "config_rev": "defaults",
 "source": "defaults", "env": [], "repo_path": null, "repo_ignored": null,
 "chain": [{"id": "sol", "engine": "codex", "model": "gpt-6.1-sol", "effort": "max", "on": true, "takes_over": "-",
            "role": "required"}, "…"],
 "effective": ["…"],
 "settings": {"review_rounds": 2, "lang": null, "missing_review": "ask", "review_timeout_min": 30}, "effective_settings": {"…": "…"},
 "state": {"sol": {"limit_until": 1792745400, "active": true, "limit_source": "revo", "account": null}, "…": {}},
 "effective_state": {"…": {}}}
```

Everything in the answer comes from one read of `chain.json`. With a concurrent `apply`, `chain`, `config_rev` and
`effective` do not mix old and new.

- `chain` is the global config (`config_path`; without the file, the built-in defaults) in the format `apply`
  accepts. Every block has `on`, `takes_over` and `role`, even when the file lacks them. In a chain where no block
  has a `role` in the file, the first enabled block is `required` and the rest `fallback` (the meaning before
  roles); the client shows these roles, and the first `apply` that sets a role writes them all into the file. A
  client that saves the chain sends `role` for every block. Block fields the client does not know are shown as they
  are and never sent back.
- `project` (only on a `vertex` block, only when set): the Google Cloud project the review is sent to and billed
  to. Without it the project comes from `REVO_VERTEX_PROJECT`, then from `gcloud config get-value project`, so it
  follows whatever gcloud is switched to; a set `project` does not.
- `config_rev` is the sha256 of the `chain.json` content, or `"defaults"` without the file. It goes to `apply` as
  `base`.
- `source` is where the effective chain comes from: `defaults`, `global`, `repo` (`.revolver.json`, its path in
  `repo_path`) or `env` (environment variables listed in `env`, e.g. `CODEX_MODEL`). `effective` is the chain in
  force with the repository and the environment applied. For a GUI started from Finder it usually equals `chain`;
  when it does not, the client shows `source` and `config_path`.
- `settings` are the top-level settings of the global config that `apply` edits; `effective_settings` include a
  trusted `.revolver.json`. `review_rounds` is how many review runs an agent makes per commit (1–20, default 2);
  revo does not repeat reviews itself, the agent's rules read the number (`revo rounds`). `lang` is `en`, `ru` or
  `null` when not set (then the environment decides). `missing_review` is what the agent does when a required block
  got no review while others did: `ask` (the commit waits for the user) or `note` (commit with a note).
  `review_timeout_min` is the longest one codex or claude review may run, minutes (1–240, default 30); then its
  process group is killed and the run is a plain failure that `any_fail` fallbacks take over.
- `repo_ignored` is the path of a `.revolver.json` that exists but is not applied because it is not trusted
  (`revo trust`; any edit of the file drops trust). Otherwise `null`. Always `null` for a GUI with cwd `/`.
- `state` is keyed by the `id`s of `chain`, `effective_state` by the `id`s of `effective`. There are two because one
  `id` may belong to different engines in the global chain and in `.revolver.json`. A limit is recorded per engine,
  so blocks of one engine share it.
  - `limit_until`: epoch or `null`. Present only for a limit in force.
  - `active`: the limit is in force now. revo computes it, not the client.
  - `limit_source`: `revo` (recorded by revo in `state_path`, the chain decides by it), `legacy` (from the file of an
    older script: the `legacy_codex_limit_file` key in `chain.json`; never without the key) or `null`.
  - `account`: the CLI account directory. Always `null` until several accounts are supported.

## `revo status --json`

```json
{"schema": 2, "ok": true, "state_path": "…/limits.json",
 "limits": {"codex": {"until": 1792745400, "reason": "gpt-6.1-sol: resets 11:59 PM", "seen_at": 1792743600,
                      "source": "revo"}}}
```

Only limits in force, per engine. `reason` is built from revo's own template (model and reset time) and never
contains CLI output (`tests/test_revo.sh` 45). `seen_at` is `null` for `legacy`.

## `revo engines --json`

```json
{"schema": 2, "ok": true, "takes_over": ["-", "limit", "any_fail"], "roles": ["required", "fallback"],
 "takes_over_by_role": {"required": ["-"], "fallback": ["limit", "any_fail"]}, "missing_review": ["ask", "note"],
 "engines": [{"name": "codex", "display": "Codex", "vendor": "Codex",
              "efforts": ["low", "medium", "high", "xhigh", "max"],
              "models": ["default", "gpt-6.1-sol", "gpt-6-astra", "gpt-6.1-terra"], "discovered": ["gpt-6.1-terra"],
              "model_efforts": {"gpt-6.1-sol": ["low", "medium", "high", "xhigh", "max"], "…": ["…"]},
              "unusable": [], "models_fetched_at": 1794681672, "custom_model": true,
              "model_pattern": "^[A-Za-z0-9._-]+$", "hard": true,
              "installed": true, "path": "/opt/homebrew/bin/codex"}, "…"]}
```

- `vendor` is the product name to show (`Claude Code`, `Codex`, `Gemini`); `display` is the name in revo's own
  output lines and may differ (`Claude`, `Gemini Vertex`).
- `models` are known models for a drop-down; the first one is `default`: no model flag is passed and the CLI uses
  its own. With `custom_model` true, any name matching `model_pattern` may be entered. The built-in models come
  first, then those found by `revo models` and not built in. Of these, `discovered` lists the ones no review has
  passed with on this machine yet (revo records the model of every review that passed in
  `~/.local/state/revolver/reviewed.json`; a model leaves `discovered` after its first review). Once a non-empty list is fetched, a built-in model missing from
  it is left out of `models`. A `codex` model whose efforts the provider lists, none of them in `efforts`, is in
  `unusable` instead of `models` and `model_efforts`: a review always passes an effort, so it cannot be used, and a
  write with it gets `invalid_effort`; a client typing a model by hand checks `unusable` before offering
  `default_efforts`. A model the provider gives no efforts for is not unusable (no data: `default_efforts`).
  `unusable` is `[]` for the other engines. `model_efforts` has the efforts of each model, already narrowed to `efforts` and never
  empty: from the
  provider for `codex` (`model/list`), from revo's own table for `gemini` and `vertex` (the API does not list
  thinking levels; given for built-in models before the first fetch too, and for `default`: the model these
  engines send for it). A model missing from `model_efforts` (one typed in by hand) takes `default_efforts`: `efforts`
  for `codex` and `claude`, `low/medium/high` for `gemini` and `vertex`. `efforts` is every effort the engine takes
  for some model. `unavailable` lists the models of the chain's blocks of this engine that the fetched list lacks
  (`[]` before the first fetch and for `claude`, whose list is built in; for `vertex` only blocks whose own
  `project` is the one the list was fetched for count: a block without one would need gcloud to tell): a review with them is likely to fail; a client marks them rather than replacing them. `models_fetched_at` is when
  `revo models` last fetched this engine's list, `null` if never.
- A write (`apply`, `set`, `add`) checks the effort of every block whose model or effort it changes (or that it
  adds) against exactly what a client sees here (`model_efforts[model]`, else `default_efforts`): otherwise
  `invalid_effort` with `block`, `field: "effort"`. Untouched
  blocks are not checked again, so an edit of another field never fails because a provider dropped a level. The `claude` list is built in and includes the
  aliases `fable`, `opus`, `sonnet`, `haiku`: Claude Code resolves them to the latest model of the family.
- For `agy` the effort is appended to the model name (`gemini-4-neon` + `high`); `chain` stores the model
  without it. Its efforts per model come from `agy models`, which lists the names with the suffix.
- `installed` and `path` come from looking for the CLI file (it is not run): the absolute `PATH` entries, then
  `~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin`. `gemini` (the Gemini API) has no CLI: `installed` means an
  API key is found (`GEMINI_API_KEY` or the macOS keychain, read without the network), `path` is always null.
  `vertex` (Gemini on Vertex AI) has no CLI of its own either: `installed` means `gcloud` is in `PATH` (not run),
  `path` is null.
- `hard`: the engine has an adversarial mode (`--hard`).
- `block_fields`: extra block fields the engine takes (`["project"]` for `vertex`, `[]` otherwise). An engine with
  `project` also has `project_pattern` (what a typed id must match) and `projects`: `[{"id", "name"}]`, the active
  projects of the gcloud account as `revo models` last saved them (`[]` before that) — for a picker.

## `revo models [--refresh] --json`

Fetches the model lists from the providers and saves them for `engines` (`~/.local/state/revolver/models.json`).
Without `--refresh` only the lists older than a day (or never fetched, or for `vertex` fetched for another project
than a review would go to now: the block's, `REVO_VERTEX_PROJECT`, gcloud's, or older than an hour and lacking the
model of an enabled block of the chain, for `vertex` a block of the project fetched: a provider may hand out a stale list) are fetched; a GUI may call it when its model
picker opens. It goes to the network and runs the engine CLI, so it can take tens of seconds.

```json
{"schema": 2, "ok": true,
 "engines": {"codex": {"status": "refreshed", "error": null, "fetched_at": 1794681672,
                       "models": ["gpt-6.1-sol", "gpt-6.1-terra"], "discovered": ["gpt-6.1-terra"]},
             "gemini": {"status": "skipped", "fetched_at": null, "models": [], "discovered": [],
                        "error": {"code": "not_ready", "message": "no Gemini API key: …"}}}}
```

- `status`: `refreshed`, `fresh` (young enough by the rules above, not fetched), `failed` (the saved list is kept; `error.code`
  is `no_answer`, `network`, `bad_answer` or `http_<status>`), `skipped` (`not_ready`: no CLI in `PATH`, no key,
  no gcloud). Exit code 0 in all these cases; `usage` for unknown arguments.
- Sources, none of which calls a model or is billed: `codex` — `model/list` of `codex app-server` (hidden models
  left out); `vertex` — the Google model catalog, text models only, each kept only if `countTokens` answers at
  `global`; `gemini` — `GET /models` with the key in the header, models with `generateContent`. `agy` — `agy models`
  (lists, runs no model), names grouped without the effort suffix, a name without one is `unusable`. `claude` has
  no list to ask (built in, see above).
- `vertex` asks in the `project` of the chain's vertex block (an enabled one first), otherwise in the default project
  (see `ls`). Its entry also has `projects` (as in `engines`), from `gcloud projects list`.

## `revo apply [--check]`

Operations on stdin rather than a whole chain:

```json
{"schema": 2, "base": "<config_rev>",
 "remove": ["astra"],
 "add": [{"id": "opus", "engine": "claude", "model": "claude-opus-5-5", "effort": "high", "on": true,
          "role": "required", "takes_over": "-"}],
 "order": ["gemini", "sol", "fable", "opus"],
 "set": {"gemini": {"on": false, "role": "fallback"}, "sol": {"effort": "xhigh"}}}
```

- `base` is required. `remove`, `add`, `order`, `set` and `settings` are optional.
- `remove` is a list of existing `id`s.
- `add` is a list of new blocks, appended at the end: `id`, `engine`, `model`, `effort` required; `on`, `role`,
  `takes_over` optional (defaults: on, fallback, `any_fail`). The client picks a free `id` (letters, digits, `._-`);
  revo checks it like any block (`duplicate_id`, `invalid_id`, …).
- `order` is a permutation of the `id`s after `remove` and `add`.
- `set` edits only `on` (bool), `model`, `effort`, `takes_over`, `role` and `project` (non-empty strings;
  `"project": null` removes the field). `project` is allowed on a `vertex` block only and must match
  `project_pattern` from `engines` (`invalid_project` otherwise); `add` takes it too. A `role` change
  without `takes_over` gets the fitting one: `-` for `required`; a block that was required becomes a fallback with
  `any_fail`.
- `add`, `remove` and a `set` of a `role` first write every block's role into the file (in a chain without role
  fields, the derived ones, see `ls`), so that no block silently changes its role: removing the last block with a
  role does not turn a fallback into a required block. A new block without `role` is written as `fallback`, a
  required one without `takes_over` gets `-`.
- `settings` edits only `review_rounds` (an integer 1–20), `lang` (`en`, `ru` or `null`), `missing_review`
  (`ask`, `note`) and `review_timeout_min` (an integer 1–240): `{"settings": {"review_rounds": 3}}`. `"lang": null` removes `lang` from `chain.json`, and the
  language comes from the environment again ("system default"); `diff.settings` then has `new: null`. For
  `review_rounds` and `review_timeout_min` `null` is an error.
- A chain without an enabled required block is accepted (the user may switch reviews off); a review then gives
  `no_required_blocks`, and `doctor` reports it. A client shows a warning.
- Under the lock (at most 3 s, else exit 5) revo compares `base`: a mismatch gives exit 4. Then it applies `remove`,
  `add`, `order`, `set`, `settings`, validates the result as when loading the config, and writes through a temporary
  file and rename. Fields not in the operations stay as they were. If nothing changed, the file is not rewritten.
- `--check` does the same validation and `base` comparison without writing or locking. A "what will change" window
  is built by the same code as the write.

The answer is always JSON, no `--json` flag needed:

```json
{"schema": 2, "ok": true, "check": false, "config_rev": "<new>",
 "chain": ["…the resulting chain in the ls format…"],
 "diff": {"order": {"old": ["sol", "astra", "gemini", "fable"], "new": ["gemini", "sol", "astra", "fable"]},
          "changes": [{"id": "gemini", "field": "on", "old": true, "new": false},
                      {"id": "sol", "field": "effort", "old": "max", "new": "xhigh"}],
          "added": [{"id": "opus", "…": "…"}], "removed": ["astra"], "settings": []}}
```

`diff.order` is `null` when the order did not change. `diff.added` are the new blocks in the ls format,
`diff.removed` the removed `id`s. `diff.settings` is a list of `{field, old, new}` for changed
settings, empty when they were not touched. With `--check`, `config_rev` is the current one, the same that goes as
`base` into the next `apply`.

The terminal `revo on/off/up/down/set` go the same way. Their `base` is the config the block number was taken from:
if another session edited the config in between, the result is exit 4, not an edit of the wrong block.

## `revo doctor --json`

```json
{"schema": 2, "ok": true, "healthy": false,
 "checks": [{"name": "config", "ok": true, "code": "ok", "detail": "…"},
            {"name": "cli:agy", "ok": true, "code": "ok", "detail": "/Users/u/.local/bin/agy"},
            {"name": "hook:agy", "ok": false, "code": "hook_missing", "detail": "…"}]}
```

`ok` means the command ran. Whether the chain is ready is in `healthy`, with exit code 0 or 1. Checks: `config`,
`trust` (a note only), `chain` (`no_enabled_blocks`, `no_required_blocks`), `engine:<engine>` for an enabled
engine that never runs (`agy_disabled`: agy is switched off in code, whatever is installed; its usual `cli:` and `hook:` rows
are given too), `cli:<engine>` for enabled engines with a CLI, `key:gemini` for an enabled gemini engine
(`key_missing`; the detail says where the key comes from, never the key), `auth:vertex` for an enabled vertex engine
(`auth_missing`: no `gcloud` in `PATH`; gcloud is not run), `hook:agy` (`hook_missing`, `hook_stale`,
`hook_probe_failed`: the installed hook did not answer deny on a test call within half its entry timeout — the only
`doctor` row that runs something, the hook command itself, not an engine CLI; `registry_invalid`,
`hook_source_missing`), `hook:claude`, `model:<id>` for an enabled block whose model the
provider's saved list lacks (`model_unavailable`, from the file `revo models` saved, offline). Extra rows `hook:agy:<entry>` with `ok: true` point at
stale registry entries that can be removed.

## Other `--json`

- The review (`revo --json …`) is a run object (`revolver/cli.py`, `run_json`): `ok` (every required block got a
  review), `exit`, `status` (`complete`, `partial`, `none`), `target` (`kind`, `ref`, `hard`), `label`, `missing` (`id`s of required blocks without a
  review), `missing_review`, `reviews` — one entry per required block: `required` (its `id`), `ok`, `reviewer`,
  `verdict`, `issues`, `review`, `log`, `label`, `attempts`. The top-level `reviewer`, `verdict`, `issues`, `review`,
  `log` are the first review (with one required block, the only one); top-level `attempts` are all of them. A launch
  error gives an error object as above.
- `revo dry --json` is the plan: `target`, `steps` (`id`, `engine`, `model`, `effort`, `role`, `when`, `argv`,
  `limit_until`). For `gemini` and `vertex` `argv` is the request, `["POST", "<URL>"]` (no key or token in it).
- `revo stats [--days N] [--all] --json` reads the `revo --auto` journals only (no network): `scope` (`repo` or
  `all`), `days` (default 30), `runs` (`--auto` decisions in the period), `with_telemetry` (runs with per-block data),
  `levels` (`"0"`, `"1"`, `"2"` → count), `reviews` (`complete`, `partial`, `none` among levels 1–2), `reasons`
  (`code`, `count` — runs raised by it, top 10), `level1` (`reviews`, `issues`), `models` — per `engine` and `model`:
  `runs`, `ok`, `fail`, `limit`, `skipped_limit`, `too_big`, `clean`, `issues`, `http_429` (runs that got a 429),
  `retry_saved` (of them, ended with a review), `avg_duration_s` (null without data), `tokens` (`prompt`,
  `candidates`, `thoughts`, `total`). Without `--all` it needs a git repository (`not_git`).
- `revo level --json` is the assessment: `ok` (false with secrets), `exit` (0, or 6 with secrets), `label`, `level`
  (0–2), `hard`, `base` (null — from the root), `head`, `base_source` (`journal`, `upstream`, `parent`, `root`,
  `arg`), `commits` (oldest first), `lines`, `files`, `reasons` (`level`, `code`, `text`, `path`, `hard`), `debt`
  (level 0 only: `commits`, `lines`, `max_commits`, `max_lines`; otherwise null), `secrets` (`commit`, `path`,
  `line`, `kind` — never the value), `repo_config` (`none`, `trusted`, `untrusted`), `generated` (files that look
  generated — a log or a big non-code text file not covered by `auto.exclude`: `path`, `lines` added; a hint only,
  the level does not depend on it). Reason codes: `merge`,
  `deleted`, `renamed`, `binary`, `submodule`, `symlink`, `mode`, `force_path`, `min_path`, `not_safe`,
  `unparsed_path`, `long_line`, `code_block`, `frontmatter`, `html`, `size0`, `deleted_lines`, `files0`, `debt`,
  `size1`, `untrusted_config`, `requested`, `requested_hard`.
- `revo --auto --json`: with a review, the run object above plus `auto` (the assessment) — and `head_moved: true`
  with `ok: false`, `exit: 1` when the assessed HEAD left HEAD's history during the review (a branch switch, a
  rebase — it covers nothing; commits on top of it do not count as a move); otherwise `ok`, `exit`,
  `label`, `auto` and `status`: `skipped` (level 0, no review), `nothing` (no new commits), `secret` (exit 6).
