"""Language of messages and model prompts: en or ru.

Choice: the codex-review / agy-review wrappers (REVO_AS) always use ru: their output and model prompts must stay
byte for byte as in the scripts they replace. Otherwise REVO_LANG (set by a GUI: an app started from Finder has its
own LANG) > lang in the global chain.json > LC_ALL / LC_MESSAGES / LANG (the first non-empty one; ru* means ru) > en.

Texts are tr(ru, en) pairs right where they are used rather than a dictionary of keys: a translation stays next to
the string it translates, and there is no key to mix up. Machine error codes do not depend on the language.
"""
from __future__ import annotations

import json
import os

LANGS = ("en", "ru")
_lang: str | None = None


def _config_lang(env) -> str | None:
    # the same path as config.global_path(); config imports this module, so not the other way round
    p = os.path.join(env.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "revolver", "chain.json")
    try:
        # as bytes, like config._parse: json.loads(bytes) accepts a BOM, a text-mode open does not
        with open(p, "rb") as f:
            v = json.loads(f.read()).get("lang")
    except (OSError, ValueError, AttributeError):
        return None   # config.load reports a broken file, in the language from the environment
    return v if v in LANGS else None


def resolve(env=os.environ) -> str:
    if env.get("REVO_AS"):
        return "ru"
    v = env.get("REVO_LANG", "").strip().lower()
    if v in LANGS:
        return v
    v = _config_lang(env)
    if v:
        return v
    for k in ("LC_ALL", "LC_MESSAGES", "LANG"):
        if env.get(k):
            return "ru" if env[k].lower().startswith("ru") else "en"
    return "en"


def lang() -> str:
    global _lang
    if _lang is None:
        _lang = resolve()
    return _lang


def tr(ru: str, en: str) -> str:
    return ru if lang() == "ru" else en
