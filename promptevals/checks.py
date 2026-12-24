"""Deterministic checks. Each returns {type, label, passed, detail[, score]}.

llm_judge is declared here (for validation and `list-checks`) but executed by
the runner through judge.py.
"""
import difflib
import json
import re
import unicodedata

from . import jsonschema_lite
from .templating import TemplateError, render

_QUOTE_PAIRS = {'"': '"', "'": "'", "\u201c": "\u201d", "\u2018": "\u2019"}

CHECK_TYPES = {
    "max_chars": "output length in characters (Unicode code points, NFC-normalised) <= value",
    "min_chars": "output length in characters (Unicode code points, NFC-normalised) >= value",
    "max_words": "word count (whitespace split) <= value",
    "min_words": "word count (whitespace split) >= value",
    "must_contain": "output contains value (string or list: all required); {var} placeholders allowed; case_sensitive default false",
    "must_not_contain": "output contains none of value (substring match); case_sensitive default false",
    "banned_words": "output contains none of value as whole words/phrases (case-insensitive)",
    "regex": "re.search(pattern) matches (should_match true, default) or does not match (false)",
    "reading_level": "Flesch-Kincaid grade (approximation) <= max_grade and/or >= min_grade",
    "json_schema": "output parses as JSON (one surrounding ``` fence is stripped) and satisfies a schema (lite validator)",
    "llm_judge": "judge model scores output 1-5 against a rubric; passes at score >= pass_threshold (default 4)",
}


def normalize_output(raw):
    """Strip surrounding whitespace, then one layer of matching surrounding quotes.

    The raw text is kept separately by the runner; checks see this cleaned text.
    """
    text = raw.strip()
    if len(text) >= 2 and text[0] in _QUOTE_PAIRS and text[-1] == _QUOTE_PAIRS[text[0]]:
        inner = text[1:-1]
        # `"a" and "b"` is two quoted phrases, not one wrapped value: leave it alone.
        if text[0] not in inner and text[-1] not in inner:
            text = inner.strip()
    return text


def char_count(text):
    """Characters as Unicode code points after NFC normalisation (not grapheme clusters)."""
    return len(unicodedata.normalize("NFC", text))


_FENCE = re.compile(r"^```[A-Za-z0-9_-]*[ \t]*\n(.*?)\n?```$", re.DOTALL)


def strip_code_fence(text):
    """Remove a single surrounding ```lang ... ``` fence, if present."""
    m = _FENCE.match(text.strip())
    return m.group(1).strip() if m else text


def _short(value, n=40):
    s = value if isinstance(value, str) else json.dumps(value)
    s = s.replace("\n", " ")
    return s if len(s) <= n else s[: n - 3] + "..."


def check_label(spec):
    """Stable label for aggregating a check across cases (uses the raw spec)."""
    t = spec.get("type", "?")
    if t in ("max_chars", "min_chars", "max_words", "min_words", "must_contain",
             "must_not_contain", "banned_words"):
        return "%s: %s" % (t, _short(spec.get("value")))
    if t == "regex":
        neg = "" if spec.get("should_match", True) else " (must not match)"
        return "regex: %s%s" % (_short(spec.get("pattern", "")), neg)
    if t == "reading_level":
        parts = []
        if "max_grade" in spec:
            parts.append("<= %s" % spec["max_grade"])
        if "min_grade" in spec:
            parts.append(">= %s" % spec["min_grade"])
        return "reading_level: grade " + " and ".join(parts)
    if t == "llm_judge":
        return "llm_judge: %s" % _short(spec.get("rubric", ""), 50)
    return t


_COMMON_KEYS = {"type"}
ALLOWED_KEYS = {
    "max_chars": {"value"}, "min_chars": {"value"}, "max_words": {"value"}, "min_words": {"value"},
    "must_contain": {"value", "case_sensitive"}, "must_not_contain": {"value", "case_sensitive"},
    "banned_words": {"value", "allow"},
    "regex": {"pattern", "should_match"},
    "reading_level": {"max_grade", "min_grade"},
    "json_schema": {"schema"},
    "llm_judge": {"rubric", "pass_threshold"},
}


