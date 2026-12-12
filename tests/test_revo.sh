#!/bin/bash
# revo test: the scenarios of the replaced scripts (1–8, through the codex-review and agy-review wrappers) and new
# ones (9–). Stub codex/agy/claude in PATH, substituted HOME and XDG paths, a temporary git repository.
set -u
SRC=$(cd "$(dirname "$0")/.." && pwd)
W=$(mktemp -d "${TMPDIR:-/tmp}/revo-test.XXXXXX")
# the test directory is removed on exit, even after a failure
trap 'rm -rf "$W"' EXIT
# the scenarios run on a copy with agy allowed (tests/tree_copy.sh), scenario 52 on a copy with the kill switch on
ROOT="$W/src"
bash "$SRC/tests/tree_copy.sh" "$SRC" "$ROOT" || exit 1
# review logs (codex-review-<pid>-….log) go to the test directory, not the shared $TMPDIR; a trailing slash as on macOS
mkdir -p "$W/tmp"; export TMPDIR="$W/tmp/"
mkdir -p "$W/home/.claude/bin" "$W/home/.claude/state" "$W/stub" "$W/repo" "$W/xdg/config" "$W/xdg/state"
ln -s "$ROOT/revo" "$W/home/.claude/bin/revo"
# the wrappers from contrib/claude-code, with revo given explicitly
ln -s "$ROOT/contrib/claude-code/codex-review" "$W/home/.claude/bin/codex-review"
ln -s "$ROOT/contrib/claude-code/agy-review" "$W/home/.claude/bin/agy-review"
export REVO_BIN="$W/home/.claude/bin/revo"
LOG="$W/calls.log"

mk() { printf '%s\n' "$2" > "$W/stub/$1"; chmod +x "$W/stub/$1"; }
# each stub's mode comes from the file $W/<name>.mode
# codex app-server is the limit probe: mode from $W/probe.mode (allowed/denied/null/hang, anything else fails),
# everything from stdin goes to $W/probe.log (apart from calls.log, so review call counts stay as they were)
mk codex '#!/bin/bash
if [ "$1" = app-server ]; then
  echo "codex $*" >> '"$W"'/probe.log
  case "$(cat '"$W"'/probe.mode 2>/dev/null)" in
    allowed) v=true;; denied) v=false;; null) v=null;; hang) exec sleep 30;;
    # another session wrote a fresh limit during the probe
    race) v=true; T=$(( $(date +%s) + 1200 )); printf "{\"codex\": {\"until\": %s, \"reason\": \"другая\", \"seen_at\": %s}}" $T $T > '"$W"'/xdg/state/revolver/limits.json;;
    *) exit 1;;
  esac
  while IFS= read -r line; do
    echo "  $line" >> '"$W"'/probe.log
    case "$line" in
      *"\"id\": 1,"*) echo "{\"id\": 1, \"result\": {}}";;
      *rateLimits/read*) echo "{\"id\": 2, \"result\": {\"ordinaryUsageAllowed\": $v, \"rateLimits\": {}}}"; exit 0;;
    esac
  done
  exit 0
fi
echo "codex $*" >> '"$LOG"'
{ echo "GIT_CONFIG_GLOBAL=${GIT_CONFIG_GLOBAL:-} GIT_CONFIG_NOSYSTEM=${GIT_CONFIG_NOSYSTEM:-}"; echo "cwd=$(pwd -P)"
  echo "params=${GIT_CONFIG_PARAMETERS:-}"; echo "excl=$(git config --get core.excludesFile 2>&1)"; } > '"$W"'/codex-gitvars.txt
case "$(cat '"$W"'/codex.mode)" in
  limit) echo "ERROR: You’ve hit your usage limit. Upgrade to Pro, or try again at 11:59 PM."; exit 1;;
  limit-soon) echo "ERROR: You’ve hit your usage limit. Try again at $(date -v+10M "+%I:%M %p")."; exit 1;;
  # a limit with unrelated output (which must not get into reason or the JSON for a GUI)
  limit-noisy) echo "OPENAI_API_KEY=sk-leak-123 /Users/x/.ssh/id_rsa"; echo "ERROR: You’ve hit your usage limit (sk-leak-456). Upgrade to Pro, or try again at 11:59 PM. Details: sk-leak-789"; exit 1;;
  # the dated format; above it, code that was read with its own "try again at", which must not be taken
  limit-dated) echo "+ msg = \"try again at 11:59 PM\""; echo "ERROR: You’ve hit your usage limit. Upgrade to Pro or try again at $(date -v+10M "+%b %-dth, %Y %I:%M %p")."; exit 1;;
  limit-dated-past) echo "ERROR: You’ve hit your usage limit. Upgrade to Pro or try again at $(date -v-10M "+%b %-dth, %Y %I:%M %p")."; exit 1;;
  # server overload, while the code that was read has limit texts, one of them on an "ERROR:" line (seen live)
  capacity) echo "    # «You’ve hit your usage limit … try again at 12:20 PM»"; echo "ERROR: You’ve hit your usage limit. Try again at 11:59 PM."; for i in $(seq 100); do echo "exec line $i"; done; echo "ERROR: Selected model is at capacity. Please try a different model."; exit 1;;
  fail) echo "stream error"; exit 1;;
  # a non-limit failure, while another session wrote a fresh Codex limit during the call
  failrace) T=$(( $(date +%s) + 1200 )); printf "{\"codex\": {\"until\": %s, \"reason\": \"другая\", \"seen_at\": %s}}" $T $T > '"$W"'/xdg/state/revolver/limits.json; echo "stream error"; exit 1;;
  unsupported) echo "ERROR: model_reasoning_effort \"max\" is not supported for this model"; exit 1;;
  # a slow answer: several required blocks run in parallel (51)
  slow) sleep 2;;
esac
echo "codex"; echo "Замечаний нет (codex)"; exit 0'
mk agy '#!/bin/bash
echo "agy $*" >> '"$LOG"'
# revo asks for stream-json: the answer comes as a final result event, as agy prints it
answer() { case " $* " in *" --output-format stream-json "*) printf "{\"event\": \"result\", \"result\": {\"status\": \"SUCCESS\", \"response\": \"%s\"}}\n" "$ANSWER";; *) echo "$ANSWER";; esac; }
echo "agy rgcfg=${RIPGREP_CONFIG_PATH:-}" >> '"$W"'/rg-env.txt
case "$(cat '"$W"'/agy.mode)" in
  fail) echo "quota exhausted"; exit 1;;
  noformat) ANSWER="Ожидаю ответа субагента" answer "$@"; exit 0;;
  perm) if [ ! -s '"$W"'/agy.perm-done ]; then echo 1 > '"$W"'/agy.perm-done; echo "no output produced: \"command\" permission"; exit 1; fi;;
  # the review hook disappears during the run that failed on a permission (53): the retry must not start
  permunhook) echo "{}" > '"$W"'/home/.gemini/config/hooks.json; echo "no output produced: \"command\" permission"; exit 1;;
  noenv) [ "${AGY_REVIEW:-}" = 1 ] || { echo "нет AGY_REVIEW"; exit 1; };;
  # stream-json as agy prints it (55): one tool call; "hooked" writes the review hook run log, "unhooked" does not
  hooked|unhooked)
    [ "$(cat '"$W"'/agy.mode)" = hooked ] && echo "{\"conv\": \"c1\", \"step\": 2, \"decision\": \"allow\"}" >> "$REVO_AGY_RUNLOG"
    echo "{\"event\": \"step_update\", \"step_update\": {\"conversation_id\": \"c1\", \"step_index\": 2, \"state\": \"DONE\", \"step_type\": \"tool\", \"tool_name\": \"read_file\"}}"
    echo "{\"event\": \"result\", \"result\": {\"conversation_id\": \"c1\", \"status\": \"SUCCESS\", \"response\": \"Замечаний нет\"}}"
    exit 0;;
  # events but no final SUCCESS result, while an event quotes the verdict (55)
  noresult)
    echo "{\"event\": \"step_update\", \"step_update\": {\"conversation_id\": \"c1\", \"step_index\": 1, \"state\": \"DONE\", \"step_type\": \"agent_response\", \"text\": \"Замечаний нет\"}}"
    echo "{\"event\": \"result\", \"result\": {\"conversation_id\": \"c1\", \"status\": \"ERROR\", \"response\": \"Замечаний нет\"}}"
    exit 0;;
  # plain text without events (an agy that ignored the flag), a lone JSON error object, an event cut after a
  # SUCCESS result (55): none is a review
  plain) echo "Замечаний нет"; exit 0;;
  errjson) echo "{\"status\": \"ERROR\", \"response\": \"Замечаний нет\"}"; exit 0;;
  cutafter)
    echo "{\"event\": \"result\", \"result\": {\"status\": \"SUCCESS\", \"response\": \"Замечаний нет\"}}"
    printf "{\"even\n"; exit 0;;
  # only a cut final result that still holds the verdict (55)
  cutresult) printf "%s\n" "{\"event\": \"result\", \"result\": {\"status\": \"SUCCESS\", \"response\": \"Замечаний нет\""; exit 0;;
  # stderr output without a newline glued before a tool event (55)
  glued)
    printf "warning: x{\"event\": \"step_update\", \"step_update\": {\"conversation_id\": \"c1\", \"step_index\": 2, \"step_type\": \"tool\"}}\n"
    echo "{\"event\": \"result\", \"result\": {\"conversation_id\": \"c1\", \"status\": \"SUCCESS\", \"response\": \"Замечаний нет\"}}"
    exit 0;;
  # a tool event cut by other output on the same pipe (55)
  broken)
    echo "{\"event\": \"step_update\", \"step_update\": {\"conversation_id\": \"c1\", \"step_ind"
    echo "{\"event\": \"result\", \"result\": {\"conversation_id\": \"c1\", \"status\": \"SUCCESS\", \"response\": \"Замечаний нет\"}}"
    exit 0;;
  slow) sleep 2;;
