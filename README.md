<h1 align="center">Revolver</h1>

<p align="center">
  A code review chain for coding agents.<br>
  Codex, Claude and Gemini review every commit, read-only, and a fallback steps in when one hits its limit.
</p>

<p align="center">
  <a href="https://github.com/igor-batrakov/revolver/actions/workflows/test.yml"><img src="https://github.com/igor-batrakov/revolver/actions/workflows/test.yml/badge.svg" alt="Tests"></a>
  <img src="https://img.shields.io/badge/macOS-only-black?logo=apple" alt="macOS">
  <img src="https://img.shields.io/badge/python-3.9%2B-blue?logo=python&logoColor=white" alt="Python 3.9 or later">
  <img src="https://img.shields.io/badge/dependencies-none-brightgreen" alt="No dependencies">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
</p>

<p align="center">
  <b>English</b> · <a href="README.ru.md">Русский</a>
</p>

<p align="center">
  <img src="docs/images/revo-auto-en.png" width="820" alt="revo --auto after a commit to billing code: Codex is on a limit, Claude Fable reviews instead, Claude Opus reviews as the second required reviewer, and the last line says who reviewed">
</p>

An agent that writes code also needs someone to check it. One reviewer is not enough: Codex runs out of its
5-hour window in the middle of the day, Claude answers with an overload error, and the commit goes in unchecked.
`revo` puts the reviewers you have in a chain. Required reviewers always run; when one fails, a fallback below it
takes over. After every commit `revo --auto` decides from git alone whether the change needs no review, a light
one or a full adversarial one, and its last line names who actually reviewed — that line goes into the commit
message.

```sh
pipx install git+https://github.com/igor-batrakov/revolver
revo init --yes && revo doctor
```

## What you get

- **A chain of reviewers.** The `codex` and `claude` CLIs with your own accounts, the Gemini API with your key,
  or Gemini on Vertex AI with your `gcloud` login. Any model and effort per block, blocks on and off, any order.
- **Required and fallback reviewers.** Several required reviewers run in parallel. A fallback runs only for a
  required reviewer above it that gave no review, and only for the failure it is set to cover: an account limit
  or any failure.
- **The review level from the commit itself.** A typo fix in the docs gets no review, a small change gets one
  light review, billing code, migrations, auth, CI or deletions get the full chain with an adversarial prompt.
  Keys and tokens in the diff stop everything.
- **Account limits shared across sessions.** When Codex reports a limit, every agent on the machine skips it
  until the reset, and revo checks once whether the provider lifted it early. revo never spends paid limit
  resets.
- **A pre-push hook.** A push waits until every commit in it has the review its level needs.
- **Read-only reviewers.** A reviewer sees only the repository under review, cannot write and, for Codex, has
  no network. The details are in [SECURITY.md](SECURITY.md).
- **A JSON interface for GUIs.** Every command answers in JSON with `--json`; `revo apply` edits the chain
  safely from another program ([docs/json.md](docs/json.md)).

macOS, Python 3.9 or newer, standard library only.

## The chain, as revo sees it

<p align="center">
  <img src="docs/images/revo-ls-en.png" width="660" alt="revo ls: two required reviewers, Codex sol and Claude Opus, and two fallbacks for a limit, Gemini Flash switched off and Claude Fable">
</p>

Here Codex and Claude Opus both review every commit. When Codex hits its limit, Claude Fable reviews in its
place; Gemini Flash is ready for the same job but switched off. Nothing stands below Opus, so a failed Opus
makes the review incomplete (exit 3), and your agent asks you whether to commit.

