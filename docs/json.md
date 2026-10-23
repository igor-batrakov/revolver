# `revo … --json` and `revo apply` format (schema 1)

The contract for GUIs and scripts. A client never reads or writes Revolver's files itself: only these commands.

## General

- Every answer has `"schema": 1` and `"ok"`. Compatible new fields keep the schema number; an incompatible change
  gets a new number. A client must skip fields it does not know.
- `revo version --json` → `{"schema": 1, "ok": true, "version": "0.2.0.dev0", "schemas": [1]}`. If the schema is not
  supported, the client shows "update revo" rather than a parse error.
- Times are epoch seconds only (integers). The client formats them.
- JSON goes to stdout whatever the outcome, non-zero exit codes included. A human-readable error line is repeated in
  stderr.
- JSON comes from `version`, `ls`, `status`, `engines`, `dry`, `doctor`, `apply` and the review. The other commands
  (`on/off/up/down/set/add`, `reset`, `trust`, `hook`, `help`) answer `--json` with a `usage` error right away and
  do nothing.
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

A review has its own codes (0/1/2, plus 3 for `agy-review`), see the README.

### Error

```json
{"schema": 1, "ok": false,
 "error": {"code": "invalid_effort", "block": "gemini", "field": "effort", "value": "max",
           "message": "new config: block 3 — effort 'max' for agy: allowed low/medium/high"}}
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
| `unsupported_schema` | the operations' `schema` is not 1 (or missing) |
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
| `invalid_takes_over` | `takes_over` is not one of `-`, `limit`, `any_fail` |
| `unknown_engine` | the engine is not one of `codex`, `agy`, `claude` |
| `duplicate_id` | a repeated `id` |
| `unsupported_second` | a non-empty `second` (extra reviewers are not supported yet) |
| `invalid_id` | a block `id` with characters other than letters, digits and `._-` |
| `missing_file`, `symlink` | `revo trust`: no `.revolver.json`; the file is a symlink (never trusted or applied) |
| `registry_invalid` | `revo hook install`: `~/.gemini/config/hooks.json` cannot be parsed and is not rewritten |
| `hook_install_failed` | the hook was written, but the check after writing failed |
| `registry_changed` | exit 4: `hooks.json` changed during `revo hook install`; someone else's edit was not overwritten, retry |
| `not_git`, `no_enabled_blocks` | review only: not a git repository; no enabled blocks |
| `config_exists`, `cli_missing` | `revo init`: a config already exists; no reviewer CLI in `PATH` |
| `internal` | an unexpected revo crash (a bug in revo itself); the traceback is in stderr |
| `io_error` | the config file cannot be read or written |

## `revo ls --json`

```json
{"schema": 1, "ok": true,
 "config_path": "/Users/u/.config/revolver/chain.json",
 "state_path": "/Users/u/.local/state/revolver/limits.json",
 "config_rev": "defaults",
 "source": "defaults", "env": [], "repo_path": null, "repo_ignored": null,
 "chain": [{"id": "sol", "engine": "codex", "model": "gpt-6.1-sol", "effort": "max", "on": true, "takes_over": "-"}, "…"],
 "effective": ["…"],
 "settings": {"review_rounds": 2}, "effective_settings": {"review_rounds": 2},
 "state": {"sol": {"limit_until": 1792745400, "active": true, "limit_source": "revo", "account": null}, "…": {}},
 "effective_state": {"…": {}}}
```

Everything in the answer comes from one read of `chain.json`. With a concurrent `apply`, `chain`, `config_rev` and
`effective` do not mix old and new.

- `chain` is the global config (`config_path`; without the file, the built-in defaults) in the format `apply`
  accepts. Every block has `on` and `takes_over`, even when the file lacks them. Block fields the client does not
  know are shown as they are and never sent back.
- `config_rev` is the sha256 of the `chain.json` content, or `"defaults"` without the file. It goes to `apply` as
  `base`.
- `source` is where the effective chain comes from: `defaults`, `global`, `repo` (`.revolver.json`, its path in
  `repo_path`) or `env` (environment variables listed in `env`, e.g. `CODEX_MODEL`). `effective` is the chain in
  force with the repository and the environment applied. For a GUI started from Finder it usually equals `chain`;
  when it does not, the client shows `source` and `config_path`.
- `settings` are the top-level settings of the global config that `apply` edits; `effective_settings` include a
  trusted `.revolver.json`. `review_rounds` is how many review runs an agent makes per commit (1–20, default 2);
  revo does not repeat reviews itself, the agent's rules read the number (`revo rounds`). `lang` is `en`, `ru` or
  `null` when not set (then the environment decides).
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
{"schema": 1, "ok": true, "state_path": "…/limits.json",
 "limits": {"codex": {"until": 1792745400, "reason": "gpt-6.1-sol: resets 11:59 PM", "seen_at": 1792743600,
                      "source": "revo"}}}
```

