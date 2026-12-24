"""Model clients: MockModel (deterministic, offline) and ClaudeModel (real API).

The `anthropic` SDK is imported lazily, only inside ClaudeModel, so mock mode
and the test suite need neither the SDK nor an API key. Keys are never read,
printed, logged or stored by this module.
"""
import hashlib
import json
import math
import os
import re
import time
from dataclasses import dataclass
from typing import Optional

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
COMPLETE_STOP_REASONS = ("end_turn", "stop_sequence")
AUTH_MESSAGE = "No valid credentials: run `ant auth login` or set ANTHROPIC_API_KEY"


class SDKMissing(RuntimeError):
    pass


@dataclass
class Result:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    model: str = ""
    stop_reason: str = "end_turn"
    mock: bool = False
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    error: Optional[str] = None      # set when the call failed (no text)
    detail: Optional[str] = None     # e.g. refusal category, truncation note
    truncated: bool = False
    refusal: bool = False
    fallback_used: bool = False      # a fallback model served (or tried to serve) the request
    served_model: str = ""           # resp.model: the model that actually served it


def estimate_tokens(text):
    return int(math.ceil(len(text) / 4.0))


def redact(message):
    """Strip anything that looks like an API key from an error message."""
    text = str(message)
    env_val = os.environ.get("ANTHROPIC_API_KEY")
    if env_val and len(env_val) >= 8:
        text = text.replace(env_val, "[redacted]")
    text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=\-]+", "Bearer [redacted]", text)
    text = re.sub(r"(?i)x-api-key\s*[:=]\s*\S+", "x-api-key: [redacted]", text)
    text = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "[redacted]", text)
    text = re.sub(r"(?<![A-Za-z0-9_\-])[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9_\-])", "[redacted]", text)
    return text


# --------------------------------------------------------------------------
# Mock model
# --------------------------------------------------------------------------

_MAX_PATTERNS = [
    r"(?:max(?:imum)?(?:\s+of)?|at most|no more than|under|up to|within|fewer than|less than)\s*(\d+)\s*characters",
    r"(\d+)\s*characters\s*(?:or fewer|or less|max(?:imum)?)\b",
]
_MIN_PATTERNS = [
    r"at least\s*(\d+)\s*characters",
    r"min(?:imum)?(?:\s+of)?\s*(\d+)\s*characters",
]
_PRODUCT_PATTERNS = [
    r"Product:\s*(.+)", r"Offer:\s*(.+)", r"Page:\s*(.+)",
    r"announcing (.+?)\.(?:\s|$)", r"headline for (.+?) by ", r"for the (.+?) page\b",
]
_BRAND_PATTERNS = [
    r"Brand:\s*(.+)", r" by ([A-Z][^.\n]+?)\.", r"for ([A-Z][^.\n:]+?) announcing",
]

_POOLS = {
    "ad": {
        "short": ["{S}", "Shop {S} Today", "{S} by {brand}", "Meet Your New {S}",
                  "{S} Made Simple", "Find the Right {S}"],
        "long": ["Discover the {S} from {brand}, Designed for Everyday Comfort and Built to Last",
                 "{brand}'s {S}: Quality You Can Feel, Delivered Right to Your Door",
                 "Looking for a {S}? Explore the Full {brand} Range and Find Your Perfect Fit Today"],
        "hype": ["Best {S} Ever!", "Amazing {S} - #1 Choice!!!", "Free Shipping on {S}, Guaranteed!"],
    },
    "meta": {
        "short": ["Explore {s} from {brand}. Thoughtfully designed, easy to order and ready to ship, so you can set up with confidence. Browse the range today.",
                  "Looking for {s}? {brand} makes it simple with clear sizing, honest details and quick delivery. See what suits you and order today."],
        "long": ["Welcome to {brand}, where we believe every workspace deserves care. Our {s} range is designed with real daily use in mind, tested by real people, and backed by friendly support whenever you need a hand. Take a look around and find the right fit for you."],
        "hype": ["The best {s} on the market! Amazing quality, #1 rated, and guaranteed to change how you work. Buy now!!!"],
    },
    "email": {
        "short": ["Meet the new {s}", "A closer look at {s}", "{s}: what is new this week",
                  "Fresh at {brand}: {s}", "Quick note about {s}"],
        "long": ["We think you will love what is new at {brand}: {s}, plus a few ideas to help you get the most out of it this season"],
        "hype": ["Best {s} Deal - Amazing Offer!!!", "LAST CHANCE: Free {s}, Guaranteed!"],
    },
}
_POOLS["generic"] = _POOLS["meta"]