esac
ANSWER="Замечаний нет" answer "$@"; exit 0'
mk claude '#!/bin/bash
echo "claude $*" >> '"$LOG"'
echo "claude rgcfg=${RIPGREP_CONFIG_PATH:-}" >> '"$W"'/rg-env.txt
if [ "$(cat '"$W"'/claude.mode)" = fail ]; then echo "API Error: overloaded"; exit 1; fi
# fail-opus: only Opus fails (Fable answers), for the chains with several required blocks (51)
case "$(cat '"$W"'/claude.mode)" in
  fail-opus) case "$*" in *claude-opus-5-5*) echo "API Error: overloaded"; exit 1;; esac;;
esac
echo "1. a.php:3 — суть — сценарий"; exit 0'

git -C "$W/repo" init -q; git -C "$W/repo" commit -q --allow-empty -m init
export PATH="$W/stub:$PATH" HOME="$W/home" XDG_CONFIG_HOME="$W/xdg/config" XDG_STATE_HOME="$W/xdg/state"
# revo language is ru whatever the machine locale (the checks below match Russian strings); en is scenario 50
export REVO_LANG=ru
unset CODEX_MODEL CODEX_EFFORT CODEX_FALLBACK_MODEL CODEX_LIMIT_GEMINI_MODEL CODEX_LIMIT_CLAUDE_MODEL \
  CODEX_LIMIT_CLAUDE_EFFORT AGY_MODEL AGY_FALLBACK_MODEL AGY_TIMEOUT REVO_AS
# the agy review hook is registered (an agy block does not run without it): the file straight from the repository
HOOKS_JSON="$W/home/.gemini/config/hooks.json"
mkdir -p "$(dirname "$HOOKS_JSON")"
# the path through shlex.quote, as revo hook install writes it: a checkout may live in a directory with spaces
python3 -c 'import json,shlex,sys; print(json.dumps({"agy-review": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": "python3 -I " + shlex.quote(sys.argv[1]), "timeout": 10}]}]}}))' "$ROOT/revolver/hookscripts/agy-review-hook.py" > "$HOOKS_JSON"
B="$W/home/.claude/bin"
ST="$W/xdg/state/revolver/limits.json"
LEGACY_ST="$W/home/.claude/state/codex-limit-until"
CFG="$W/xdg/config/revolver/chain.json"
# the chain of the replaced scripts: revo defaults are neutral, and the compatibility scenarios run on this chain
legacy_cfg() { mkdir -p "$(dirname "$CFG")"; cp "$ROOT/tests/chain-legacy.json" "$CFG"; }
legacy_cfg
PASS=0; FAIL=0
ok() { if eval "$2"; then PASS=$((PASS+1)); echo "ok   $1"; else FAIL=$((FAIL+1)); echo "FAIL $1"; echo "$OUT" | tail -5 | sed 's/^/     | /'; fi; }
# files are emptied rather than deleted: revo reads an empty limits.json and codex-limit-until as "no limits"
setm() { echo "$1" > "$W/codex.mode"; echo "$2" > "$W/agy.mode"; echo "$3" > "$W/claude.mode"; : > "$LOG"; : > "$W/agy.perm-done"; }
clear_state() { mkdir -p "$(dirname "$ST")"; : > "$ST"; : > "$LEGACY_ST"; }
r() { OUT=$(cd "$W/repo" && "$B/codex-review" "$@" 2>&1); RC=$?; }
rv() { OUT=$(cd "$W/repo" && "$B/revo" "$@" 2>&1); RC=$?; }
# revo trust asks y/N in a terminal: a pseudo-terminal answers (the first argument)
rvt() { local a=$1; shift; OUT=$(cd "$W/repo" && python3 "$ROOT/tests/tty_run.py" "$a" "$B/revo" "$@" 2>&1); RC=$?; }
rvo() { OUT=$(cd "$W/repo" && "$B/revo" "$@" 2>/dev/null); RC=$?; }
codex_until() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["codex"]["until"])' "$ST" 2>/dev/null; }
last() { tail -1 <<<"$OUT"; }

# --- legacy/test_review_fallback.sh ---

# 1. Codex available: one call, gpt-6.1-sol and effort max, nobody else
setm ok ok ok; clear_state; r
ok "1 exit 0, Codex review" '[ $RC -eq 0 ] && [ "$(last)" = "[codex-review: модель gpt-6.1-sol, effort max]" ]'
ok "1 one call: sol + max, no astra" '[ "$(grep -c "^codex" "$LOG")" -eq 1 ] && grep -q "gpt-6.1-sol" "$LOG" && grep -q "\"max\"" "$LOG" && ! grep -q astra "$LOG"'
ok "1 agy and claude not called" '! grep -qE "^(agy|claude)" "$LOG"'
ok "1 the model of the passed review is recorded (no longer new in pickers)" 'python3 -c "import json,sys; sys.exit(0 if json.load(open(sys.argv[1])) == {\"codex\": [\"gpt-6.1-sol\"]} else 1)" "$W/xdg/state/revolver/reviewed.json"'
python3 -c 'import sys; open(sys.argv[1], "w").write("[" * 100000)' "$W/xdg/state/revolver/reviewed.json"
setm ok ok ok; clear_state; r
ok "1 an unreadable reviewed.json does not lose the review" '[ $RC -eq 0 ] && [ "$(last)" = "[codex-review: модель gpt-6.1-sol, effort max]" ]'

# 2. Codex limit -> Gemini flash-high, Fable not called, state <= 30 min
setm limit ok ok; clear_state; r
U=$(codex_until); N=$(date +%s)
ok "2 exit 0, Gemini review" '[ $RC -eq 0 ] && [ "$(last)" = "[codex-review: Codex в лимите до $(date -r "$U" "+%d.%m %H:%M") — ревью сделал Gemini gemini-3.8-flash-high]" ]'
ok "2 codex once, agy once with flash only, no claude" '[ "$(grep -c "^codex" "$LOG")" -eq 1 ] && [ "$(grep -c "^agy" "$LOG")" -eq 1 ] && grep -q flash-high "$LOG" && ! grep -q argon "$LOG" && ! grep -q "^claude" "$LOG"'
ok "2 state at most 30 min ahead" '[ -n "$U" ] && [ "$U" -gt "$N" ] && [ "$U" -le $((N + 1800)) ]'

# 3. Codex limit, Gemini did not answer -> Fable 5.1 high, read-only
setm limit fail ok; clear_state; r HEAD
ok "3 exit 0, Fable review" '[ $RC -eq 0 ] && grep -q "Codex в лимите до .*, Gemini не ответил — ревью сделал claude-fable-5-1, effort high\]$" <<<"$(last)"'
ok "3 claude: model, effort, plan, no Edit" 'grep -q "^claude .*--model claude-fable-5-1 --effort high --permission-mode plan" "$LOG" && grep -q -- "--disallowedTools Edit Write" "$LOG"'
ok "3 target: commit HEAD" 'grep -q "^claude .*коммит HEAD" "$LOG"'

# 4. none of the three answered -> exit 1
setm limit fail fail; clear_state; r --hard
ok "4 exit 1, without REVO_FAIL_NOTE: «решение за вами»" '[ $RC -eq 1 ] && grep -q "— решение за вами$" <<<"$OUT"'
ok "4 Fable gets the adversarial prompt" 'grep -q "^claude .*Состязательное" "$LOG"'
setm limit fail fail; clear_state; OUT=$(cd "$W/repo" && REVO_FAIL_NOTE="коммит ждёт решения X" "$B/codex-review" 2>&1); RC=$?
ok "4 REVO_FAIL_NOTE sets the tail of the failure line" '[ $RC -eq 1 ] && grep -q "— коммит ждёт решения X$" <<<"$OUT"'

# 5. state in force -> Codex not called, Gemini right away; a range for --base
setm ok ok ok; clear_state; mkdir -p "$(dirname "$ST")"
echo "{\"codex\": {\"until\": $(( $(date +%s) + 600 )), \"reason\": \"t\", \"seen_at\": 0}}" > "$ST"; r --base main
ok "5 codex not called, agy with main..HEAD" '[ $RC -eq 0 ] && ! grep -q "^codex" "$LOG" && grep -q "main..HEAD" "$LOG"'

