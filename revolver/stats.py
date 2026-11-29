"""revo stats: review telemetry from the revo --auto journals (docs/SPEC-stage6-review-quality.md §3). Reads files only:
no network, no engine CLI. Per model — reviews, failures, HTTP 429 and what the retry saved, time, tokens, share of
"no issues"; per level — runs, the top reasons for raising it, how often a level-1 review found something."""
from __future__ import annotations

import glob
import os
import time
from collections import Counter

from . import auto, state
from .i18n import tr

DAYS_DEFAULT = 30


def journals(all_repos: bool) -> list[str]:
    if all_repos:
        return sorted(glob.glob(os.path.join(glob.escape(state.state_dir()), "repos", "*", "journal.jsonl")))
    return [auto.journal_path()]


def _num(v) -> float:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def collect(all_repos: bool, days: int, now: float | None = None) -> dict:
    since = (now if now is not None else time.time()) - days * 86400
    runs = [e for p in journals(all_repos) for e in auto.journal(p)
            if e.get("kind") == "auto" and _num(e.get("ts")) >= since]
    levels = Counter(str(e.get("level")) for e in runs if e.get("level") in (0, 1, 2))
    exits = Counter(e.get("exit") for e in runs if e.get("level") in (1, 2))
    # once per run: a run raised by ten files counts as one
    reasons = Counter(c for e in runs if e.get("level") in (1, 2)
                      for c in {r.get("code") for r in e.get("reasons") or []
                                if isinstance(r, dict) and isinstance(r.get("code"), str)})
    models: dict[tuple, dict] = {}
    level1 = {"reviews": 0, "issues": 0}
    telemetry = 0
    for e in runs:
        blocks = e.get("blocks")
        if not isinstance(blocks, list):
            continue
        telemetry += 1
        for b in blocks:
            if not isinstance(b, dict):
                continue
            key = (str(b.get("engine")), str(b.get("model")))
            m = models.setdefault(key, {"engine": key[0], "model": key[1], "runs": 0, "ok": 0, "fail": 0,
                                        "limit": 0, "skipped_limit": 0, "too_big": 0, "clean": 0, "issues": 0,
                                        "http_429": 0, "retry_saved": 0, "duration_s": 0.0, "timed": 0,
                                        "tokens": {"prompt": 0, "candidates": 0, "thoughts": 0, "total": 0}})
            out = b.get("outcome")
            m["runs"] += 1
            if out == "ok":
                m["ok"] += 1
            elif out == "limit":
                m["limit"] += 1
            elif out == "skipped-limit":
                m["skipped_limit"] += 1
            else:
                m["fail"] += 1
            m["too_big"] += bool(b.get("too_big"))
            if b.get("verdict") in ("clean", "issues"):
                m[b["verdict"]] += 1
                if e.get("level") == 1:
                    level1["reviews"] += 1
                    level1["issues"] += b["verdict"] == "issues"
            tries = b.get("http_attempts") if isinstance(b.get("http_attempts"), list) else []
            if 429 in tries:
                m["http_429"] += 1
                m["retry_saved"] += out == "ok"
            if isinstance(b.get("duration_s"), (int, float)) and not isinstance(b.get("duration_s"), bool):
                m["duration_s"] += b["duration_s"]
                m["timed"] += 1
            for k, v in (b.get("tokens") or {}).items() if isinstance(b.get("tokens"), dict) else ():
                if k in m["tokens"]:
                    m["tokens"][k] += int(_num(v))
    model_list = []
    for m in sorted(models.values(), key=lambda m: (-m["runs"], m["model"])):
        timed = m.pop("timed")
        m["avg_duration_s"] = round(m.pop("duration_s") / timed, 1) if timed else None
        model_list.append(m)
    return {"scope": "all" if all_repos else "repo", "days": days, "runs": len(runs), "with_telemetry": telemetry,
            "levels": {k: levels.get(k, 0) for k in ("0", "1", "2")},
            "reviews": {"complete": exits.get(0, 0), "partial": exits.get(3, 0), "none": exits.get(1, 0)},
            "reasons": [{"code": c, "count": n} for c, n in reasons.most_common(10)],
            "models": model_list, "level1": level1}


def text(d: dict) -> str:
    where = tr("все репозитории", "all repositories") if d["scope"] == "all" else tr("этот репозиторий",
                                                                                      "this repository")
    lv, rv = d["levels"], d["reviews"]
    lines = [tr(f"{where}, {d['days']} дн.: прогонов --auto {d['runs']} (уровень 0: {lv['0']}, 1: {lv['1']}, "
                f"2: {lv['2']}); ревью за всех обязательных {rv['complete']}, частично {rv['partial']}, без ревью "
                f"{rv['none']}",
                f"{where}, {d['days']} days: revo --auto runs {d['runs']} (level 0: {lv['0']}, 1: {lv['1']}, "
                f"2: {lv['2']}); reviewed by every required block {rv['complete']}, partly {rv['partial']}, no "
                f"review {rv['none']}")]
    if d["reasons"]:
        top = ", ".join(f"{r['code']} {r['count']}" for r in d["reasons"][:5])
        lines.append(tr(f"за что поднимался уровень: {top}", f"why the level was raised: {top}"))
    l1 = d["level1"]
    if l1["reviews"]:
        lines.append(tr(f"уровень 1: замечания в {l1['issues']} из {l1['reviews']} ревью",
                        f"level 1: findings in {l1['issues']} of {l1['reviews']} reviews"))
    if not d["models"]:
        lines.append(tr(f"по моделям данных нет: телеметрия пишется с этапа 6 (прогонов с ней: "
                        f"{d['with_telemetry']})",
                        f"no per-model data: telemetry is written since stage 6 (runs with it: "
                        f"{d['with_telemetry']})"))
    for m in d["models"]:
        avg = "—" if m["avg_duration_s"] is None else f"{m['avg_duration_s']:.0f}"
        done = m["clean"] + m["issues"]
        clean = f"{round(100 * m['clean'] / done)}%" if done else "—"
        tok = m["tokens"]["total"]
        r429 = (tr(f", 429: {m['http_429']} (повтор спас {m['retry_saved']})",
                   f", 429: {m['http_429']} (the retry saved {m['retry_saved']})") if m["http_429"] else "")
        lines.append(tr(f"  {m['model']} ({m['engine']}): запусков {m['runs']}, ревью {m['ok']}, отказов {m['fail']}, "
                        f"лимит {m['limit'] + m['skipped_limit']}{r429}; ср. время {avg} с; «замечаний нет» {clean}"
                        + (f"; токенов {tok}" if tok else ""),
                        f"  {m['model']} ({m['engine']}): runs {m['runs']}, reviews {m['ok']}, failures {m['fail']}, "
                        f"limit {m['limit'] + m['skipped_limit']}{r429}; avg time {avg} s; \"no issues\" {clean}"
                        + (f"; tokens {tok}" if tok else "")))
    return "\n".join(lines)
