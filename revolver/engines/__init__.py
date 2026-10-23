"""Engine adapters. Each module has NAME (also the CLI name), DISPLAY, EFFORTS, HARD, MODELS (known models),
model_name(block), argv(block, target), run(block, target, ctx) -> Result. The core knows nothing about the host
(Claude Code and the like)."""
from . import agy, claude, codex

ENGINES = {m.NAME: m for m in (codex, agy, claude)}