# 6. state expired -> Codex again
setm ok ok ok; echo "{\"codex\": {\"until\": $(( $(date +%s) - 10 )), \"reason\": \"t\", \"seen_at\": 0}}" > "$ST"; r
ok "6 Codex review, agy not called" '[ $RC -eq 0 ] && grep -q "модель gpt-6.1-sol" <<<"$OUT" && ! grep -q "^agy" "$LOG"'

# 7. a non-limit Codex failure -> exit 1, no replacement (Fable only on a limit)
setm fail ok ok; clear_state; r
ok "7 exit 1, agy and claude not called" '[ $RC -eq 1 ] && ! grep -qE "^(agy|claude)" "$LOG"'

# 8. agy-review on its own: the old order Argon -> Flash
setm ok fail ok
OUT=$(cd "$W/repo" && "$B/agy-review" 2>&1); RC=$?
ok "8 exit 3, two models" '[ $RC -eq 3 ] && grep -q argon "$LOG" && grep -q flash "$LOG"'

# --- new ---

# 9. the reset time from the Codex answer (in 10 min) is taken as is, not 30 min
setm limit-soon ok ok; clear_state; r
U=$(codex_until); N=$(date +%s)
ok "9 reset from the Codex answer, at most 11 min" '[ -n "$U" ] && [ "$U" -le $((N + 660)) ] && [ "$U" -gt "$N" ]'

# 10. the legacy limit file in the future -> Codex not called
setm ok ok ok; clear_state; echo $(( $(date +%s) + 600 )) > "$LEGACY_ST"; r
ok "10 the legacy state is read" '[ $RC -eq 0 ] && ! grep -q "^codex" "$LOG" && grep -q "^agy" "$LOG"'
# without the legacy_codex_limit_file key in the config the legacy file is not read
setm ok ok ok; echo $(( $(date +%s) + 600 )) > "$LEGACY_ST"
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); del d["legacy_codex_limit_file"]; json.dump(d, open(sys.argv[2], "w"))' "$ROOT/tests/chain-legacy.json" "$CFG"
r
ok "10 without the key the legacy file is not read" '[ $RC -eq 0 ] && grep -q "^codex" "$LOG" && ! grep -q "^agy" "$LOG"'
legacy_cfg; clear_state

# 11. Codex rejected the effort (not a limit) -> a clear error, exit 1, Gemini not called
setm unsupported ok ok; r
ok "11 not supported: exit 1, no replacement" '[ $RC -eq 1 ] && grep -q "not supported" <<<"$OUT" && grep -q "РЕВЬЮ CODEX НЕ ВЫПОЛНЕНО (gpt-6.1-sol)" <<<"$OUT" && ! grep -qE "^(agy|claude)" "$LOG" && [ ! -s "$ST" ]'

# 12. --hard for Codex: our own prompt without a target flag
setm ok ok ok; r --hard --base main
ok "12 hard: a prompt with the target, no --base" '[ $RC -eq 0 ] && grep -q "^codex .*Состязательное код-ревью: изменения текущей ветки против main" "$LOG" && ! grep -q -- "--base" "$LOG" && grep -q "состязательное\]$" <<<"$(last)"'

# 13. environment variables of the replaced scripts
setm limit fail ok; clear_state
OUT=$(cd "$W/repo" && CODEX_MODEL=gpt-x CODEX_EFFORT=high CODEX_LIMIT_GEMINI_MODEL=gemini-y-low CODEX_LIMIT_CLAUDE_MODEL=claude-z CODEX_LIMIT_CLAUDE_EFFORT=max "$B/codex-review" 2>&1); RC=$?
ok "13 CODEX_*/CODEX_LIMIT_* applied" '[ $RC -eq 0 ] && grep -q "^codex .*gpt-x.*\"high\"" "$LOG" && grep -q "^agy .*--model gemini-y-low" "$LOG" && grep -q "^claude .*--model claude-z --effort max" "$LOG"'
setm fail ok ok; clear_state
OUT=$(cd "$W/repo" && CODEX_FALLBACK_MODEL=gpt-fb "$B/codex-review" 2>&1); RC=$?
ok "13 CODEX_FALLBACK_MODEL: the fallback after a failure" '[ $RC -eq 1 ] && [ "$(grep -c "^codex" "$LOG")" -eq 2 ] && grep -q "gpt-fb" "$LOG" && grep -q "НЕ ВЫПОЛНЕНО (gpt-6.1-sol, gpt-fb)" <<<"$OUT"'
OUT=$(cd "$W/repo" && AGY_TIMEOUT=5s REVO_AS=agy-review "$B/revo" 2>&1)
ok "13 AGY_TIMEOUT" 'grep -q -- "--print-timeout 5s" "$LOG"'

# 14. default revo ls, off/on, up/down
rv ls
ok "14 ls: 4 blocks, astra off" '[ $RC -eq 0 ] && grep -qE "^2 +нет +astra" <<<"$OUT" && grep -qE "^3 +да +gemini +запасной +agy +gemini-3.8-flash-high +high +limit" <<<"$OUT"'
rv off 3
setm limit ok ok; clear_state; r
ok "14 off 3: on a limit Fable right away" '[ $RC -eq 0 ] && ! grep -q "^agy" "$LOG" && grep -q "Codex в лимите до .* — ревью сделал claude-fable-5-1, effort high\]$" <<<"$(last)"'
rv on 3; rv up 4
setm limit ok ok; clear_state; r
ok "14 up 4: Fable before Gemini" '[ $RC -eq 0 ] && grep -q "^claude" "$LOG" && ! grep -q "^agy" "$LOG"'
rv down 3; rv ls
ok "14 down 3: order restored" 'grep -qE "^3 +да +gemini" <<<"$OUT" && grep -qE "^4 +да +fable" <<<"$OUT"'

# 15. set with an effort check, add
rv set 3 effort=max
ok "15 set agy effort=max rejected" '[ $RC -eq 2 ] && grep -q "low/medium/high" <<<"$OUT" && ! grep -q "\"max\"" <(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))[\"chain\"][2])" "$CFG")'
rv set 1 effort=xhigh model=gpt-6.2
setm ok ok ok; clear_state; r
ok "15 set 1 effort=xhigh model=gpt-6.2" '[ $RC -eq 0 ] && grep -q "^codex .*gpt-6.2.*\"xhigh\"" "$LOG" && [ "$(last)" = "[codex-review: модель gpt-6.2, effort xhigh]" ]'
rv set 9 effort=high
ok "15 set on a missing block: exit 2" '[ $RC -eq 2 ]'
rv add claude claude-opus-5-5 high; rv ls
ok "15 add: at the end, off" 'grep -qE "^5 +нет +claude +запасной +claude +claude-opus-5-5 +high +any_fail" <<<"$OUT"'
rv add claude claude-opus-5-5 turbo
ok "15 add with a bad effort: exit 2" '[ $RC -eq 2 ]'
legacy_cfg

# 16. layers: .revolver.json in the repository replaces the chain, the environment goes on top
printf '%s\n' '{"chain": [{"id": "only", "engine": "claude", "model": "claude-a", "effort": "low", "on": true, "takes_over": "-"}]}' > "$W/repo/.revolver.json"
# without revo trust the repository file is not applied
setm ok ok ok; r
ok "16 an untrusted .revolver.json is not applied, stderr says so" '[ $RC -eq 0 ] && grep -q "^codex" "$LOG" && ! grep -q "^claude" "$LOG" && grep -q "revolver.json не доверен" <<<"$OUT"'
rv trust
ok "16 revo trust without a terminal: refused, nothing trusted" '[ $RC -eq 2 ] && grep -q "только в терминале" <<<"$OUT"'
rvt n trust
ok "16 revo trust answered n: exit 1, the whole file shown (no trusted copy yet)" '[ $RC -eq 1 ] && grep -q "не доверено" <<<"$OUT" && grep -q "копии нет" <<<"$OUT" && grep -q "^+ .*claude-a" <<<"$OUT"'
setm ok ok ok; r
ok "16 after n the file is still not applied" '[ $RC -eq 0 ] && grep -q "^codex" "$LOG"'
rvt y trust
ok "16 revo trust shows the file's chain" '[ $RC -eq 0 ] && grep -q "доверено: .*/.revolver.json" <<<"$OUT" && grep -q "1. only: claude claude-a effort low" <<<"$OUT"'
rv trust
ok "16 trusting an unchanged trusted file needs no terminal" '[ $RC -eq 0 ] && grep -q "уже доверен" <<<"$OUT"'
setm ok ok ok; r
ok "16 chain from .revolver.json" '[ $RC -eq 0 ] && ! grep -q "^codex" "$LOG" && grep -q "^claude .*--model claude-a --effort low" "$LOG"'
ok "16 the repository chain shows in the last line" 'grep -q "; цепочка из .revolver.json репозитория\]$" <<<"$(last)"'
# editing the file drops trust
printf '%s\n' '{"chain": [{"id": "only", "engine": "claude", "model": "claude-z", "effort": "low", "on": true, "takes_over": "-"}]}' > "$W/repo/.revolver.json"
setm ok ok ok; r
ok "16 editing the file drops trust" '[ $RC -eq 0 ] && grep -q "^codex" "$LOG" && ! grep -q "claude-z" "$LOG"'
rvt n trust
ok "16 trust after an edit shows the diff against the trusted copy" '[ $RC -eq 1 ] && grep -q "^-.*claude-a" <<<"$OUT" && grep -q "^+.*claude-z" <<<"$OUT"'
printf '%s\n' '{"chain": [{"id": "x", "engine": "codex", "model": "m\" sandbox_mode=\"danger", "effort": "high"}]}' > "$W/repo/.revolver.json"
rv trust
ok "16 trust of a bad file (model name with special characters): exit 2" '[ $RC -eq 2 ] && grep -q "имя модели" <<<"$OUT"'
setm ok ok ok; r
ok "16 a bad untrusted file is not applied: its model never reaches codex" '[ $RC -eq 0 ] && ! grep -q "sandbox_mode" "$LOG"'
printf '%s\n' '{"chain": [{"id": "only", "engine": "claude", "model": "claude-a", "effort": "low", "on": true, "takes_over": "-"}]}' > "$W/repo/.revolver.json"
rv trust
OUT=$(cd "$W/repo" && CODEX_LIMIT_CLAUDE_MODEL=claude-b "$B/codex-review" 2>&1)
ok "16 environment over .revolver.json" 'grep -q "^claude .*--model claude-b" "$LOG"'
rv untrust; setm ok ok ok; r
ok "16 untrust: the file is not applied again" '[ $RC -eq 0 ] && grep -q "^codex" "$LOG"'
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); d["limit_max_wait_min"]=5; json.dump(d, open(sys.argv[2], "w"))' "$ROOT/tests/chain-legacy.json" "$CFG"
setm limit ok ok; clear_state; echo '{}' > "$W/repo/.revolver.json"; r
U=$(codex_until); N=$(date +%s)
ok "16 global limit_max_wait_min=5" '[ -n "$U" ] && [ "$U" -le $((N + 300)) ]'
printf '%s\n' '{"chain": [{"id": "x", "engine": "nope", "model": "m", "effort": "high"}]}' > "$CFG"
r
ok "16 bad config: exit 2" '[ $RC -eq 2 ] && grep -q "nope" <<<"$OUT"'
legacy_cfg; clear_state