Only limits in force, per engine. `reason` is built from revo's own template (model and reset time) and never
contains CLI output (`tests/test_revo.sh` 45). `seen_at` is `null` for `legacy`.

## `revo engines --json`

```json
{"schema": 1, "ok": true, "takes_over": ["-", "limit", "any_fail"],
 "engines": [{"name": "codex", "display": "Codex", "efforts": ["low", "medium", "high", "xhigh", "max"],
              "models": ["default", "gpt-6.1-sol", "gpt-6-astra"], "custom_model": true,
              "model_pattern": "^[A-Za-z0-9._-]+$", "hard": true,
              "installed": true, "path": "/opt/homebrew/bin/codex"}, "…"]}
```

- `models` are known models for a drop-down; the first one is `default`: no model flag is passed and the CLI uses
  its own. With `custom_model` true, any name matching `model_pattern` may be entered.
- For `agy` the effort is appended to the model name (`gemini-3.8-flash` + `high`); `chain` stores the model
  without it.
- `installed` and `path` come from looking for the CLI file (it is not run): the absolute `PATH` entries, then
  `~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin`.
- `hard`: the engine has an adversarial mode (`--hard`).

## `revo apply [--check]`

Operations on stdin rather than a whole chain:

```json
{"schema": 1, "base": "<config_rev>", "order": ["gemini", "sol", "astra", "fable"],
 "set": {"gemini": {"on": false}, "sol": {"effort": "xhigh"}}}
```

- `base` is required. `order`, `set` and `settings` are optional.
- `settings` edits only `review_rounds` (an integer 1–20) and `lang` (`en`, `ru` or `null`):
  `{"settings": {"review_rounds": 3}}`. `"lang": null` removes `lang` from `chain.json`, and the language comes from
  the environment again ("system default"); `diff.settings` then has `new: null`. For `review_rounds` `null` is an
  error.
- `order` is a permutation of the same `id`s. Blocks are added and removed only in the terminal (`revo add`, editing
  the file).
- `set` edits only `on` (bool), `model`, `effort` and `takes_over` (non-empty strings).
- Under the lock (at most 3 s, else exit 5) revo compares `base`: a mismatch gives exit 4. Then it applies `order`,
  then `set`, validates the result as when loading the config, and writes through a temporary file and rename.
  Fields not in the operations stay as they were. If nothing changed, the file is not rewritten.
- `--check` does the same validation and `base` comparison without writing or locking. A "what will change" window
  is built by the same code as the write.

The answer is always JSON, no `--json` flag needed:

```json
{"schema": 1, "ok": true, "check": false, "config_rev": "<new>",
 "chain": ["…the resulting chain in the ls format…"],
 "diff": {"order": {"old": ["sol", "astra", "gemini", "fable"], "new": ["gemini", "sol", "astra", "fable"]},
          "changes": [{"id": "gemini", "field": "on", "old": true, "new": false},
                      {"id": "sol", "field": "effort", "old": "max", "new": "xhigh"}]}}
```

`diff.order` is `null` when the order did not change. `diff.settings` is a list of `{field, old, new}` for changed
settings, empty when they were not touched. With `--check`, `config_rev` is the current one, the same that goes as
`base` into the next `apply`.

The terminal `revo on/off/up/down/set` go the same way. Their `base` is the config the block number was taken from:
if another session edited the config in between, the result is exit 4, not an edit of the wrong block.

## `revo doctor --json`

```json
{"schema": 1, "ok": true, "healthy": false,
 "checks": [{"name": "config", "ok": true, "code": "ok", "detail": "…"},
            {"name": "cli:agy", "ok": true, "code": "ok", "detail": "/Users/u/.local/bin/agy"},
            {"name": "hook:agy", "ok": false, "code": "hook_missing", "detail": "…"}]}
```

`ok` means the command ran. Whether the chain is ready is in `healthy`, with exit code 0 or 1. Checks: `config`,
`trust` (a note only), `cli:<engine>` for enabled engines, `hook:agy` (`hook_missing`, `hook_stale`,
`registry_invalid`, `hook_source_missing`), `hook:claude`. Extra rows `hook:agy:<entry>` with `ok: true` point at
stale registry entries that can be removed.

## Other `--json`

- The review (`revo --json …`) is a run object: `ok`, `exit`, `reviewer`, `verdict`, `issues`, `attempts` and so on
  (`revolver/cli.py`, `run_json`). A launch error gives an error object as above.
- `revo dry --json` is the plan: `target`, `steps` (`id`, `engine`, `model`, `effort`, `when`, `argv`,
  `limit_until`).
