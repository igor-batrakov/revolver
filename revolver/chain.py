"""The revolver: every enabled required block runs (several at once in parallel); a fallback below a required block
that gave no review runs for it when its takes_over condition holds (docs/SPEC-stage3-chain.md §1)."""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime

from . import models, state
from .config import Block
from .engines.base import DEFAULT_MODEL, Result, say
from .i18n import tr
from .target import Target


@dataclass
class Ctx:
    prefix: str            # name in messages: revo, codex-review, agy-review
    limit_max_wait: int    # seconds
    # several required blocks in parallel: log file names carry the block id (two blocks may share a model)
    tag_logs: bool = False
    # gemini/vertex context: paths not sent (auto.exclude) and paths never excluded (force2 + min1)
    exclude: tuple = ()
    keep: tuple = ()
    # seconds one codex or claude run may take (review_timeout_min); None — no limit
    review_timeout: int | None = None


@dataclass
class Attempt:
    block: Block
    outcome: str           # ok | limit | fail | skipped-limit
    rc: int | None = None
    until: int | None = None
    result: Result | None = None
    duration: float | None = None   # seconds the engine ran (None: not started — skipped for a limit)


@dataclass
class Cover:
    """One required block and the fallbacks tried for it, in order; ok when one of them gave a review."""
    required: Block
    attempts: list[Attempt] = field(default_factory=list)
    ok: bool = False
    limit_seen: bool = False
    label: str = ""

    @property
    def winner(self) -> Attempt | None:
        return self.attempts[-1] if self.ok else None

    def add(self, a: Attempt) -> None:
        self.attempts.append(a)
        self.ok = a.outcome == "ok"
        # a change over an engine's size limit counts as a limit: fallbacks that read the repository can review it
        self.limit_seen = (self.limit_seen or a.outcome in ("limit", "skipped-limit")
                           or bool(a.result and a.result.too_big))


@dataclass
class Run:
    covers: list[Cover] = field(default_factory=list)
    label: str = ""

    @property
    def ok(self) -> bool:
        """Every required block is covered (no required blocks is never a review)."""
        return bool(self.covers) and all(c.ok for c in self.covers)

    @property
    def status(self) -> str:
        """complete: every required block covered; partial: some; none: no review at all."""
        n = sum(c.ok for c in self.covers)
        return "none" if not n else ("complete" if n == len(self.covers) else "partial")

    @property
    def winner(self) -> Attempt | None:
        """The first review (with one required block, the only one)."""
        return next((c.winner for c in self.covers if c.ok), None)

    @property
    def attempts(self) -> list[Attempt]:
        return [a for c in self.covers for a in c.attempts]

    @property
    def missing(self) -> list[Cover]:
        return [c for c in self.covers if not c.ok]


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


def eligible(b: Block, limit_seen: bool) -> bool:
    """A fallback for a required block without a review: limit only after a limit in its cover, otherwise always."""
    return b.takes_over != "limit" or limit_seen


def plan(blocks: list[Block]) -> list[tuple[Block, str]]:
    """For revo dry: who would be called and on which condition. With one required block the words are as before
    roles existed ("first", "if a limit was hit before it")."""
    enabled = [b for b in blocks if b.on]
    single = sum(b.role == "required" for b in enabled) == 1
    out, above = [], False
    for b in enabled:
        above = above or b.role == "required"
        if not above:
            cond = tr("не запустится: над ним нет обязательного", "never runs: no required block above it")
        elif b.role == "required":
            cond = tr("первым", "first") if single else tr("обязательный", "required")
        elif single:
            cond = (tr("если до него был лимит", "if a limit was hit before it") if b.takes_over == "limit"
                    else tr("если до него ревью не дали", "if no review came before it"))
        else:
            cond = (tr("запасной: за обязательного выше, если у него был лимит",
                       "fallback: for a required block above it, if that one hit a limit") if b.takes_over == "limit"
                    else tr("запасной: за обязательного выше, если тот не дал ревью",
                            "fallback: for a required block above it, if that one gave no review"))
        out.append((b, cond))
    return out


def label(run: Cover, target: Target) -> str:
    """Who reviewed for one required block; it goes into the last output line and the commit message. For the
    compatibility chain the lines are the same as in the replaced codex-review and agy-review."""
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


def failure_message(run: Cover) -> str:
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


class _Shared:
    """State of one run shared by the blocks: limit probes, at most one per engine (a lock: required blocks run in
    parallel)."""

    def __init__(self):
        self.lock = threading.Lock()
        # engine -> state snapshot after "server: lifted" (None: not lifted or unknown)
        self.probed: dict[str, tuple | None] = {}