def _first(patterns, text, flags=0):
    for p in patterns:
        m = re.search(p, text, flags)
        if m:
            return m.group(1).strip().strip(".")
    return None


def _trim_to(text, limit):
    """Trim at a word boundary to <= limit chars; drop dangling stopwords/punctuation."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if text[limit] != " ":
        cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
    cut = cut.rstrip(" ,;:-&|")
    dangling = {"the", "a", "an", "for", "and", "with", "to", "of", "in", "by", "your"}
    parts = cut.split(" ")
    while len(parts) > 1 and parts[-1].lower().strip(",.") in dangling:
        parts.pop()
    return " ".join(parts).rstrip(" ,;:-&|")


class MockModel:
    """Deterministic fake model. No clock, no randomness: output depends only on
    sha256(prompt + sample_index [+ seed]). Latency and tokens are simulated."""

    mock = True

    def __init__(self, model=DEFAULT_MODEL, seed=0):
        self.model = model
        self.seed = seed

    def _digest(self, system, prompt, sample_index):
        return hashlib.sha256(
            ("%s|%s|%s|%s" % (self.seed, system, prompt, sample_index)).encode("utf-8")).digest()

    def simulate(self, system, prompt, text, sample_index):
        d = self._digest(system, prompt, sample_index)
        return Result(
            text=text,
            input_tokens=estimate_tokens(system + prompt),
            output_tokens=estimate_tokens(text),
            latency_ms=float(300 + (d[10] * 256 + d[11]) % 601),  # simulated, 300-900 ms
            model=self.model, stop_reason="end_turn", mock=True,
        )

    def generate(self, system, prompt, *, sample_index=0, max_tokens=2000, effort="low", json_schema=None):
        d = self._digest(system, prompt, sample_index)
        text = self._compose(prompt, d)
        return self.simulate(system, prompt, text, sample_index)

    def _compose(self, prompt, d):
        low = prompt.lower()
        if "headline" in low:
            kind = "ad"
        elif "subject line" in low:
            kind = "email"
        elif "meta description" in low:
            kind = "meta"
        else:
            kind = "generic"
        pools = _POOLS[kind]

        product = _first(_PRODUCT_PATTERNS, prompt) or "the product"
        product = re.sub(r"^(?:a|an|the)\s+", "", product, flags=re.IGNORECASE)
        brand = _first(_BRAND_PATTERNS, prompt) or "our brand"
        kw_explicit = _first([r"[Kk]eyword:\s*'?([^'\n]+?)'?\s*$", r"(?<!\w)'([^'\n]{2,60})'(?!\w)"],
                             prompt, re.MULTILINE)
        keyword = kw_explicit or product

        limit = None
        for p in _MAX_PATTERNS:
            m = re.search(p, low)
            if m:
                limit = int(m.group(1))
                break
        minlen = None
        for p in _MIN_PATTERNS:
            m = re.search(p, low)
            if m:
                minlen = int(m.group(1))
                break
        no_hype = bool(re.search(r"no hype|do not use|don't use|avoid (?:hype|words)|without hype", low))
        single = bool(re.search(r"return only|only the (?:headline|subject|description)|\bone (?:headline|subject|description)", low))
        wants_json = bool(re.search(r"return json|respond with json|as json|valid json", low))

        respects = limit is not None and d[0] % 100 < 85
        if limit is not None:
            size = "short" if respects else "long"
        else:
            size = "short" if d[1] % 100 < 20 else "long"
        use_hype = d[2] % 100 < (8 if no_hype else 45)
        use_kw = (d[3] % 100 < 92) if kw_explicit else True
        subject = keyword if use_kw else product
        S = subject.title() if kind == "ad" else subject
        fields = {"S": S, "s": subject, "brand": brand}

        pool = pools["hype"] if use_hype else pools[size]
        line = pool[d[5] % len(pool)].format(**fields)
        if limit is not None and respects:
            line = _trim_to(line, limit)
        if minlen is not None and len(line) < minlen:
            line = line + " Free returns and friendly support on every order, from first click to delivery."[: max(0, minlen - len(line) + 12)]
            if limit is not None and respects:
                line = _trim_to(line, limit)

        if wants_json:
            body = json.dumps({"text": line, "keyword": keyword, "brand": brand})
            return "```json\n%s\n```" % body if d[4] % 100 < 15 else body

        wrap = d[4] % 100
        if single:
            return '"%s"' % line if wrap < 5 else line
        if wrap < 20:
            return "Sure! Here is an option:\n\n%s" % line
        if wrap < 35:
            alt = pool[(d[5] + 1) % len(pool)].format(**fields)
            return "1. %s\n2. %s" % (line, alt)
        if wrap < 50:
            return '"%s"' % line
        return line


# --------------------------------------------------------------------------
# Real model
# --------------------------------------------------------------------------

def _classify_error(exc):
    """Map an SDK exception to a short, key-free message, most specific class first."""
    names = [c.__name__ for c in type(exc).__mro__]
    if "AuthenticationError" in names:
        return AUTH_MESSAGE
    msg = redact(getattr(exc, "message", None) or str(exc))[:300]
    if "RateLimitError" in names:
        return "Rate limited by the API (after SDK retries): " + msg
    if "BadRequestError" in names:
        return "Bad request (400): " + msg
    if "APIStatusError" in names:
        return "API error (HTTP %s): %s" % (getattr(exc, "status_code", "?"), msg)
    if "APIConnectionError" in names:
        return "Connection error talking to the API: " + msg
    return "%s: %s" % (type(exc).__name__, msg)


class ClaudeModel:
    mock = False

    def __init__(self, model=DEFAULT_MODEL, fallback=True, client=None):
        self.model = model
        self.fallback = fallback
        self._client = client

    @staticmethod
    def sdk_available():
        try:
            import anthropic  # noqa: F401
            return True
        except ImportError:
            return False

    def _get_client(self):
        if self._client is None:
            try:
                import anthropic  # lazy: only needed for real calls
            except ImportError:
                raise SDKMissing("pip install anthropic (or use --mock)")
            self._client = anthropic.Anthropic()  # zero-arg: SDK resolves credentials itself
        return self._client

    def build_request(self, system, prompt, max_tokens, effort, json_schema=None):
        output_config = {"effort": effort}
        if json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}
        kwargs = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": output_config,
        }
        if system:
            kwargs["system"] = system
        return kwargs

    def generate(self, system, prompt, *, sample_index=0, max_tokens=2000, effort="low", json_schema=None):
        kwargs = self.build_request(system, prompt, max_tokens, effort, json_schema)
        try:
            client = self._get_client()
            start = time.perf_counter()
            if self.fallback:
                resp = client.beta.messages.create(
                    **kwargs, betas=[FALLBACK_BETA], extra_body={"fallbacks": "default"})
            else:
                resp = client.messages.create(**kwargs)
            latency = (time.perf_counter() - start) * 1000.0
        except SDKMissing:
            raise
        except Exception as e:  # SDK errors classified by class name, most specific first
            return Result(text="", model=self.model, mock=False, error=_classify_error(e),
                          stop_reason="error")
        return self._parse(resp, latency)

    @staticmethod
    def _fallback_seen(resp, blocks, usage):
        if any(getattr(b, "type", None) == "fallback" for b in blocks):
            return True
        iterations = getattr(usage, "iterations", None) or []
        try:
            return any(getattr(i, "type", None) == "fallback_message" for i in iterations)
        except TypeError:
            return False

    def _parse(self, resp, latency):
        blocks = getattr(resp, "content", None) or []
        text = "".join(b.text for b in blocks if getattr(b, "type", None) == "text")
        stop = getattr(resp, "stop_reason", None) or "end_turn"
        usage = getattr(resp, "usage", None)

        def _n(name):
            return int(getattr(usage, name, 0) or 0)

        res = Result(
            text=text, input_tokens=_n("input_tokens"), output_tokens=_n("output_tokens"),
            latency_ms=latency, model=getattr(resp, "model", None) or self.model,
            stop_reason=stop, mock=False,
            cache_creation_tokens=_n("cache_creation_input_tokens"),
            cache_read_tokens=_n("cache_read_input_tokens"),
        )
        res.served_model = res.model
        res.fallback_used = self._fallback_seen(resp, blocks, usage)
        if res.fallback_used:
            note = "fallback model served the request"
            res.detail = note
        if stop == "refusal":
            details = getattr(resp, "stop_details", None)
            category = getattr(details, "category", None) if details is not None else None
            res.text = ""
            res.refusal = True
            res.detail = "model refused" + (" (category: %s)" % category if category else "")
            if res.fallback_used:
                res.detail += "; fallback attempted"
        elif stop == "max_tokens":
            res.truncated = True
            res.detail = "output truncated at max_tokens" + ("; fallback model served" if res.fallback_used else "")
        elif stop not in COMPLETE_STOP_REASONS:
            # e.g. pause_turn, model_context_window_exceeded, tool_use: the answer is not complete
            res.error = "incomplete response (stop_reason=%s)" % stop
            res.text = ""
        return res
