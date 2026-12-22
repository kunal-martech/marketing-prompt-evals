"""Token pricing (USD per 1M tokens). Every cost is an estimate."""
import re

PRICE_SOURCE = "Anthropic claude-api skill price table, cached 2026-11-03"

# model -> (input, output) per 1M tokens
PRICES = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-fable-5-1": (10.0, 50.0),
    "claude-fable-5": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-opus-4-7": (5.0, 25.0),
    "claude-opus-4-6": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-5-5": (0.10, 0.50),  # prompts up to 100K tokens
    "claude-haiku-4-5": (1.0, 5.0),
}

CACHE_WRITE_MULT = 1.25  # 5-minute TTL
_CACHE_READ_MULT = {
    "claude-opus-5-5": 0.05,
    "claude-sonnet-5-5": 0.05,
    "claude-fable-5-2": 0.025,
    "claude-fable-5-1": 0.025,
}
DEFAULT_CACHE_READ_MULT = 0.1

_DATE_SUFFIX = re.compile(r"^-\d{8}$")


def resolve_model(model):
    """Map a model id (optionally with a -YYYYMMDD suffix) to a table key."""
    if not model:
        return None
    if model in PRICES:
        return model
    for key in sorted(PRICES, key=len, reverse=True):
        if model.startswith(key) and _DATE_SUFFIX.match(model[len(key):]):
            return key
    return None


def get_price(model, price_in=None, price_out=None):
    """Return (input, output) per 1M tokens or None if unknown."""
    key = resolve_model(model)
    base = PRICES.get(key) if key else None
    pin = price_in if price_in is not None else (base[0] if base else None)
    pout = price_out if price_out is not None else (base[1] if base else None)
    if pin is None or pout is None:
        return None
    return (pin, pout)


def cost(model, input_tokens, output_tokens, cache_write_tokens=0, cache_read_tokens=0,
         price_in=None, price_out=None):
    """Estimated USD cost, or None when the model price is unknown."""
    price = get_price(model, price_in, price_out)
    if price is None:
        return None
    pin, pout = price
    key = resolve_model(model)
    read_mult = _CACHE_READ_MULT.get(key, DEFAULT_CACHE_READ_MULT)
    total = (
        input_tokens * pin
        + output_tokens * pout
        + cache_write_tokens * pin * CACHE_WRITE_MULT
        + cache_read_tokens * pin * read_mult
    )
    return total / 1_000_000.0
