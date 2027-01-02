from __future__ import annotations
from typing import Any

PRICING = {
    "claude-sonnet-5-5": (2.0, 0.10, 2.50, 10.0),
    "claude-opus-5-5":   (4.0, 0.20, 5.00, 20.0),
    "gpt-5.6-terra":     (1.0, 0.10, 0.0,  6.0),   # check developers.openai.com/api/docs/pricing
}

def estimate_cost(model: str, usage: Any) -> float | None:
    p = PRICING.get(model)
    if p is None:
        return None
    inp, cached, write, out = p
    return (
        usage.input_tokens * inp+ usage.cache_read_tokens * cached + usage.cache_write_tokens * write+ usage.output_tokens * out
    ) / 1e6