def suggest(key, known):
    """' (did you mean 'x'?)' for a misspelt key, else ' (allowed: ...)'."""
    close = difflib.get_close_matches(str(key), sorted(known), n=1, cutoff=0.6)
    if close:
        return " (did you mean '%s'?)" % close[0]
    return " (allowed: %s)" % ", ".join(sorted(known))


def validate_spec(spec):
    """Return a list of problems with a check spec (empty = ok)."""
    if not isinstance(spec, dict):
        return ["check must be an object"]
    t = spec.get("type")
    if t not in CHECK_TYPES:
        return ["unknown check type %r (known: %s)" % (t, ", ".join(sorted(CHECK_TYPES)))]
    errs = []
    allowed = _COMMON_KEYS | ALLOWED_KEYS[t]
    for k in spec:
        if k not in allowed:
            errs.append("unknown key '%s' in %s check%s" % (k, t, suggest(k, allowed)))
    v = spec.get("value")
    if t in ("max_chars", "min_chars", "max_words", "min_words"):
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            errs.append("%s needs a non-negative integer 'value'" % t)
    elif t in ("must_contain", "must_not_contain", "banned_words"):
        ok = (isinstance(v, str) and v != "") or (
            isinstance(v, list) and v and all(isinstance(x, str) and x for x in v))
        if not ok:
            errs.append("%s needs 'value' as a non-empty string or list of strings" % t)
        if t == "banned_words" and "allow" in spec:
            a = spec["allow"]
            if not (isinstance(a, list) and all(isinstance(x, str) and x for x in a)):
                errs.append("banned_words 'allow' must be a list of non-empty strings")
    elif t == "regex":
        p = spec.get("pattern")
        if not isinstance(p, str) or not p:
            errs.append("regex needs a 'pattern' string")
        else:
            try:
                re.compile(p)
            except re.error as e:
                errs.append("regex pattern does not compile: %s" % e)
        if "should_match" in spec and not isinstance(spec["should_match"], bool):
            errs.append("regex 'should_match' must be true or false")
    elif t == "reading_level":
        keys = [k for k in ("max_grade", "min_grade") if k in spec]
        if not keys:
            errs.append("reading_level needs 'max_grade' and/or 'min_grade'")
        for k in keys:
            if isinstance(spec[k], bool) or not isinstance(spec[k], (int, float)):
                errs.append("reading_level '%s' must be a number" % k)
    elif t == "json_schema":
        if not isinstance(spec.get("schema"), dict):
            errs.append("json_schema needs a 'schema' object")
        else:
            errs.extend("json_schema: " + p for p in jsonschema_lite.validate_schema(spec["schema"]))
    elif t == "llm_judge":
        if not isinstance(spec.get("rubric"), str) or not spec["rubric"].strip():
            errs.append("llm_judge needs a non-empty 'rubric'")
        th = spec.get("pass_threshold", 4)
        if isinstance(th, bool) or not isinstance(th, int) or not 1 <= th <= 5:
            errs.append("llm_judge 'pass_threshold' must be an integer 1..5")
    if "case_sensitive" in spec and not isinstance(spec["case_sensitive"], bool):
        errs.append("'case_sensitive' must be true or false")
    return errs


def count_syllables(word):
    """Approximate syllables: vowel groups, minus a silent trailing 'e'."""
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return 0
    groups = len(re.findall(r"[aeiouy]+", w))
    if w.endswith("e") and not w.endswith(("le", "ee", "ye")) and groups > 1:
        groups -= 1
    return max(1, groups)


def reading_grade(text):
    """Flesch-Kincaid grade level (approximation; heuristic syllable counts).

    Returns (grade, word_count). Grade = 0.39*words/sentences + 11.8*syllables/words - 15.59.
    """
    words = re.findall(r"[A-Za-z0-9'\u2019-]+", text)
    words = [w for w in words if re.search(r"[A-Za-z0-9]", w)]
    if not words:
        return 0.0, 0
    sentences = max(1, len([s for s in re.split(r"[.!?]+(?:\s|$)", text) if s.strip()]))
    syllables = sum(max(1, count_syllables(w)) for w in words)
    grade = 0.39 * len(words) / sentences + 11.8 * syllables / len(words) - 15.59
    return grade, len(words)


