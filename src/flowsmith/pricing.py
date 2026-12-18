"""Model prices, loaded from pricing.toml. No other module keeps a price."""

from __future__ import annotations

import functools
import sys
import tomllib
from pathlib import Path

from pydantic import BaseModel

PRICING_PATH = Path(__file__).with_name("pricing.toml")


class Price(BaseModel):
    """USD per 1M tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float


class PriceTable(BaseModel):
    default: Price
    models: dict[str, Price]

    def get(self, model: str) -> tuple[Price, bool]:
        """Return the model's price and whether it was listed."""
        if model in self.models:
            return self.models[model], True
        return self.default, False


def load_prices(path: Path | None = None) -> PriceTable:
    data = tomllib.loads((path or PRICING_PATH).read_text(encoding="utf-8"))
    return PriceTable(
        default=Price.model_validate(data["default"]),
        models={name: Price.model_validate(item) for name, item in (data.get("models") or {}).items()},
    )


@functools.cache
def _table() -> PriceTable:
    return load_prices()


_WARNED: set[str] = set()


def estimate_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """Cost of one call.

    ``input_tokens`` is the whole prompt: uncached, cache reads, and cache writes.
    """
    price, known = _table().get(model)
    if not known and model not in _WARNED:
        _WARNED.add(model)
        print(f"pricing: {model} is not in pricing.toml; using the [default] rate", file=sys.stderr)
    cached = max(0, min(cached_input_tokens, input_tokens))
    written = max(0, min(cache_write_tokens, input_tokens - cached))
    uncached = input_tokens - cached - written
    total = (
        price.input * uncached + price.cache_read * cached + price.cache_write * written + price.output * output_tokens
    )
    return total / 1_000_000
