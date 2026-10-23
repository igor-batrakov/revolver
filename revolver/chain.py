"""The revolver: blocks in order; when one fails, the next one runs if its takes_over condition holds."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from . import state
from .config import Block
from .engines.base import DEFAULT_MODEL, Result, say
from .i18n import tr
from .target import Target


@dataclass
class Ctx:
    prefix: str            # name in messages: revo, codex-review, agy-review
    limit_max_wait: int    # seconds


@dataclass
class Attempt:
    block: Block
    outcome: str           # ok | limit | fail | skipped-limit
    rc: int | None = None
    until: int | None = None
    result: Result | None = None


@dataclass
class Run:
    ok: bool
    attempts: list[Attempt] = field(default_factory=list)
    label: str = ""

    @property
    def winner(self) -> Attempt | None:
        return self.attempts[-1] if self.ok else None


def fmt_till(ts: int | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%d.%m %H:%M") if ts else "?"


def name(b: Block) -> str:
    """Model name in the last line. With default, together with the engine ("Claude default"): otherwise the line
    in the commit message would not tell who reviewed."""
    return f"{b.mod.DISPLAY} {DEFAULT_MODEL}" if b.model == DEFAULT_MODEL else b.full_model()


def who(b: Block, target: Target) -> str:
    """How the reviewer is named in the last line: "Gemini gemini-3.8-flash-high", "claude-fable-5-1, effort high"."""
    hard = tr(", состязательное", ", adversarial") if target.hard and b.mod.HARD else ""
    if b.model == DEFAULT_MODEL:
        # agy with default gets no effort (for agy it is part of the model name): do not claim one
        return name(b) if b.engine == "agy" else f"{name(b)}, effort {b.effort}{hard}"
    if b.engine == "agy":
        return f"Gemini {b.full_model()}"
    if b.engine == "claude":
        return f"{b.model}, effort {b.effort}{hard}"
    return f"{b.mod.DISPLAY} {b.model}, effort {b.effort}{hard}"


def short(b: Block) -> str:
    """Name in the "did not answer" list: Gemini by engine, Claude by model (as in the replaced codex-review)."""
    return name(b) if b.engine == "claude" else b.mod.DISPLAY


def eligible(b: Block, first: bool, limit_seen: bool) -> bool:
    if first or b.takes_over in ("-", "any_fail"):
        return True
    return limit_seen  # takes_over == "limit"


def plan(blocks: list[Block]) -> list[tuple[Block, str]]:
    """For revo dry: who would be called and on which condition."""
    out, first = [], True
    for b in blocks:
        if not b.on:
            continue
        cond = tr("первым", "first") if first else (
            tr("если до него был лимит", "if a limit was hit before it") if b.takes_over == "limit"
            else tr("если до него ревью не дали", "if no review came before it"))
        out.append((b, cond))
        first = False
    return out


def label(run: Run, target: Target) -> str:
    """The last output line: who reviewed; it goes into the commit message. For the compatibility chain the lines
    are the same as in the replaced codex-review and agy-review."""
    win = run.winner.block
    failed = run.attempts[:-1]
    hard = tr(", состязательное", ", adversarial") if target.hard and win.mod.HARD else ""
    effort = f", effort {win.effort}" if win.engine != "agy" else ""
    if not failed:
        return tr("модель ", "model ") + f"{name(win)}{effort}{hard}"
    if not any(a.outcome in ("limit", "skipped-limit") for a in failed):
        # a fallback model of the same or another engine after a failure that is not a limit
        names = ", ".join(dict.fromkeys(name(a.block) for a in failed))
        tail = f"; effort {win.effort}{hard}" if win.engine != "agy" else ""
        return tr(f"модель {name(win)} — запасная, {names} недоступна{tail}",
                  f"model {name(win)} — fallback, {names} unavailable{tail}")
    parts: dict[str, str] = {}
    for a in failed:
        d = a.block.mod.DISPLAY
        if a.outcome in ("limit", "skipped-limit") and a.until:
            parts[d] = tr(f"{d} в лимите до {fmt_till(a.until)}", f"{d} limited until {fmt_till(a.until)}")
        elif a.outcome in ("limit", "skipped-limit"):
            parts.setdefault(d, tr(f"{d} в лимите", f"{d} limited"))
        else:
            parts.setdefault(d, tr(f"{d} не ответил", f"{d} did not answer"))
    return f"{', '.join(parts.values())} — " + tr("ревью сделал ", "reviewed by ") + who(win, target)


def failure_message(run: Run) -> str:
    tried = run.attempts
    limited = list(dict.fromkeys(a.block.mod.DISPLAY for a in tried if a.outcome in ("limit", "skipped-limit")))
    if not limited:
        names = ", ".join(dict.fromkeys(name(a.block) for a in tried))
        return tr(f"РЕВЬЮ {tried[0].block.mod.DISPLAY.upper()} НЕ ВЫПОЛНЕНО ({names})",
                  f"{tried[0].block.mod.DISPLAY.upper()} REVIEW FAILED ({names})")
    others = list(dict.fromkeys(short(a.block) for a in tried
                                if a.outcome not in ("limit", "skipped-limit") and a.block.mod.DISPLAY not in limited))
    msg = tr(f"РЕВЬЮ НЕ ВЫПОЛНЕНО — {', '.join(limited)} в лимите", f"REVIEW FAILED — {', '.join(limited)} limited")
    if others:
        verb = tr("не ответил", "did not answer") if len(others) == 1 else tr("не ответили", "did not answer")
        names = others[0] if len(others) == 1 else ", ".join(others[:-1]) + tr(" и ", " and ") + others[-1]
        msg += f", {names} {verb}"
    return msg


def run_chain(blocks: list[Block], target: Target, ctx: Ctx) -> Run:
    run = Run(ok=False)
    limit_seen = False
    first = True
    # engine -> state snapshot after "server: lifted" (None: not lifted or unknown); at most one probe per run
    probed: dict[str, tuple | None] = {}
    for b in blocks:
        if not b.on:
            continue
        if not eligible(b, first, limit_seen):
            continue
        first = False
        till = state.until(b.engine)
        if till and hasattr(b.mod, "available"):
            # providers sometimes lift a limit early: ask the server (quietly, no review) before skipping
            if b.engine not in probed:
                rec, legacy = state.snapshot(b.engine)
                probed[b.engine] = None
                # clear only the record seen before the probe: a fresh limit written by another session during the
                # probe stays. The legacy limit file is not touched, it expires by itself
                if b.mod.available() and state.clear_if(b.engine, rec):
                    probed[b.engine] = (None, legacy)
                    say(ctx.prefix, tr(f"{b.mod.DISPLAY}: лимит до {fmt_till(till)} записан, но сервер говорит — снят",
                                       f"{b.mod.DISPLAY}: limit until {fmt_till(till)} recorded, but the server says it is lifted"))
            # re-read the deadline: the limit may have expired during the probe (up to 10 s). The server's answer
            # holds while the state is unchanged (a new limit from another session is respected)
            till = state.until(b.engine)
            if till and probed[b.engine] is not None and state.snapshot(b.engine) == probed[b.engine]:
                till = None
        if till:
            # the limit still holds (including one set in this run by a block of the same engine): go on
            limit_seen = True
            run.attempts.append(Attempt(b, "skipped-limit", until=till))
            say(ctx.prefix, tr(f"{b.mod.DISPLAY} в лимите до {fmt_till(till)} — {b.full_model()} пропущен",
                               f"{b.mod.DISPLAY} limited until {fmt_till(till)} — {b.full_model()} skipped"))
            continue
        res = b.mod.run(b, target, ctx)
        if res.ok:
            run.attempts.append(Attempt(b, "ok", res.rc, result=res))
            run.ok = True
            break
        if res.kind == "limit":
            limit_seen = True
            probed[b.engine] = None   # the server said "lifted" but the call hit the limit: trust the call
            if res.until:
                # reason only from our own template (model and reset time), never CLI output
                reset = res.reset_at or tr("не указан", "not given")
                state.set_limit(b.engine, res.until, tr(f"{b.full_model()}: сброс {reset}", f"{b.full_model()}: resets {reset}"))
                say(ctx.prefix, tr(f"{b.mod.DISPLAY} в лимите (сброс {reset}) — не вызывается до {fmt_till(res.until)}",
                                   f"{b.mod.DISPLAY} limited (resets {reset}) — not called until {fmt_till(res.until)}"))
        run.attempts.append(Attempt(b, res.kind, res.rc, until=res.until, result=res))
    if run.ok:
        run.label = label(run, target)
    elif run.attempts:
        run.label = failure_message(run)
    return run
