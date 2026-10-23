# Revolver

A code review chain for coding agents. Reviewers (Codex, Claude, Gemini CLIs) stand in blocks, in order. When one
fails (an account limit, an error, an empty answer), the revolver turns to the next one. Blocks can be switched on
and off, reordered, and given another model or effort. The command is `revo`.

Every reviewer is read-only and limited to the repository under review (see [SECURITY.md](SECURITY.md)).

macOS and Linux, Python 3.9 or newer, standard library only. Windows is not supported.

## Install

```
pipx install git+https://github.com/igor-batrakov/revolver   # or: uv tool install git+https://…
revo init                         # preview a chain from the CLIs found in PATH
revo init --yes                   # write it to ~/.config/revolver/chain.json
revo hook install --yes           # only if the chain has Gemini (agy): its read-only hook
revo doctor                       # is everything ready
```

The package is `revolver-review`; it is not on PyPI yet.

You need at least one reviewer CLI: `codex` (OpenAI Codex), `claude` (Claude Code) or `agy` (Google Antigravity).
revo calls them as they are, with your own accounts.

## Commands

```
revo [--json] [--hard] [<commit> | --base <branch>]   review (default: uncommitted changes)
revo ls [--json]                             chain: # / on / engine / model / effort / takes over / limit
revo on N | off N | up N | down N            enable, disable, move a block up or down
revo set N model=… effort=… takes_over=…     edit a block (effort is checked per engine)
revo add <engine> <model> <effort>           append a new disabled block
revo apply [--check] < ops.json              edit the chain with operations (for GUIs, docs/json.md)
revo status [--json] | reset [engine]        limits; reset
revo engines [--json] | version [--json]     engines (efforts, models, CLI); version and JSON schemas
revo dry [target]                            who would be called and in which order, without running
revo trust | untrust                         apply this repo's .revolver.json (until the file changes) / stop
revo init [--yes]                            new chain from installed CLIs (model default; without --yes — preview)
revo rounds [N]                              review rounds per commit (default 2): show / set
revo doctor [--json]                         is the chain ready: config, CLIs, reviewer hooks (1 — problems)
revo hook install [--yes]                    Gemini review hook in ~/.gemini/config/hooks.json (without --yes — preview)
```

`--hard` asks for an adversarial review (data changes, migrations, money, deletions) where the engine supports it.

The last output line says who reviewed, e.g. `[revo: model gpt-6.1-sol, effort max]` or
`[revo: Codex limited until 23.10 14:30 — reviewed by Claude default, effort high]`. Put it into the commit message.

Exit codes: 0 — reviewed; 1 — no review, your call; 2 — launch or validation error; 4 — the config changed during an
edit (`base` mismatch); 5 — the config is busy with another edit for more than 3 s. With `--json` the answer is JSON
in stdout whatever the outcome; the format is in [docs/json.md](docs/json.md).

`review_rounds` (`revo rounds`) is how many review runs an agent makes per commit before it fixes or writes down the
remaining findings and commits. revo does not repeat reviews itself: the agent's rules read the number. An example
rule for Claude Code is in [contrib/claude-code](contrib/claude-code/README.md).

Language of messages and model prompts: English or Russian. `REVO_LANG=en|ru`, then `lang` in `chain.json`, then
`LC_ALL` / `LC_MESSAGES` / `LANG`, English by default. A review counts with both "No issues found" and
«Замечаний нет», whatever language was asked for.

## The chain

The built-in defaults are `codex` → `claude` → `agy`, all with model `default` (no model flag is passed, the CLI uses
its own), effort `high`; any failure hands the review to the next block. `revo init` builds the same from the CLIs
found in `PATH`.

`takes_over` says when a block takes over if there is no review yet before it:

- `any_fail` — someone earlier failed for any reason;
- `limit` — someone earlier hit an account limit (only the codex adapter detects limits for now);
- `-` — the first block. The first enabled block is always called; `-` elsewhere means `any_fail`.

With `limit` blocks a non-limit failure of the first reviewer (an unknown model, a rejected effort) reaches nobody:
you see the error instead of a silent review by a weaker model. An example in this style:

```json
{
  "version": 1,
  "chain": [
    {"id": "sol", "engine": "codex", "model": "gpt-6.1-sol", "effort": "max", "on": true, "takes_over": "-"},
    {"id": "gemini", "engine": "agy", "model": "gemini-3.8-flash", "effort": "high", "on": true, "takes_over": "limit"},
    {"id": "fable", "engine": "claude", "model": "claude-fable-5-1", "effort": "high", "on": true, "takes_over": "limit"}
  ],
  "limit_max_wait_min": 30,
  "review_rounds": 2
}
```

