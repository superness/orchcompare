"""Provider pricing -> cost_usd. USD per 1M tokens. Update as prices change.

cost_usd is computed by adapters when the tool's logs expose token counts but
not dollar cost. Prices are documented openly (fairness ledger): we compare
orchestration systems *as configured*, and surface each tool's model + price.
"""
from __future__ import annotations

from typing import Optional

# USD per 1,000,000 tokens. (input, output, cache_read) — approximate list
# prices; the exact figure is less important than applying it consistently.
PRICES = {
    # Anthropic (Claude CLI + superpowers)
    "claude-opus-4-8":      {"in": 5.00, "out": 25.00, "cache": 0.50},
    "claude-sonnet-4-6":    {"in": 3.00, "out": 15.00, "cache": 0.30},
    "claude-haiku-4-5":     {"in": 1.00, "out": 5.00,  "cache": 0.10},
    # DeepSeek (localllm-abuddi backend)
    "deepseek-chat":        {"in": 0.27, "out": 1.10,  "cache": 0.07},
    "deepseek-reasoner":    {"in": 0.55, "out": 2.19,  "cache": 0.14},
    # Local Ollama models are free at the meter
    "ollama-local":         {"in": 0.0,  "out": 0.0,   "cache": 0.0},
}

# Aliases / fuzzy prefixes -> canonical key
_ALIASES = {
    "claude-opus": "claude-opus-4-8",
    "claude-sonnet": "claude-sonnet-4-6",
    "claude-haiku": "claude-haiku-4-5",
    "deepseek-v4-pro": "deepseek-reasoner",
    "deepseek-v4-flash": "deepseek-chat",
    "deepseek": "deepseek-chat",
}


def resolve(model: str) -> Optional[str]:
    if not model:
        return None
    if model in PRICES:
        return model
    for alias, canon in _ALIASES.items():
        if model.startswith(alias):
            return canon
    for key in PRICES:
        if model.startswith(key) or key.startswith(model):
            return key
    return None


def cost_usd(model: str, tokens_in: int = 0, tokens_out: int = 0,
             tokens_cache: int = 0) -> Optional[float]:
    """Compute dollar cost. Returns None if the model price is unknown."""
    key = resolve(model)
    if key is None:
        return None
    p = PRICES[key]
    return round(
        (tokens_in or 0) / 1e6 * p["in"]
        + (tokens_out or 0) / 1e6 * p["out"]
        + (tokens_cache or 0) / 1e6 * p["cache"],
        6,
    )
