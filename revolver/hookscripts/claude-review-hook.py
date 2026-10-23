#!/usr/bin/env python3
"""Claude Code PreToolUse hook for the `claude -p` reviewer run by revo. The argument is the reviewed repository root.

Why (SECURITY.md): with --permission-mode plan and --allowedTools "Read … Bash(git diff:*)" the reviewer read any
file on disk: a decoy outside the repository ended up in the answer both through Read and through
`git diff --no-index`. A prompt injection in the reviewed code could carry ~/.ssh or .env into the review report.

The hook is not installed globally: revo passes it in `claude --settings` for its own run only. Path and command
parsing is shared with the agy hook (agy-review-hook.py next to this file): reading only inside the root
(realpath), secrets refused, flag allowlists for commands. The hook only refuses and allows nothing beyond Claude's
rules: without a refusal the decision stays with --allowedTools.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import sys

# A failure to load the shared parser is no reason to let things through: Claude treats a crashed hook (exit 1) as
# non-blocking, so the error is caught and everything is refused. As a last resort revo appends "|| exit 2".
try:
    _spec = importlib.util.spec_from_file_location(
        "agy_review_hook", os.path.join(os.path.dirname(os.path.realpath(__file__)), "agy-review-hook.py"))
    G = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(G)
except Exception as _e:  # noqa: BLE001
    G = None
    LOAD_ERROR = f"{type(_e).__name__}"

TOOLS_TEXT = ("For the review there are Read and Glob on repository files and Bash with single read commands: "
              "git diff/log/show/status/blame/grep, rg, cat, head, tail, sed -n 'N,Mp', wc, ls.")


def decide(tool: str, inp: dict, cwd: str, root: str) -> str | None:
    """The refusal reason, or None (Claude's rules decide)."""
    if tool == "Read":
        return G.path_error(str(inp.get("file_path") or ""), cwd, root)
    if tool == "Glob":
        pattern = str(inp.get("pattern") or "")
        # Glob returns only file names, but those too only from the repository. Braces and "\" are refused:
        # "{src/*,/etc/*}" would pass a check of the pattern start
        if not pattern or pattern.startswith(("/", "~")) or ".." in pattern.split("/") or \
                any(c in pattern for c in "${}\\"):
            return G.ONLY_REPO
        return G.path_error(str(inp.get("path") or cwd), cwd, root)
    if tool == "Grep":
        # how Grep treats hidden and ignored files is unverified: search only through rg / git grep, whose parsing
        # is checked (search areas with secrets are refused)
        return "Grep is disabled in this review: search through Bash with rg -n pattern path or git grep -n pattern -- path."
    if tool == "Bash":
        cmd = str(inp.get("command") or "").strip()
        if G.path_error(cwd, cwd, root):
            return "The working directory must be inside the repository. " + TOOLS_TEXT
        if not cmd or G.COMPOUND.search(cmd) or G.unquoted_special(cmd):
            return "This command is not allowed in this review. " + G.ALLOWED_TEXT
        try:
            argv = shlex.split(cmd)
        except ValueError:
            return "The command could not be parsed. " + G.ALLOWED_TEXT
        e = G.command_error(argv, cwd, root) if argv else "empty command"
        return f"Command not allowed ({e}). " + G.ALLOWED_TEXT if e else None
    return "This tool is not needed for the review. " + TOOLS_TEXT


def main():
    root = os.path.realpath(sys.argv[1]) if len(sys.argv) > 1 else ""
    try:
        if G is None:
            raise RuntimeError(f"the check parser is not loaded ({LOAD_ERROR})")
        data = json.load(sys.stdin)
        cwd = os.path.realpath(str(data.get("cwd") or root))
        reason = decide(str(data.get("tool_name") or ""), data.get("tool_input") or {}, cwd, root) if root else \
            "The review hook was started without a repository root."
    except Exception as e:  # a hook failure is a refusal, not a silent allow
        reason = f"Internal check error: {type(e).__name__}. Go on with the review using the repository files."
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