Fields of `~/.config/revolver/chain.json`:

| Field | Meaning |
|---|---|
| `chain` | blocks in order: `id` (letters, digits, `._-`), `engine` (`codex`, `claude`, `agy`), `model` (`default` or a name of letters, digits, `._-`), `effort` (codex and claude: low/medium/high/xhigh/max; agy: low/medium/high, appended to the model name), `on`, `takes_over` |
| `limit_max_wait_min` | the longest a recorded account limit keeps an engine out, minutes (30) |
| `review_rounds` | review runs per commit for the agent's rules (2) |
| `lang` | `en` or `ru`; absent means the environment decides |
| `second` | reserved, must be `[]` |
| `legacy_codex_limit_file` | optional: a file where an older script kept the Codex limit (epoch seconds); read only when set |

Config layers: environment variables > `.revolver.json` at the repository root (after `revo trust`) >
`~/.config/revolver/chain.json` > built-in defaults. A layer with `chain` replaces the whole chain. Variables for a
single run: `CODEX_MODEL`, `CODEX_EFFORT`, `CODEX_FALLBACK_MODEL` (a second Codex model right after the first, on any
failure), `CODEX_LIMIT_GEMINI_MODEL`, `CODEX_LIMIT_CLAUDE_MODEL`, `CODEX_LIMIT_CLAUDE_EFFORT`.

Limits live in `~/.local/state/revolver/limits.json`, shared by all sessions on the machine. When a Codex limit is
recorded, revo asks the server once, quietly, before skipping Codex (`codex app-server`, `account/rateLimits/read`:
no model call, nothing spent); if the provider lifted the limit early, Codex is called right away. revo never spends
manual limit resets. `revo reset codex` forgets a recorded limit.

## Editing

```
revo ls                             the chain, where the config comes from, who is limited
revo dry                            who a review of uncommitted changes would call, without running anything
revo off 3 · revo on 2              disable, enable a block (the number is the first column of revo ls)
revo up 2 · revo down 2             move a block
revo set 1 effort=xhigh             change effort, model or takes_over
revo add claude claude-opus-5-5 high   a new disabled block at the end
```

The first edit (or `revo init --yes`) creates `chain.json`. All edits, from the terminal and through `revo apply`,
go one way: a lock next to the file (`.chain.lock`), validation, a temporary file and rename. You may edit the file
by hand, but not at the same time as revo; an error in it makes every call exit 2 with no review. Delete the file to
return to the defaults.

**Per repository:** `.revolver.json` at the repository root, in the `chain.json` format. The reviewed code writes it
itself and could switch off strong reviewers, so it applies only after `revo trust` in that repository. The path and
sha256 are remembered in `~/.config/revolver/trusted.json`, and any edit of the file drops trust; `revo untrust`
drops it explicitly. An untrusted file is reported in stderr; an applied one also in the last output line.

**Gemini review hook.** Without a hook the agy reviewer can read files outside the repository, so an agy block does
not run until `~/.gemini/config/hooks.json` has an entry with matcher `.*` whose file matches the packaged
`revolver/hookscripts/agy-review-hook.py` by sha256; a stale copy does not count either. The chain then goes on as
if Gemini failed. `revo doctor` checks the hook. `revo hook install` shows what it would change; with `--yes` it
copies the hook to `~/.local/share/revolver/` and adds the entry `revolver-agy-review` (the old `hooks.json` is
backed up next to it, other entries are left alone). The Claude hook is passed to each run by revo itself.

## Layout

- `revolver/cli.py` — the CLI; `revolver/chain.py` — the revolver and the last line; `revolver/config.py`,
  `revolver/state.py`; `revolver/engines/` — codex, agy and claude adapters; `revolver/hookscripts/` — read-only hooks
  for agy and claude.
- `contrib/claude-code/` — wiring into Claude Code: an example CLAUDE.md rule and compatibility wrappers.
- `tests/` — stub CLIs only, no network: `bash tests/test_revo.sh`, `python3 tests/test_json.py`,
  `python3 tests/test_hook.py`, `python3 tests/test_hook_env.py`, `python3 tests/test_hook_claude.py`,
  `python3 tests/test_codex_profile.py` (Python 3.11+), `python3 tests/test_hook_install.py`.
- `docs/json.md` — the `--json` format and `revo apply`, for GUIs.

## License

MIT, see [LICENSE](LICENSE).