def _safe_label(spec):
    try:
        return check_label(spec)
    except Exception:
        return str(spec.get("type", "?")) if isinstance(spec, dict) else "?"


def _result(spec, passed, detail):
    return {"type": spec["type"], "label": _safe_label(spec), "passed": bool(passed), "detail": detail}


def _as_list(v):
    return v if isinstance(v, list) else [v]


def _values(spec, variables):
    return [render(x, variables) for x in _as_list(spec["value"])]


def run_check(spec, text, variables):
    """Run one deterministic check on already-normalized text.

    Never raises: a crashing check becomes a failed check with a detail message.
    """
    try:
        return _run_check(spec, text, variables)
    except Exception as e:
        t = spec.get("type", "?") if isinstance(spec, dict) else "?"
        return {"type": t, "label": _safe_label(spec), "passed": False,
                "detail": "check crashed: %s: %s" % (type(e).__name__, e)}


def _word_re(phrase):
    """Whole word/phrase pattern: no word character directly before or after.
    A hyphen is not a word character, so it counts as a boundary."""
    return r"(?<!\w)" + re.escape(unicodedata.normalize("NFC", phrase)) + r"(?!\w)"


def _run_check(spec, text, variables):
    t = spec["type"]
    try:
        if t == "max_chars":
            n = char_count(text)
            return _result(spec, n <= spec["value"], "%d chars (max %d)" % (n, spec["value"]))
        if t == "min_chars":
            n = char_count(text)
            return _result(spec, n >= spec["value"], "%d chars (min %d)" % (n, spec["value"]))
        if t == "max_words":
            n = len(text.split())
            return _result(spec, n <= spec["value"], "%d words (max %d)" % (n, spec["value"]))
        if t == "min_words":
            n = len(text.split())
            return _result(spec, n >= spec["value"], "%d words (min %d)" % (n, spec["value"]))
        if t in ("must_contain", "must_not_contain"):
            cs = spec.get("case_sensitive", False)
            hay = text if cs else text.lower()
            vals = _values(spec, variables)
            found = [v for v in vals if (v if cs else v.lower()) in hay]
            if t == "must_contain":
                missing = [v for v in vals if v not in found]
                return _result(spec, not missing,
                               "all present" if not missing else "missing: " + ", ".join(repr(m) for m in missing))
            return _result(spec, not found,
                           "none present" if not found else "found: " + ", ".join(repr(m) for m in found))
        if t == "banned_words":
            vals = _values(spec, variables)
            scan = unicodedata.normalize("NFC", text)
            for a in spec.get("allow", []):
                # blank out allowed phrases first so only the remaining text is scanned
                scan = re.sub(_word_re(a), " ", scan, flags=re.IGNORECASE)
            found = [v for v in vals if re.search(_word_re(v), scan, re.IGNORECASE)]
            return _result(spec, not found,
                           "no banned words" if not found else "banned: " + ", ".join(repr(m) for m in found))
        if t == "regex":
            matched = re.search(spec["pattern"], text) is not None
            want = spec.get("should_match", True)
            return _result(spec, matched == want,
                           "pattern %s (expected %s)" % ("matched" if matched else "did not match",
                                                          "match" if want else "no match"))
        if t == "reading_level":
            grade, nwords = reading_grade(text)
            ok = True
            if "max_grade" in spec and grade > spec["max_grade"]:
                ok = False
            if "min_grade" in spec and grade < spec["min_grade"]:
                ok = False
            detail = "Flesch-Kincaid grade ~%.1f (approximation)" % grade
            if nwords < 3:
                detail += "; note: under 3 words, grade is unreliable"
            return _result(spec, ok, detail)
        if t == "json_schema":
            try:
                data = json.loads(strip_code_fence(text))
            except ValueError as e:
                return _result(spec, False, "output is not valid JSON: %s" % e)
            errs = jsonschema_lite.validate(data, spec["schema"])
            return _result(spec, not errs, "valid against schema" if not errs else "; ".join(errs[:5]))
    except TemplateError as e:
        return _result(spec, False, "template error in check value: %s" % e)
    return _result(spec, False, "unsupported check type %r" % t)