def _limit_till(b: Block, ctx: Ctx, sh: _Shared) -> int | None:
    """Until when b's engine is limited, after asking the server whether the limit was lifted early."""
    with sh.lock:
        till = state.until(b.engine)
        if till and hasattr(b.mod, "available"):
            # providers sometimes lift a limit early: ask the server (quietly, no review) before skipping
            if b.engine not in sh.probed:
                rec, legacy = state.snapshot(b.engine)
                sh.probed[b.engine] = None
                # clear only the record seen before the probe: a fresh limit written by another session during the
                # probe stays. The legacy limit file is not touched, it expires by itself
                if b.mod.available() and state.clear_if(b.engine, rec):
                    sh.probed[b.engine] = (None, legacy)
                    say(ctx.prefix, tr(f"{b.mod.DISPLAY}: лимит до {fmt_till(till)} записан, но сервер говорит — снят",
                                       f"{b.mod.DISPLAY}: limit until {fmt_till(till)} recorded, but the server says it is lifted"))
            # re-read the deadline: the limit may have expired during the probe (up to 10 s). The server's answer
            # holds while the state is unchanged (a new limit from another session is respected)
            till = state.until(b.engine)
            if till and sh.probed[b.engine] is not None and state.snapshot(b.engine) == sh.probed[b.engine]:
                till = None
        return till


def _attempt(b: Block, target: Target, ctx: Ctx, sh: _Shared) -> Attempt:
    till = _limit_till(b, ctx, sh)
    if till:
        # the limit still holds (including one set in this run by a block of the same engine): go on
        say(ctx.prefix, tr(f"{b.mod.DISPLAY} в лимите до {fmt_till(till)} — {b.full_model()} пропущен",
                           f"{b.mod.DISPLAY} limited until {fmt_till(till)} — {b.full_model()} skipped"))
        return Attempt(b, "skipped-limit", until=till)
    started = time.monotonic()
    res = b.mod.run(b, target, ctx)
    took = time.monotonic() - started
    if res.ok:
        try:
            models.mark_reviewed(b.engine, b.model)   # the model stops being "new" in model pickers
        except Exception:
            pass   # a hint for pickers only: never a reason to lose the review
        return Attempt(b, "ok", res.rc, result=res, duration=took)
    if res.kind == "limit":
        with sh.lock:
            sh.probed[b.engine] = None   # the server said "lifted" but the call hit the limit: trust the call
        if res.until:
            # reason only from our own template (model and reset time), never CLI output
            reset = res.reset_at or tr("не указан", "not given")
            state.set_limit(b.engine, res.until, tr(f"{b.full_model()}: сброс {reset}", f"{b.full_model()}: resets {reset}"))
            say(ctx.prefix, tr(f"{b.mod.DISPLAY} в лимите (сброс {reset}) — не вызывается до {fmt_till(res.until)}",
                               f"{b.mod.DISPLAY} limited (resets {reset}) — not called until {fmt_till(res.until)}"))
    return Attempt(b, res.kind, res.rc, until=res.until, result=res, duration=took)


def _key(b: Block) -> tuple:
    return b.engine, b.full_model(), b.effort


def run_chain(blocks: list[Block], target: Target, ctx: Ctx) -> Run:
    enabled = [b for b in blocks if b.on]
    run = Run([Cover(b) for b in enabled if b.role == "required"])
    sh = _Shared()
    if len(run.covers) == 1:
        run.covers[0].add(_attempt(run.covers[0].required, target, ctx, sh))
    elif run.covers:
        ctx = replace(ctx, tag_logs=True)
        with ThreadPoolExecutor(len(run.covers)) as pool:
            done = list(pool.map(lambda c: _attempt(c.required, target, ctx, sh), run.covers))
        for c, a in zip(run.covers, done):
            c.add(a)
    # fallbacks top-down, after all required blocks: who a fallback covers does not depend on who answered first
    pos = {id(b): i for i, b in enumerate(enabled) if b.role == "required"}
    for i, f in enumerate(enabled):
        if f.role == "required":
            continue
        # the same model and effort already gave a review: a second identical review is not needed
        if any(c.ok and _key(c.winner.block) == _key(f) for c in run.covers):
            continue
        for c in run.covers:
            if c.ok or pos[id(c.required)] > i or not eligible(f, c.limit_seen):
                continue
            # already tried for this block: it is known not to answer
            if any(_key(a.block) == _key(f) for a in c.attempts):
                continue
            c.add(_attempt(f, target, ctx, sh))
            break
    for c in run.covers:
        c.label = label(c, target) if c.ok else failure_message(c)
    run.label = "; ".join(c.label for c in run.covers)
    return run
