"""Engine adapters. Each module has NAME (also the CLI name), DISPLAY, EFFORTS, HARD, MODELS (known models),
model_name(block), argv(block, target), run(block, target, ctx) -> Result. An engine without a CLI (gemini, an
HTTP API) has ready() -> (ok, detail) instead: revo doctor and engines ask it rather than look in PATH. The core
knows nothing about the host (Claude Code and the like)."""
from . import agy, claude, codex, gemini, vertex

ENGINES = {m.NAME: m for m in (codex, agy, claude, gemini, vertex)}