`revo ls` shows the chain, `revo dry` shows who a review would call, without calling anyone. Blocks are edited
by number: `revo off 3`, `revo up 4`, `revo set 1 effort=xhigh`. The full rules are in
[The chain](#the-chain) below.

## Works with Agents Usage

[Agents Usage](https://github.com/igor-batrakov/agents-usage) is a macOS menu bar app that shows the usage
limits of AI coding subscriptions. When it finds `revo`, it adds a **Review chain** tab: reviewers, roles,
models and efforts are edited there with drag-and-drop and menus, and the model lists come from the providers.
The popover shows which required reviewer is on a limit right now and who reviews instead.

<p align="center">
  <img src="docs/images/review-chain-tab-en.png" width="520" alt="Agents Usage settings, Review chain tab: Codex and Claude Opus required, Gemini on Vertex AI covers a Codex limit, Claude Fable covers any Codex failure">
  &nbsp;
  <img src="docs/images/popover-en.png" width="172" alt="Agents Usage popover; the last line says Codex is on a limit and Gemini reviews instead">
</p>

The app goes through `revo apply` and never edits revo's files itself.

## Install

```sh
pipx install git+https://github.com/igor-batrakov/revolver   # or: uv tool install git+https://…
revo init                         # preview a chain from the CLIs found in PATH
revo init --yes                   # write it to ~/.config/revolver/chain.json
revo doctor                       # is everything ready
```

The package is `revolver-review`; it is not on PyPI yet.

You need at least one reviewer: the `codex` (OpenAI Codex) or `claude` (Claude Code) CLI, or Gemini (an API key
for the `gemini` engine, or a gcloud login for `vertex`). revo calls the CLIs as they are, with your own
accounts.

To make an agent use revo, add the rule to the project's agent instructions: `revo rule` prints it,
`revo rule --yes` appends it to the project's `AGENTS.md` (or `CLAUDE.md`, if that is the file the project has). An example for Claude Code with compatibility wrappers is in
[contrib/claude-code](contrib/claude-code/README.md).

**Gemini through the API (`gemini` engine).** No CLI: revo calls the Gemini API (`generateContent`) itself with
your key from `GEMINI_API_KEY` or the keychain:

```sh
security add-generic-password -s revolver-gemini -a api-key -w   # asks for the key, keeps it out of shell history
revo add gemini gemini-3.8-flash high   # a disabled fallback block at the end; revo on N, then revo doctor
```

The model has no access to your files. revo sends it the project rules (`AGENTS.md`), the diff of the target and
the changed files after the change; secret files are left out, and a payload that looks like it holds a secret is
not sent. Over 600 KB only the diff is sent; a bigger diff gets no review (the chain goes on). `effort`
(low/medium/high, and xhigh where the model takes it: `revo engines` shows the levels of each model) is the
model's thinking level; `--hard` is an adversarial prompt. An HTTP 429 is retried once (after `Retry-After`, at
most 120 s, or 60 s, within the 900 s budget of the block); a second 429 is a plain failure, no limit is
recorded.

**Gemini on Vertex AI (`vertex` engine).** The same review through Google Cloud, authorised by your `gcloud`
login instead of a key — for organisations that disallow API keys, or to pay with Google Cloud credits. revo
takes a short-lived token from `gcloud auth print-access-token` (never printed) and the project from the block's
`project` field, else `REVO_VERTEX_PROJECT`, else `gcloud config get-value project`; the project is billed
(`x-goog-user-project`). Enable the Vertex AI API (`aiplatform.googleapis.com`) in the project first.

```sh
gcloud config set project <project-id>
revo add vertex gemini-3.8-flash high
```

**agy (Google Antigravity)** runs the unmodified CLI headless (`agy -p … --mode plan`) on your own Antigravity
plan; Google's terms (section 6) allow that and calls from another harness. revo never touches Antigravity's OAuth
tokens. agy is an explicit choice (`revo add agy …`): it is off in the defaults, `revo init` does not offer it, and
an agy block needs the agy review hook (below). A change with a secret file is not given to agy. Each run gets its
own permission rules (`--settings`: the review commands, secret home directories closed), so your "always allow"
choices in an interactive agy do not reach a review, and a tool call the hook did not answer (agy lets it through
when a hook fails) makes the run no review. If the terms change again, `BLOCKED = True` in
`revolver/engines/agy.py` turns agy off for good: an agy block fails at once, `agy-review` exits 1.

## Auto mode

The agent commits as soon as a piece of work is done; `revo --auto` then looks at the commits from the last
covered review up to HEAD and picks the level from git alone (no network):

- **0 — no review**: plain-text notes (`*.md`, `*.txt`, `*.rst`), at most 30 changed lines, 5 deleted, 3 files
  per commit; no deletions, renames, binaries, mode changes, symlinks, code blocks, front matter or HTML; not
  agent instructions or a handoff. Unreviewed level-0 commits are a debt: more than 3 commits or 100 lines makes
  the next run a level 1 review of the whole range.
- **1 — light**: the first required block with effort medium, one round; up to 80 lines and 3 files in the
  range.
- **2 — full**: the whole chain, up to `revo rounds` rounds; adversarial (`--hard`) for deletions, migrations and
  schemas, auth and payments, CI and deployment, hooks, dependency manifests and lock files, `.revolver.json`.
- **Secrets** (keys and tokens in added lines, `.env` and key files) stop everything with exit 6.

An agent may raise the level (`--min 1|2`, `--hard`), never lower it. An untrusted `.revolver.json` means at
least level 2. Thresholds and path patterns are the `auto` section of `chain.json`; a trusted `.revolver.json`
can only tighten the thresholds and add patterns. `auto.exclude` lists generated paths the Gemini API / Vertex AI
reviewer gets by name and size only (built in: `*.map`, `*.snap`, `*.min.js`, `*.min.css`); code (by extension or
`#!`) and the force/min-1 paths are always sent, and the level still counts excluded files. `--auto` hints at
files that look generated (logs, big non-code text).

Every decision goes to a journal in `~/.local/state/revolver/repos/`; `revo stats` sums it up: levels, models,
failures, time and tokens. Only a review with exit 0 covers its range. `revo hook pre-push --yes` installs a git
hook that refuses a push of commits no such review covered, unless they are level 0 within the debt (an existing
`pre-push` hook is kept and runs first). Commits made before `--auto` was adopted can be accepted as they are:
`revo accept <commit>` shows what is accepted (commit count, level, secrets) and asks y/N in a terminal; it
changes only what the hook counts as covered.

## Commands

```
revo [--json] [--hard] [<commit> | --base <branch>]   review (default: uncommitted changes)
revo --auto [--json] [--min 1|2] [--hard] [--base <commit>]   after a commit: revo picks the review level
revo level [--json] [--min 1|2] [--hard] [--base <commit>]    the level only: reasons, debt, secrets
revo hook pre-push [--yes]                   git hook: a push waits for the needed review (without --yes — preview)
revo rule [--yes [AGENTS.md|CLAUDE.md]]      the agent rule: print / append to the project file
revo accept <commit>                         count the history up to the commit as reviewed (in a terminal, y/N)
revo ls [--json]                             chain: # / on / role / engine / model / effort / takes over / limit
revo on N | off N | up N | down N            enable, disable, move a block up or down
revo set N model=… effort=… takes_over=… role=…   edit a block (effort is checked per engine;
                                             role=required or fallback; project=<id>|- — the Google
                                             Cloud project of a vertex block)
revo add <engine> <model> <effort>           append a new disabled fallback block
revo apply [--check] < ops.json              edit the chain with operations (for GUIs, docs/json.md)
revo status [--json] | reset [engine]        limits; reset
revo engines [--json] | version [--json]     engines (efforts, models, CLI); version and JSON schemas
revo models [--refresh] [--json]             model lists from the providers (fetched when older than a day, an hour if a chain model is missing, or --refresh)
revo dry [target]                            who would be called and in which order, without running
revo trust | untrust                         apply this repo's .revolver.json (until the file changes) / stop
revo init [--yes]                            new chain from installed CLIs (model default; without --yes — preview)
revo rounds [N]                              review rounds per commit (default 2): show / set
revo stats [--json] [--days N] [--all]       reviews from the --auto journal: levels, models, failures, 429, time, tokens
revo missing [ask|note]                      required block without a review: the commit waits / commit with a note
revo doctor [--json]                         is the chain ready: config, CLIs, reviewer hooks (1 — problems)
revo hook install [--yes]                    agy review hook in ~/.gemini/config/hooks.json (without --yes — preview)
```

`--hard` asks for an adversarial review (data changes, migrations, money, deletions) where the engine supports
it.

The last output line says who reviewed, e.g. `[revo: model gpt-6.1-sol, effort max]` or
`[revo: Codex limited until 23.10 14:30 — reviewed by Claude default, effort high]`; with several required
blocks, one part per block, joined by `; `. Put it into the commit message.

Exit codes: 0 — a review for every required block; 1 — no review at all, your call; 3 — incomplete: some required
block got no review (the last line names it, and `missing_review` says what to do: `ask` — the commit waits for
you, `note` — commit with a note about it; without any review the commit always waits); 2 — launch or validation
error; 4 — the config changed during an edit (`base` mismatch); 5 — the config is busy with another edit for more
than 3 s; 6 — `--auto` found a secret, no review. With `--json` the answer is JSON in stdout whatever the
outcome; the format is in [docs/json.md](docs/json.md).

`review_rounds` (`revo rounds`) is how many review runs an agent makes per commit before it fixes or writes down
the remaining findings and commits. revo does not repeat reviews itself: the agent's rules read the number.

Language of messages and model prompts: English or Russian. `REVO_LANG=en|ru`, then `lang` in `chain.json`, then
`LC_ALL` / `LC_MESSAGES` / `LANG`, English by default. A review counts with both "No issues found" and
«Замечаний нет», whatever language was asked for.

## The chain

The built-in defaults are `codex` → `claude` → `agy` (off: it needs an Antigravity plan and the review hook), all with model `default` (no model
flag is passed, the CLI uses its own), effort `high`; any failure hands the review to the next block.
`revo init` builds the same from the CLIs found in `PATH`.

Every block has a `role`, and the chain is read top to bottom:

- `required` — always runs. Several required blocks run in parallel, and each must get a review.
- `fallback` — runs only for a required block **above it** that gave no review: for the topmost such block
  whose failure fits its `takes_over`. One fallback covers one required block; if it fails too, the next one
  below tries. A fallback with the same model and effort as a required block that already reviewed is skipped.

`takes_over` of a fallback says which failure it covers:

- `any_fail` — no review for any reason;
- `limit` — an account limit (of the required block or of a fallback already tried for it; the codex adapter
  detects limits), or a change too big for the gemini/vertex request (over 600 KB even without full files): a
  fallback of another kind, such as claude, can still review it.

A required block has `takes_over` `-`. A chain where no block has a `role` (an older config) keeps its old
meaning: the first enabled block is required, the rest are fallbacks. The first edit that sets a role writes
these roles into the file.

With `limit` fallbacks a non-limit failure of the required reviewer (an unknown model, a rejected effort) reaches
nobody: you see the error instead of a silent review by a weaker model. An example: Codex and Opus both review;
Gemini covers a Codex limit; Fable covers Codex for any failure. Nothing is below Opus, so a failed Opus makes
the review incomplete (exit 3); a fallback for every required block goes at the bottom.

```json
{
  "version": 1,
  "chain": [
    {"id": "sol", "engine": "codex", "model": "gpt-6.1-sol", "effort": "max", "role": "required", "takes_over": "-"},
    {"id": "gemini", "engine": "gemini", "model": "gemini-3.8-flash", "effort": "high", "role": "fallback", "takes_over": "limit"},
    {"id": "fable", "engine": "claude", "model": "claude-fable-5-1", "effort": "high", "role": "fallback", "takes_over": "any_fail"},
    {"id": "opus", "engine": "claude", "model": "claude-opus-5-5", "effort": "high", "role": "required", "takes_over": "-"}
  ],
  "limit_max_wait_min": 30,
  "review_timeout_min": 30,
  "review_rounds": 2,
  "missing_review": "ask"
}
```

Fields of `~/.config/revolver/chain.json`:

| Field | Meaning |
|---|---|
| `chain` | blocks in order: `id` (letters, digits, `._-`), `engine` (`codex`, `claude`, `gemini`, `vertex`, `agy`), `model` (`default` or a name of letters, digits, `._-`; for gemini and vertex `default` is `gemini-3.8-flash`), `effort` (codex and claude: low/medium/high/xhigh/max; gemini and vertex: low/medium/high, and xhigh where the model takes it, the thinking level; agy: low/medium/high, appended to the model name), `on`, `role`, `takes_over`, `project` (vertex only: the Google Cloud project to use and bill) |
| `limit_max_wait_min` | the longest a recorded account limit keeps an engine out, minutes (30) |
| `review_timeout_min` | the longest one codex or claude review may run, minutes (30, 1–240); then its process group is killed and an `any_fail` fallback takes over |
| `review_rounds` | review runs per commit for the agent's rules (2); one number for the whole chain, a trusted `.revolver.json` may set its own |
| `missing_review` | a required block without a review while others reviewed: `ask` (the commit waits) or `note` (commit with a note) |
| `lang` | `en` or `ru`; absent means the environment decides |
| `second` | reserved, must be `[]` (several required blocks do this job) |
| `legacy_codex_limit_file` | optional: a file where an older script kept the Codex limit (epoch seconds); read only when set |

Config layers: environment variables > `.revolver.json` at the repository root (after `revo trust`) >
`~/.config/revolver/chain.json` > built-in defaults. A layer with `chain` replaces the whole chain. Variables for
a single run: `CODEX_MODEL`, `CODEX_EFFORT`, `CODEX_FALLBACK_MODEL` (a second Codex model right after the first,
on any failure), `CODEX_LIMIT_GEMINI_MODEL`, `CODEX_LIMIT_CLAUDE_MODEL`, `CODEX_LIMIT_CLAUDE_EFFORT`.

Limits live in `~/.local/state/revolver/limits.json`, shared by all sessions on the machine. When a Codex limit is
recorded, revo asks the server once, quietly, before skipping Codex (`codex app-server`, `account/rateLimits/read`:
no model call, nothing spent); if the provider lifted the limit early, Codex is called right away. revo never
spends manual limit resets. `revo reset codex` forgets a recorded limit.

## Editing the chain

```
revo ls                             the chain, where the config comes from, who is limited
revo dry                            who a review of uncommitted changes would call, without running anything
revo off 3 · revo on 2              disable, enable a block (the number is the first column of revo ls)
revo up 2 · revo down 2             move a block
revo set 1 effort=xhigh             change effort, model or takes_over
revo set 4 role=required            make a block required (takes_over becomes -)
revo add claude claude-opus-5-5 high   a new disabled fallback block at the end
revo missing note                   an incomplete review: commit with a note instead of waiting
```

The first edit (or `revo init --yes`) creates `chain.json`. All edits, from the terminal and through `revo apply`,
go one way: a lock next to the file (`.chain.lock`), validation, a temporary file and rename. You may edit the
file by hand, but not at the same time as revo; an error in it makes every call exit 2 with no review. Delete the
file to return to the defaults.

**Per repository:** `.revolver.json` at the repository root, in the `chain.json` format. The reviewed code writes
it itself and could switch off strong reviewers, so it applies only after `revo trust` in that repository.
`revo trust` works only in a terminal: it shows the diff against the last trusted version (kept in
`~/.config/revolver/trusted/`) and asks y/N. The path and sha256 are remembered in
`~/.config/revolver/trusted.json`, and any edit of the file drops trust; `revo untrust` drops it explicitly. An
untrusted file is reported in stderr; an applied one also in the last output line.

**agy review hook.** Without a hook the agy reviewer can read files outside
the repository, so an agy block does not run until `~/.gemini/config/hooks.json` has an entry with matcher `.*`
whose file matches the packaged `revolver/hookscripts/agy-review-hook.py` by sha256; a stale copy does not count
either. The chain then goes on as if Gemini failed. `revo doctor` checks the hook. `revo hook install` shows what
it would change; with `--yes` it copies the hook to `~/.local/share/revolver/` and adds the entry
`revolver-agy-review` (the old `hooks.json` is backed up next to it, other entries are left alone). The Claude
hook is passed to each run by revo itself.

## Layout

- `revolver/cli.py` — the CLI; `revolver/chain.py` — the revolver and the last line; `revolver/config.py`,
  `revolver/state.py`; `revolver/models.py` — model lists fetched by `revo models`; `revolver/auto.py` — levels,
  secrets and the journal of `--auto`; `revolver/stats.py` — `revo stats`; `revolver/githook.py` — the pre-push
  hook; `revolver/rule.py` — `revo rule`; `revolver/engines/` — codex, claude, gemini (API), vertex (Vertex AI)
  and agy adapters; `revolver/hookscripts/` — read-only hooks for agy and claude.
- `contrib/claude-code/` — wiring into Claude Code: an example CLAUDE.md rule and compatibility wrappers.
- `tests/` — stub CLIs only, no network: `bash tests/test_revo.sh`, `python3 tests/test_json.py`,
  `python3 tests/test_hook.py`, `python3 tests/test_hook_env.py`, `python3 tests/test_hook_claude.py`,
  `python3 tests/test_codex_profile.py` (Python 3.11+), `python3 tests/test_hook_install.py`,
  `python3 tests/test_auto.py`, `python3 tests/test_gemini.py` (a local stub API server),
  `python3 tests/test_models.py` (`revo models`: stub codex app-server, gcloud and API server),
  `python3 tests/test_timeout.py`.
- `docs/json.md` — the `--json` format and `revo apply`, for GUIs.

## License

MIT, see [LICENSE](LICENSE).