# 17. dry: nothing is run
setm ok ok ok; rv dry --hard HEAD
ok "17 dry: three enabled blocks, nobody called" '[ $RC -eq 0 ] && [ ! -s "$LOG" ] && grep -q "^1. sol: codex gpt-6.1-sol effort max — первым" <<<"$OUT" && grep -q "^3. fable: .* — если до него был лимит" <<<"$OUT" && grep -q "состязательного режима нет" <<<"$OUT"'

# 18. --json
setm limit fail ok; clear_state; rvo --json
ok "18 json: Fable, findings, failures on the way" '[ $RC -eq 0 ] && python3 -c "
import json,sys; d=json.loads(sys.stdin.read())
assert d[\"reviewer\"][\"id\"]==\"fable\" and d[\"verdict\"]==\"issues\" and len(d[\"issues\"])==1, d
assert [a[\"outcome\"] for a in d[\"attempts\"]]==[\"limit\",\"fail\",\"ok\"], d[\"attempts\"]
" <<<"$OUT"'
setm fail ok ok; clear_state; rvo --json
ok "18 json on failure: ok=false, exit 1" '[ $RC -eq 1 ] && python3 -c "
import json,sys; d=json.loads(sys.stdin.read()); assert d[\"ok\"] is False and d[\"exit\"]==1 and d[\"reviewer\"] is None
" <<<"$OUT"'

# 19. status / reset
setm limit ok ok; clear_state; r; rv status
ok "19 status shows the codex limit" 'grep -q "^codex: в лимите до" <<<"$OUT"'
rv reset codex; rv status
ok "19 reset codex removes the limit" 'grep -q "действующих лимитов нет" <<<"$OUT"'

# 20. agy-review: an answer without format is not a review; a permission refusal gets one retry; AGY_REVIEW=1
setm ok noformat ok; OUT=$(cd "$W/repo" && "$B/agy-review" 2>&1); RC=$?
ok "20 no format: exit 3" '[ $RC -eq 3 ]'
setm ok perm ok; OUT=$(cd "$W/repo" && "$B/agy-review" HEAD 2>&1); RC=$?
ok "20 permission: a retry with the same model" '[ $RC -eq 0 ] && [ "$(grep -c "argon" "$LOG")" -eq 2 ] && [ "$(last)" = "[agy-review: модель gemini-4-argon-high]" ]'
setm ok noenv ok; OUT=$(cd "$W/repo" && "$B/agy-review" 2>&1); RC=$?
ok "20 AGY_REVIEW=1 for the hook" '[ $RC -eq 0 ]'
setm ok fail ok; OUT=$(cd "$W/repo" && AGY_FALLBACK_MODEL=gemini-4-argon-high "$B/agy-review" 2>&1); RC=$?
ok "20 fallback equal to primary: one run" '[ $RC -eq 3 ] && [ "$(grep -c "^agy" "$LOG")" -eq 1 ]'

# 21. agy-review: documents only means Flash first; the fallback
printf 'x\n' > "$W/repo/README.md"; git -C "$W/repo" add README.md; git -C "$W/repo" commit -q -m doc
setm ok ok ok; OUT=$(cd "$W/repo" && "$B/agy-review" HEAD 2>&1); RC=$?
ok "21 documents: Flash first" '[ $RC -eq 0 ] && [ "$(last)" = "[agy-review: модель gemini-3.8-flash-high]" ]'
printf 'x\n' > "$W/repo/a.php"; git -C "$W/repo" add a.php; git -C "$W/repo" commit -q -m code
setm ok fail ok; OUT=$(cd "$W/repo" && "$B/agy-review" HEAD~2..HEAD 2>&1); RC=$?
ok "21 a range with code: Argon, then Flash" '[ $RC -eq 3 ] && head -1 "$LOG" | grep -q argon && grep -q "диапазона коммитов HEAD~2..HEAD" "$LOG"'

# 22. running outside a git repository and bad arguments: exit 2
OUT=$(cd "$W" && "$B/codex-review" 2>&1); RC=$?
ok "22 not a git repository: exit 2" '[ $RC -eq 2 ] && grep -q "не git-репозиторий" <<<"$OUT"'
r a b c
ok "22 extra arguments: exit 2" '[ $RC -eq 2 ]'

# 23. concurrent state writes from many processes
OUT=$(python3 "$ROOT/tests/concurrent_state.py" "$ROOT" 2>&1); RC=$?
ok "23 concurrent writes to limits.json" '[ $RC -eq 0 ]'

# 24. the Codex log path as before, also with $TMPDIR ending in a slash (always so on macOS): "…/T//codex-review-…"
mkdir -p "$W/tmp"; setm ok ok ok; clear_state
OUT=$(cd "$W/repo" && TMPDIR="$W/tmp/" "$B/codex-review" 2>&1); RC=$?
ok "24 Codex log: \${TMPDIR}/codex-review-<pid>-<model>.log" '[ $RC -eq 0 ] && grep -qE "полный ход ревью: $W/tmp//codex-review-[0-9]+-gpt-6.1-sol\.log\)" <<<"$OUT"'

# 25–31. a limit is recorded but the provider may have lifted it early: one quiet server probe before skipping
# Codex (codex app-server, account/rateLimits/read). Manual limit resets are never requested.
probe() { echo "$1" > "$W/probe.mode"; : > "$W/probe.log"; }
N=$(( $(date +%s) + 600 ))
setm ok ok ok; clear_state; probe allowed
printf '{"codex": {"until": %s, "reason": "t", "seen_at": %s}}' "$N" "$N" > "$ST"; r
ok "25 limit recorded, server: lifted, Codex reviews" '[ $RC -eq 0 ] && [ "$(last)" = "[codex-review: модель gpt-6.1-sol, effort max]" ] && grep -q "^codex review" "$LOG" && ! grep -q "^agy" "$LOG"'
ok "25 our record removed; one probe, no manual reset" '[ -z "$(codex_until)" ] && [ "$(grep -c "^codex app-server" "$W/probe.log")" -eq 1 ] && grep -q "rateLimits/read" "$W/probe.log" && ! grep -qi "ResetCredit" "$W/probe.log"'

setm ok ok ok; clear_state; probe denied; echo "$N" > "$LEGACY_ST"; r
ok "26 server: limited, Codex skipped, Gemini reviews" '[ $RC -eq 0 ] && ! grep -q "^codex review" "$LOG" && grep -q "^agy" "$LOG" && last | grep -q "Codex в лимите до .* — ревью сделал Gemini"'

for m in null fail; do
  setm ok ok ok; clear_state; probe "$m"; echo "$N" > "$LEGACY_ST"; r
  ok "27 probe: $m, unknown, Codex skipped" '[ $RC -eq 0 ] && ! grep -q "^codex review" "$LOG" && grep -q "^agy" "$LOG"'
done

setm ok ok ok; clear_state; probe hang; echo "$N" > "$LEGACY_ST"; T0=$(date +%s); r; T1=$(date +%s)
ok "28 probe hung: Codex skipped after 10 s" '[ $RC -eq 0 ] && ! grep -q "^codex review" "$LOG" && [ $((T1 - T0)) -le 15 ]'

setm ok ok ok; clear_state; probe allowed; r
ok "29 no limit recorded: no probe" '[ $RC -eq 0 ] && [ ! -s "$W/probe.log" ]'

setm limit ok ok; clear_state; probe allowed; echo "$N" > "$LEGACY_ST"; r
ok "30 server: lifted, but the call hit the limit: Gemini next, limit recorded" '[ $RC -eq 0 ] && grep -q "^codex review" "$LOG" && grep -q "^agy" "$LOG" && [ -n "$(codex_until)" ]'

# the limit is in the legacy file (revo leaves it alone): the server's answer holds for the whole run, the Codex
# fallback is called too
setm fail ok ok; clear_state; probe allowed; echo "$N" > "$LEGACY_ST"
OUT=$(cd "$W/repo" && CODEX_FALLBACK_MODEL=gpt-6-astra "$B/codex-review" 2>&1); RC=$?
ok "31 server: lifted: both the main and the fallback Codex are called, one probe" '[ $RC -eq 1 ] && [ "$(grep -c "^codex review" "$LOG")" -eq 2 ] && [ "$(grep -c "^codex app-server" "$W/probe.log")" -eq 1 ]'

# 32–33. races with another session: a fresh limit written during the probe or between blocks holds
setm ok ok ok; clear_state; probe race
printf '{"codex": {"until": %s, "reason": "t", "seen_at": %s}}' "$N" "$N" > "$ST"; r
ok "32 a fresh limit written during the probe stays, Codex skipped" '[ $RC -eq 0 ] && ! grep -q "^codex review" "$LOG" && grep -q "^agy" "$LOG" && [ "$(codex_until)" -gt "$N" ]'

setm failrace ok ok; clear_state; probe allowed; echo "$N" > "$LEGACY_ST"
OUT=$(cd "$W/repo" && CODEX_FALLBACK_MODEL=gpt-6-astra "$B/codex-review" 2>&1); RC=$?
ok "33 a fresh limit written between blocks: the fallback Codex skipped" '[ "$(grep -c "^codex review" "$LOG")" -eq 1 ] && [ "$(grep -c "^codex app-server" "$W/probe.log")" -eq 1 ] && [ -n "$(codex_until)" ]'

# 34. the limit expired while the probe hung (10 s timeout): the deadline is re-read, Codex is called
setm ok ok ok; clear_state; probe hang; echo $(( $(date +%s) + 3 )) > "$LEGACY_ST"; r
ok "34 the limit expired during the probe: Codex reviews" '[ $RC -eq 0 ] && grep -q "^codex review" "$LOG" && ! grep -q "^agy" "$LOG"'
probe ""; clear_state

# 35. the Claude reviewer is limited by the hook: no Grep, rg / git grep through Bash, the hook gets the repository
# root, also when started from a subdirectory
mkdir -p "$W/repo/sub"; RR=$(cd "$W/repo" && pwd -P)
setm limit fail ok; clear_state
OUT=$(cd "$W/repo/sub" && "$B/codex-review" HEAD 2>&1); RC=$?
ok "35 claude: allowlist without Grep, with rg and git grep" '[ $RC -eq 0 ] && grep -q -- "--allowedTools Read Glob Bash(git diff:\*) Bash(git show:\*) Bash(git log:\*) Bash(git status:\*) Bash(git blame:\*) Bash(git grep:\*) Bash(rg:\*) --disallowedTools" "$LOG"'
ok "35 claude: --settings with the hook and the repository root" 'grep -q -- "--settings {\"disableAllHooks\": false, \"hooks\": {\"PreToolUse\": \[{\"matcher\": \"\*\".*hookscripts/claude-review-hook.py $RR || exit 2\"" "$LOG"'
ok "35 claude: the reviewed repository's settings are not loaded" 'grep -q -- "--setting-sources user --settings" "$LOG"'
clear_state

# 36. Codex with the "read only the root" permission profile and git without ~/.gitconfig
setm ok ok ok; clear_state; r
ok "36 codex: permission profile: root denied, repository readable, no network" '[ $RC -eq 0 ] && grep -q "^codex review .*-c default_permissions=\"revo-review\" -c permissions={revo-review={filesystem={\":root\"=\"deny\", \":minimal\"=\"read\", \":workspace_roots\"={\".\"=\"read\", .*network={enabled=false}}} --uncommitted$" "$LOG"'
ok "36 codex: secrets in the repository masked" 'grep -q "\"\*\*/.env\"=\"deny\".*\"\*\*/\*.pem\"=\"deny\".*\"\*\*/id_rsa\*\"=\"deny\"" "$LOG"'
ok "36 codex: the profile does not open the whole \$HOME" '! grep -q "\"$HOME\"=\"read\"" "$LOG"'
ok "36 codex: git without global and system config" 'grep -qx "GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1" "$W/codex-gitvars.txt"'

# 37. Codex from the repository root, also when started from a subdirectory (otherwise the profile opens only the
# subdirectory); the user's core.excludesFile is appended after GIT_CONFIG_* already set
printf '[core]\n\texcludesFile = ~/gi.txt\n' > "$W/home/.gitconfig"
setm ok ok ok; clear_state
OUT=$(cd "$W/repo/sub" && GIT_CONFIG_PARAMETERS="'safe.directory'='*'" "$B/codex-review" 2>&1); RC=$?
ok "37 codex: runs from the root even when called from a subdirectory" '[ $RC -eq 0 ] && grep -qx "cwd=$RR" "$W/codex-gitvars.txt"'
# not GIT_CONFIG_COUNT/KEY_n: Codex strips variables with KEY in the name, and git fails with "missing config key"
ok "37 codex: excludesFile in GIT_CONFIG_PARAMETERS after earlier ones, git reads it" 'grep -qx "params='"'"'safe.directory'"'"'='"'"'\*'"'"' '"'"'core.excludesFile'"'"'='"'"'$W/home/gi.txt'"'"'" "$W/codex-gitvars.txt" && grep -qx "excl=$W/home/gi.txt" "$W/codex-gitvars.txt" && ! grep -q "KEY" "$W/codex-gitvars.txt"'
# the repository's own core.excludesFile beats the global one: it is the one passed on
git -C "$W/repo" config core.excludesFile '~/local-ignore.txt'
setm ok ok ok; clear_state; r
ok "37 codex: the effective (repository) excludesFile is passed, not the global one" 'grep -qx "excl=$W/home/local-ignore.txt" "$W/codex-gitvars.txt"'
git -C "$W/repo" config --unset core.excludesFile
: > "$W/home/.gitconfig"

# 38. a codex binary right in $HOME: only the file itself goes into the profile, not the whole $HOME
cp "$W/stub/codex" "$W/home/codex"; HR=$(cd "$W/home" && pwd -P)
setm ok ok ok; clear_state
OUT=$(cd "$W/repo" && PATH="$W/home:$PATH" "$B/codex-review" 2>&1); RC=$?
ok "38 codex in \$HOME: the file is opened, not the directory" '[ $RC -eq 0 ] && grep -q "\"$HR/codex\"=\"read\"" "$LOG" && ! grep -q "\"$HR\"=\"read\"" "$LOG" && ! grep -q "\"$W/home\"=\"read\"" "$LOG"'

# 40. reset "try again at Oct 23rd, 2026 12:21 AM"; a "try again at" from code that was read is not taken
setm limit-dated ok ok; clear_state; T0=$(date +%s); r
ok "40 dated limit: reset in about 10 min, not 11:59 PM from the code" '[ $RC -eq 0 ] && U=$(codex_until) && [ "$U" -ge $((T0 + 540)) ] && [ "$U" -le $((T0 + 600)) ]'

# 39. the agy and claude reviewers run without RIPGREP_CONFIG_PATH (an rg config with --hidden would bypass the hook)
setm limit fail ok; clear_state; : > "$W/rg-env.txt"
OUT=$(cd "$W/repo" && RIPGREP_CONFIG_PATH=/x/rgrc "$B/codex-review" HEAD 2>&1); RC=$?
ok "39 agy and claude run without RIPGREP_CONFIG_PATH" '[ $RC -eq 0 ] && [ "$(grep -c "^agy rgcfg=$" "$W/rg-env.txt")" -ge 1 ] && [ "$(grep -c "^claude rgcfg=$" "$W/rg-env.txt")" -eq 1 ] && ! grep -q "rgrc" "$W/rg-env.txt"'
clear_state

# 41. DEVELOPER_DIR=$HOME or its ancestor: xcode-select -p returns that directory, and it stays out of the profile
for DD in "$W/home" "$W"; do
  setm ok ok ok; clear_state
  OUT=$(cd "$W/repo" && DEVELOPER_DIR="$DD" "$B/codex-review" 2>&1); RC=$?
  DR=$(cd "$DD" && pwd -P)
  ok "41 DEVELOPER_DIR=$DD does not open \$HOME" '[ $RC -eq 0 ] && ! grep -q "\"$DR\"=\"read\"" "$LOG" && ! grep -q "\"$DD\"=\"read\"" "$LOG"'
done

# 42. a relative core.excludesFile resolves from the repository root, also when started from a subdirectory
echo "*.log" > "$W/repo/ign-rel.txt"; git -C "$W/repo" config core.excludesFile ign-rel.txt
setm ok ok ok; clear_state
OUT=$(cd "$W/repo/sub" && "$B/codex-review" 2>&1); RC=$?
ok "42 relative excludesFile from a subdirectory: the file at the root is opened" '[ $RC -eq 0 ] && grep -q "\"$RR/ign-rel.txt\"=\"read\"" "$LOG" && grep -qx "excl=ign-rel.txt" "$W/codex-gitvars.txt"'
git -C "$W/repo" config --unset core.excludesFile

# 43. the reset date has passed (time zone mismatch): the limit lasts max_wait rather than "already expired"
setm limit-dated-past ok ok; clear_state; T0=$(date +%s); r
ok "43 a past reset date: a 30 min limit" '[ $RC -eq 0 ] && U=$(codex_until) && [ "$U" -ge $((T0 + 1795)) ] && [ "$U" -le $((T0 + 1810)) ]'
clear_state

# 44. "model is at capacity" is a failure, not a limit, even with "usage limit" in code that was read: exit 1,
# no replacement
setm capacity ok ok; clear_state; r
ok "44 server overload: exit 1, no limit recorded, Gemini not called" '[ $RC -eq 1 ] && grep -q "РЕВЬЮ CODEX НЕ ВЫПОЛНЕНО (gpt-6.1-sol)" <<<"$OUT" && ! grep -qE "^(agy|claude)" "$LOG" && [ ! -s "$ST" ]'
clear_state

# 45. the limit reason comes only from our template (model and reset time), never from CLI output
setm limit-noisy ok ok; clear_state; r
ok "45 reason in limits.json: the template, no Codex output" '[ $RC -eq 0 ] && [ "$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))[\"codex\"][\"reason\"])" "$ST")" = "gpt-6.1-sol: сброс 11:59 PM" ] && ! grep -q "leak\|ssh" "$ST"'
rvo status --json
ok "45 status --json and ls --json: no Codex output" '[ $RC -eq 0 ] && grep -q "\"reason\": \"gpt-6.1-sol: сброс 11:59 PM\"" <<<"$OUT" && ! grep -q "leak\|ssh" <<<"$OUT" && rvo ls --json && ! grep -q "leak\|ssh" <<<"$OUT"'
clear_state

# 46. revo on its own: a neutral failure text
setm fail ok ok; clear_state; rv
ok "46 revo: «решение за вами», no wrapper text" '[ $RC -eq 1 ] && grep -q "РЕВЬЮ CODEX НЕ ВЫПОЛНЕНО (gpt-6.1-sol) — решение за вами" <<<"$OUT" && ! grep -q "ждёт решения" <<<"$OUT"'
rv help
ok "46 revo help without the wrapper text" '! grep -q "ждёт решения" <<<"$OUT"'
clear_state

# 47. the agy review hook is missing or stale: Gemini does not run, the chain goes on
cp "$HOOKS_JSON" "$W/hooks.json.keep"
echo '{}' > "$HOOKS_JSON"
setm limit ok ok; clear_state; r
ok "47 no hook: on a Codex limit agy not called, Fable reviews" '[ $RC -eq 0 ] && ! grep -q "^agy" "$LOG" && grep -q "хука ревью нет" <<<"$OUT" && grep -q "Gemini не ответил — ревью сделал claude-fable-5-1" <<<"$(last)"'
setm ok ok ok; OUT=$(cd "$W/repo" && "$B/agy-review" 2>&1); RC=$?
ok "47 no hook: agy-review exits 3, agy not called" '[ $RC -eq 3 ] && ! grep -q "^agy" "$LOG"'
cp "$ROOT/revolver/hookscripts/agy-review-hook.py" "$W/old-hook/agy-review-hook.py" 2>/dev/null || { mkdir -p "$W/old-hook"; cp "$ROOT/revolver/hookscripts/agy-review-hook.py" "$W/old-hook/"; }
echo "# правка" >> "$W/old-hook/agy-review-hook.py"
printf '{"old": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": "python3 -I %s"}]}]}}\n' "$W/old-hook/agy-review-hook.py" > "$HOOKS_JSON"
setm ok ok ok; OUT=$(cd "$W/repo" && "$B/agy-review" 2>&1); RC=$?
ok "47 a stale hook copy (other sha): agy not called" '[ $RC -eq 3 ] && ! grep -q "^agy" "$LOG" && grep -q "не совпадает" <<<"$OUT"'
cp "$W/hooks.json.keep" "$HOOKS_JSON"
setm ok ok ok; OUT=$(cd "$W/repo" && "$B/agy-review" 2>&1); RC=$?
ok "47 hook in place: agy called again" '[ $RC -eq 0 ] && grep -q "^agy" "$LOG"'

# 48. .revolver.json as a symlink is neither applied nor trusted, even when its target is trusted
mkdir -p "$W/other"; git -C "$W/other" init -q
printf '%s\n' '{"chain": [{"id": "only", "engine": "claude", "model": "claude-a", "effort": "low", "on": true, "takes_over": "-"}]}' > "$W/other/.revolver.json"
(cd "$W/other" && python3 "$ROOT/tests/tty_run.py" y "$B/revo" trust >/dev/null)
ln -sf "$W/other/.revolver.json" "$W/repo/.revolver.json"
setm ok ok ok; clear_state; r
ok "48 a symlink to a trusted file of another repository: not applied" '[ $RC -eq 0 ] && grep -q "^codex" "$LOG" && ! grep -q "^claude" "$LOG"'
rv trust
ok "48 revo trust on a symlink: refused" '[ $RC -eq 2 ] && grep -q "симлинк" <<<"$OUT"'
# the symlink is replaced by a regular file with mv (writing with ">" would go to the symlink target)
printf '{"chain": [{"id": "x\\u001b[2Jy", "engine": "claude", "model": "m", "effort": "low"}]}\n' > "$W/bad-id.json"
mv "$W/bad-id.json" "$W/repo/.revolver.json"
rv trust
ok "48 an id with control characters: refused" '[ $RC -eq 2 ] && grep -q "id" <<<"$OUT" && [ ! -L "$W/repo/.revolver.json" ]'
echo '{}' > "$W/repo/.revolver.json"
clear_state

# 49. neutral defaults (model default): the last line names the engine
# the built-in defaults with the agy block switched on (it is off there: an explicit choice)
AGY_ON='{"chain": [{"id": "codex", "engine": "codex", "model": "default", "effort": "high", "on": true, "takes_over": "-"}, {"id": "claude", "engine": "claude", "model": "default", "effort": "high", "on": true, "takes_over": "any_fail"}, {"id": "agy", "engine": "agy", "model": "default", "effort": "high", "on": true, "takes_over": "any_fail"}]}'
echo '{}' > "$CFG"
setm ok ok ok; rv
ok "49 default: Codex review, «Codex default» in the line, no -c model" '[ $RC -eq 0 ] && [ "$(last)" = "[revo: модель Codex default, effort high]" ] && ! grep -q "model=" "$LOG"'
setm fail ok ok; rv
ok "49 default: Codex failed, «Claude default» in the line" '[ $RC -eq 0 ] && [ "$(last)" = "[revo: модель Claude default — запасная, Codex default недоступна; effort high]" ] && grep -q "^claude" "$LOG" && ! grep -q -- "--model" <(grep "^claude" "$LOG")'
setm limit ok fail; clear_state; rv
ok "49 default: agy is off in the defaults, not called" '[ $RC -eq 1 ] && ! grep -q "^agy" "$LOG"'
echo "$AGY_ON" > "$CFG"
setm limit ok fail; clear_state; rv
ok "49 default: Gemini review without effort (agy does not get one)" '[ $RC -eq 0 ] && grep -q "ревью сделал Gemini default\]$" <<<"$(last)"'
legacy_cfg; clear_state

# 50. language: en gives English strings and prompts; the wrappers are always ru; the order of sources
echo '{}' > "$CFG"
ren() { OUT=$(cd "$W/repo" && REVO_LANG=en "$B/revo" "$@" 2>&1); RC=$?; }
setm ok ok ok; clear_state; ren
ok "50 en: the last line in English" '[ $RC -eq 0 ] && [ "$(last)" = "[revo: model Codex default, effort high]" ]'
setm fail ok ok; clear_state; ren
ok "50 en: Claude gets the English prompt, format «No issues found»" '[ $RC -eq 0 ] && [ "$(last)" = "[revo: model Claude default — fallback, Codex default unavailable; effort high]" ] && grep -q "^claude -p Review the code: uncommitted working-tree changes" "$LOG" && grep -q "No issues found" "$LOG" && ! grep -q "по-русски" "$LOG"'
echo "$AGY_ON" > "$CFG"
setm limit ok fail; clear_state; ren
ok "50 en: Gemini gets the English prompt; «Замечаний нет» is a review too" '[ $RC -eq 0 ] && grep -q "Codex limited until .*, Claude did not answer — reviewed by Gemini default\]$" <<<"$(last)" && grep -q "^agy -p Review the uncommitted working-tree changes" "$LOG" && grep -q "Answer in English" "$LOG"'
setm fail fail fail; clear_state; ren --hard
ok "50 en: all failed, in English, «your call»; Codex --hard gets the English prompt" '[ $RC -eq 1 ] && grep -q "REVIEW FAILED" <<<"$OUT" && grep -q "your call" <<<"$OUT" && grep -q "^codex review .*Adversarial code review" "$LOG"'
setm fail ok ok; clear_state; OUT=$(cd "$W/repo" && REVO_LANG=en "$B/codex-review" 2>&1); RC=$?
ok "50 the codex-review wrapper speaks Russian even with REVO_LANG=en" '[ $RC -eq 0 ] && [ "$(last)" = "[codex-review: модель Claude default — запасная, Codex default недоступна; effort high]" ] && grep -q "по-русски" "$LOG"'
echo '{"lang": "en"}' > "$CFG"
OUT=$(cd "$W/repo" && env -u REVO_LANG LANG=ru_RU.UTF-8 "$B/revo" ls 2>&1)
ok "50 lang in chain.json beats LANG" 'grep -q "^# *on *id" <<<"$OUT"'
OUT=$(cd "$W/repo" && REVO_LANG=ru "$B/revo" ls 2>&1)
ok "50 REVO_LANG beats lang in chain.json" 'grep -q "^№ *вкл" <<<"$OUT"'
printf '\xef\xbb\xbf{"lang": "ru"}\n' > "$CFG"
OUT=$(cd "$W/repo" && env -u REVO_LANG LANG=en_US.UTF-8 "$B/revo" ls 2>&1)
ok "50 chain.json with a BOM: lang ru is still taken" 'grep -q "^№ *вкл" <<<"$OUT"'
echo '{}' > "$CFG"
OUT=$(cd "$W/repo" && env -u REVO_LANG -u LC_ALL -u LC_MESSAGES LANG=ru_RU.UTF-8 "$B/revo" ls 2>&1)
ok "50 without REVO_LANG and lang: by LANG (ru_RU gives ru)" 'grep -q "^№ *вкл" <<<"$OUT"'
OUT=$(cd "$W/repo" && env -u REVO_LANG -u LC_ALL -u LC_MESSAGES -u LANG "$B/revo" ls 2>&1)
ok "50 nothing set: en" 'grep -q "^# *on *id" <<<"$OUT"'
legacy_cfg; clear_state

# 51. required and fallback blocks: the README example chain
roles_cfg() {
  cat > "$CFG" <<EOF
{"chain": [
  {"id": "sol", "engine": "codex", "model": "gpt-6.1-sol", "effort": "max", "role": "required", "takes_over": "-"},
  {"id": "gemini", "engine": "agy", "model": "gemini-3.8-flash", "effort": "high", "role": "fallback", "takes_over": "limit"},
  {"id": "fable", "engine": "claude", "model": "claude-fable-5-1", "effort": "high", "role": "fallback", "takes_over": "any_fail"},
  {"id": "opus", "engine": "claude", "model": "claude-opus-5-5", "effort": "high", "role": "required", "takes_over": "-"}
], "missing_review": "${1:-ask}"}
EOF
}
roles_cfg
setm ok ok ok; clear_state; rv
ok "51 all answer: two reviews, exit 0, no fallback called" '[ $RC -eq 0 ] && [ "$(last)" = "[revo: модель gpt-6.1-sol, effort max; модель claude-opus-5-5, effort high]" ] && ! grep -q "^agy" "$LOG" && [ "$(grep -c "^claude" "$LOG")" -eq 1 ] && grep -q "— ревью Codex gpt-6.1-sol, effort max —" <<<"$OUT" && grep -q "— ревью claude-opus-5-5, effort high —" <<<"$OUT"'
setm limit ok ok; clear_state; rv
ok "51 Codex limit: Gemini reviews for it, Opus as usual" '[ $RC -eq 0 ] && grep -q "^\[revo: Codex в лимите до .* — ревью сделал Gemini gemini-3.8-flash-high; модель claude-opus-5-5, effort high\]$" <<<"$(last)" && [ "$(grep -c "^claude" "$LOG")" -eq 1 ]'
setm limit fail ok; clear_state; rv
ok "51 Codex limit, Gemini did not answer: Fable covers Codex" '[ $RC -eq 0 ] && grep -q "Codex в лимите до .*, Gemini не ответил — ревью сделал claude-fable-5-1, effort high; модель claude-opus-5-5" <<<"$(last)" && [ "$(grep -c "^claude" "$LOG")" -eq 2 ]'
setm fail ok ok; clear_state; rv
ok "51 Codex fails without a limit: Gemini (limit) skipped, Fable (any_fail) covers" '[ $RC -eq 0 ] && ! grep -q "^agy" "$LOG" && grep -q "модель claude-fable-5-1 — запасная, gpt-6.1-sol недоступна" <<<"$(last)"'
setm ok ok fail-opus; clear_state; rv
ok "51 Opus fails: nobody below it, Fable above is not called, exit 3, the commit waits" '[ $RC -eq 3 ] && [ "$(grep -c "^claude" "$LOG")" -eq 1 ] && grep -q "^\[revo: модель gpt-6.1-sol, effort max; РЕВЬЮ CLAUDE НЕ ВЫПОЛНЕНО (claude-opus-5-5) — решение за вами\]$" <<<"$(last)" && grep -q "^revo: ревью неполное: РЕВЬЮ CLAUDE НЕ ВЫПОЛНЕНО (claude-opus-5-5) — решение за вами$" <<<"$OUT"'
roles_cfg note
setm ok ok fail-opus; clear_state; rv
ok "51 missing_review note: commit with a note, still exit 3" '[ $RC -eq 3 ] && grep -q "— коммит с примечанием об этом\]$" <<<"$(last)"'
setm limit fail fail; clear_state; rv
ok "51 nobody answers: exit 1, waits even with note" '[ $RC -eq 1 ] && grep -q "— решение за вами$" <<<"$OUT" && ! grep -q "примечанием" <<<"$OUT"'
roles_cfg
setm ok ok fail-opus; clear_state; rvo --json
ok "51 --json: status partial, missing, one entry per required block" '[ $RC -eq 3 ] && python3 -c "import json,sys; d=json.loads(sys.argv[1]); assert d[\"schema\"]==2 and d[\"status\"]==\"partial\" and d[\"ok\"] is False and d[\"exit\"]==3 and d[\"missing\"]==[\"opus\"] and d[\"missing_review\"]==\"ask\" and [(r[\"required\"], r[\"ok\"]) for r in d[\"reviews\"]]==[(\"sol\", True), (\"opus\", False)] and d[\"reviewer\"][\"id\"]==\"sol\"" "$OUT"'
rv dry
ok "51 dry: required and fallback named" '[ $RC -eq 0 ] && grep -q "^1\. sol: .* — обязательный" <<<"$OUT" && grep -q "^2\. gemini: .* — запасной: за обязательного выше, если у него был лимит" <<<"$OUT" && grep -q "^4\. opus: .* — обязательный" <<<"$OUT"'
# parallel: two slow required blocks take about one delay, not two
cat > "$CFG" <<EOF
{"chain": [
  {"id": "sol", "engine": "codex", "model": "gpt-6.1-sol", "effort": "max", "role": "required", "takes_over": "-"},
  {"id": "gem", "engine": "agy", "model": "gemini-3.8-flash", "effort": "high", "role": "required", "takes_over": "-"},
  {"id": "gem2", "engine": "agy", "model": "gemini-3.8-flash", "effort": "high", "role": "fallback", "takes_over": "limit"},
  {"id": "fable", "engine": "claude", "model": "claude-fable-5-1", "effort": "high", "role": "fallback", "takes_over": "limit"}
]}
EOF
setm slow slow ok; clear_state; T0=$(date +%s); rv; T1=$(date +%s)
ok "51 two required blocks run in parallel (2 s each, under 4 s together)" '[ $RC -eq 0 ] && [ $((T1 - T0)) -lt 4 ] && grep -q "^codex" "$LOG" && [ "$(grep -c "^agy" "$LOG")" -eq 1 ]'
setm limit ok ok; clear_state; rv
ok "51 a fallback with the model of a required block that reviewed is skipped: Fable instead" '[ $RC -eq 0 ] && [ "$(grep -c "^agy" "$LOG")" -eq 1 ] && grep -q "ревью сделал claude-fable-5-1" <<<"$(last)"'
cat > "$CFG" <<EOF
{"chain": [
  {"id": "sol", "engine": "codex", "model": "gpt-6.1-sol", "effort": "max", "role": "required", "takes_over": "-"},
  {"id": "sol-x", "engine": "codex", "model": "gpt-6.1-sol", "effort": "xhigh", "role": "required", "takes_over": "-"}
]}
EOF
setm ok ok ok; clear_state; rv
ok "51 two required Codex blocks with one model: separate log files" '[ $RC -eq 0 ] && [ "$(grep -o "полный ход ревью: [^)]*" <<<"$OUT" | sort -u | wc -l)" -eq 2 ] && grep -q "gpt-6.1-sol-sol-x.log" <<<"$OUT"'
cat > "$CFG" <<EOF
{"chain": [
  {"id": "sol", "engine": "codex", "model": "gpt-6.1-sol", "effort": "max", "role": "fallback", "takes_over": "any_fail"},
  {"id": "opus", "engine": "claude", "model": "claude-opus-5-5", "effort": "high", "role": "required", "on": false, "takes_over": "-"}
]}
EOF
setm ok ok ok; clear_state; rv
ok "51 no enabled required block: exit 2, nobody called" '[ $RC -eq 2 ] && grep -q "нет включённого обязательного" <<<"$OUT" && [ ! -s "$LOG" ]'
legacy_cfg; clear_state

# 52. the kill switch (agy BLOCKED, a copy of the tree): an enabled agy block, the agy-review wrapper and AGY_* never
# start agy
bash "$SRC/tests/tree_copy.sh" "$SRC" "$W/blocked" True || exit 1
setm limit ok ok; clear_state
OUT=$(cd "$W/repo" && "$W/blocked/revo" 2>&1); RC=$?
ok "52 chain with agy on: agy not called, Fable covers the Codex limit" '[ $RC -eq 0 ] && ! grep -q "^agy" "$LOG" && grep -q "agy отключён" <<<"$OUT" && grep -q "ревью сделал claude-fable-5-1" <<<"$(last)"'
setm ok ok ok
OUT=$(cd "$W/repo" && AGY_MODEL=gemini-4-argon-high REVO_AS=agy-review "$W/blocked/revo" HEAD 2>&1); RC=$?
ok "52 agy-review: exit 1, agy not called" '[ $RC -eq 1 ] && [ ! -s "$LOG" ] && grep -q "agy отключён" <<<"$OUT"'
OUT=$(cd "$W/repo" && REVO_AS=agy-review "$W/blocked/revo" --json 2>/dev/null); RC=$?
ok "52 agy-review --json: exit 1, error agy_disabled in stdout" '[ $RC -eq 1 ] && [ ! -s "$LOG" ] && python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if d[\"ok\"] is False and d[\"error\"][\"code\"] == \"agy_disabled\" else 1)" <<<"$OUT"'
OUT=$(cd "$W/repo" && "$W/blocked/revo" doctor --json 2>/dev/null); RC=$?
ok "52 doctor with agy on: not healthy, engine:agy agy_disabled (agy in PATH does not matter)" '[ $RC -eq 1 ] && [ ! -s "$LOG" ] && python3 -c "import json,sys; d=json.load(sys.stdin); c={x[\"name\"]: x for x in d[\"checks\"]}; sys.exit(0 if d[\"healthy\"] is False and c[\"engine:agy\"][\"code\"] == \"agy_disabled\" and \"cli:agy\" in c and \"hook:agy\" in c else 1)" <<<"$OUT"'
setm ok ok ok; rm -f "$CFG"
OUT=$(cd "$W/repo" && "$W/blocked/revo" dry 2>&1); RC=$?
ok "52 built-in defaults: the agy block is off" '[ $RC -eq 0 ] && ! grep -q "^[0-9]*\. agy:" <<<"$OUT"'
legacy_cfg; clear_state
# the source tree itself ships with the switch off: on a Codex limit the agy block is called
setm limit ok ok; clear_state
OUT=$(cd "$W/repo" && "$SRC/revo" 2>&1); RC=$?
ok "52 the source tree: agy allowed, called on the Codex limit" '[ $RC -eq 0 ] && grep -q "^agy" "$LOG" && ! grep -q "agy отключён" <<<"$OUT"'
legacy_cfg; clear_state

# 53. agy safety: a secret file in the change, and the hook checked again before the retry
# HOME is the test one by now: the git identity is given explicitly; a failed setup stops the test
GS=(git -C "$W/repo-secret" -c user.name=test -c user.email=test@example.invalid)
mkdir -p "$W/repo-secret" && "${GS[@]}" init -q && "${GS[@]}" commit -q --allow-empty -m init &&
  echo "API_KEY=x" > "$W/repo-secret/.env" && "${GS[@]}" add -f .env && "${GS[@]}" commit -q -m secret ||
  { echo "53: test repository setup failed"; exit 1; }
setm limit ok ok; clear_state
OUT=$(cd "$W/repo-secret" && "$B/revo" HEAD 2>&1); RC=$?
ok "53 a commit with .env: agy not started, Fable covers the Codex limit" '[ $RC -eq 0 ] && ! grep -q "^agy" "$LOG" && grep -q "секретный файл (.env)" <<<"$OUT" && grep -q "ревью сделал claude-fable-5-1" <<<"$(last)"'
cp "$HOOKS_JSON" "$W/hooks.json.keep"
setm limit permunhook ok; clear_state; rv
ok "53 hook gone during the run: no agy retry, Fable covers the Codex limit" '[ $RC -eq 0 ] && [ "$(grep -c "^agy" "$LOG")" -eq 1 ] && grep -q "повтор не запущен" <<<"$OUT" && grep -q "ревью сделал claude-fable-5-1" <<<"$(last)"'
cp "$W/hooks.json.keep" "$HOOKS_JSON"
legacy_cfg; clear_state

# 54. the hook is installed (same sha) but its interpreter does not start: since agy 1.5.25 a failing hook lets the
# call through, so the test call before the run must stop agy
mkdir -p "$W/badpy" && printf '#!/bin/sh\nexit 1\n' > "$W/badpy/python3" && chmod +x "$W/badpy/python3"
cp "$HOOKS_JSON" "$W/hooks.json.keep"
python3 -c 'import json,shlex,sys; print(json.dumps({"agy-review": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": shlex.quote(sys.argv[2]) + " -I " + shlex.quote(sys.argv[1]), "timeout": 10}]}]}}))' "$ROOT/revolver/hookscripts/agy-review-hook.py" "$W/badpy/python3" > "$HOOKS_JSON"
setm limit ok ok; clear_state; rv
ok "54 hook that does not start: agy not started, Fable covers the Codex limit" '[ $RC -eq 0 ] && ! grep -q "^agy" "$LOG" && grep -q "не отказал на пробном вызове" <<<"$OUT" && grep -q "ревью сделал claude-fable-5-1" <<<"$(last)"'
# a python that starts in 2 s under an entry timeout of 2 s: the test call must fit in half of it
printf '#!/bin/sh\nsleep 2\nexec python3 "$@"\n' > "$W/badpy/python3"
python3 -c 'import json,shlex,sys; print(json.dumps({"agy-review": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": shlex.quote(sys.argv[2]) + " -I " + shlex.quote(sys.argv[1]), "timeout": 2}]}]}}))' "$ROOT/revolver/hookscripts/agy-review-hook.py" "$W/badpy/python3" > "$HOOKS_JSON"
setm limit ok ok; clear_state; rv
ok "54 hook slower than half its entry timeout: agy not started" '[ $RC -eq 0 ] && ! grep -q "^agy" "$LOG" && grep -q "не отказал на пробном вызове" <<<"$OUT"'
cp "$W/hooks.json.keep" "$HOOKS_JSON"
setm limit ok ok; clear_state; rv
ok "54 working hook: the test call passes, agy runs" '[ $RC -eq 0 ] && grep -q "^agy" "$LOG" && ! grep -q "не отказал" <<<"$OUT"'
legacy_cfg; clear_state

# 55. agy runs with its own permission rules and stream-json; a tool call the review hook did not answer (a failed
# hook lets it through since agy 1.5.25) makes the run no review
setm limit hooked ok; clear_state; rv
ok "55 stream-json, every call through the hook: agy's review counts" '[ $RC -eq 0 ] && grep -q "^agy .*--settings {.permissions.: {.allow.: \[.command(git diff)." "$LOG" && grep -q -- "--output-format stream-json" "$LOG" && grep -q "ревью сделал Gemini" <<<"$(last)" && ! grep -q "^claude" "$LOG"'
setm limit unhooked ok; clear_state; rv
ok "55 a call past the hook: no review from agy, Fable covers the Codex limit" '[ $RC -eq 0 ] && grep -q "прошли без хука ревью" <<<"$OUT" && grep -q "ревью сделал claude-fable-5-1" <<<"$(last)"'
setm limit noresult ok; clear_state; rv
ok "55 events without a SUCCESS result: no review from agy" '[ $RC -eq 0 ] && grep -q "ревью сделал claude-fable-5-1" <<<"$(last)"'
for m in plain; do
  setm limit $m ok; clear_state; rv
  ok "55 $m: no review from agy" '[ $RC -eq 0 ] && grep -q "ревью сделал claude-fable-5-1" <<<"$(last)"'
done
for m in cutresult glued errjson cutafter; do
  setm limit $m ok; clear_state; rv
  ok "55 $m: no review from agy" '[ $RC -eq 0 ] && grep -q "испорченное событие" <<<"$OUT" && grep -q "ревью сделал claude-fable-5-1" <<<"$(last)"'
done
setm limit broken ok; clear_state; rv
ok "55 a broken tool event: no review from agy" '[ $RC -eq 0 ] && grep -q "испорченное событие" <<<"$OUT" && grep -q "ревью сделал claude-fable-5-1" <<<"$(last)"'
legacy_cfg; clear_state

echo "total: $PASS ok, $FAIL fail (test directory: $W)"
[ $FAIL -eq 0 ]
