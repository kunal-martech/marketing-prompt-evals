import unittest

from tests import helpers  # noqa: F401
from promptevals import checks, jsonschema_lite
from promptevals.checks import run_check


def r(spec, text, v=None):
    return run_check(spec, text, v or {})


class TestChecks(unittest.TestCase):
    def test_max_chars(self):
        self.assertTrue(r({"type": "max_chars", "value": 5}, "12345")["passed"])
        self.assertFalse(r({"type": "max_chars", "value": 5}, "123456")["passed"])

    def test_min_chars(self):
        self.assertTrue(r({"type": "min_chars", "value": 3}, "abc")["passed"])
        self.assertFalse(r({"type": "min_chars", "value": 3}, "ab")["passed"])

    def test_word_counts(self):
        self.assertTrue(r({"type": "max_words", "value": 3}, "a b c")["passed"])
        self.assertFalse(r({"type": "max_words", "value": 2}, "a b c")["passed"])
        self.assertTrue(r({"type": "min_words", "value": 2}, "a b")["passed"])
        self.assertFalse(r({"type": "min_words", "value": 2}, "a")["passed"])

    def test_must_contain_templated_case_insensitive(self):
        spec = {"type": "must_contain", "value": "{kw}"}
        self.assertTrue(r(spec, "Cozy DOG BED here", {"kw": "dog bed"})["passed"])
        self.assertFalse(r(spec, "cozy cat bed", {"kw": "dog bed"})["passed"])
        cs = {"type": "must_contain", "value": "Dog", "case_sensitive": True}
        self.assertFalse(r(cs, "dog")["passed"])

    def test_must_contain_list_requires_all(self):
        spec = {"type": "must_contain", "value": ["a", "b"]}
        self.assertTrue(r(spec, "a b")["passed"])
        self.assertFalse(r(spec, "a only")["passed"])

    def test_must_contain_missing_template_var_fails_cleanly(self):
        res = r({"type": "must_contain", "value": "{nope}"}, "x")
        self.assertFalse(res["passed"])
        self.assertIn("nope", res["detail"])

    def test_must_not_contain(self):
        spec = {"type": "must_not_contain", "value": ["free", "guarantee"]}
        self.assertTrue(r(spec, "a lovely thing")["passed"])
        self.assertFalse(r(spec, "Totally FREE")["passed"])

    def test_banned_words_whole_word(self):
        spec = {"type": "banned_words", "value": ["best", "#1"]}
        self.assertTrue(r(spec, "Bestow honour")["passed"])  # not a whole word
        self.assertFalse(r(spec, "The best bed")["passed"])
        self.assertFalse(r(spec, "We are #1 today")["passed"])

    def test_banned_words_free_shipping_caught(self):
        spec = {"type": "banned_words", "value": ["free"]}
        self.assertFalse(r(spec, "Free shipping on all orders")["passed"])
        self.assertFalse(r(spec, "FREE shipping")["passed"])

    def test_banned_words_freedom_not_caught(self):
        spec = {"type": "banned_words", "value": ["free"]}
        for t in ("Freedom to roam", "carefree days", "freebie"):
            self.assertTrue(r(spec, t)["passed"], t)

    def test_banned_words_hyphen_is_boundary(self):
        # Reproduces the real-run failure: "Grain-Free" puppy food tripped the banned word "free".
        spec = {"type": "banned_words", "value": ["free"]}
        self.assertFalse(r(spec, "Grain-Free puppy food")["passed"])
        self.assertFalse(r(spec, "free-range eggs")["passed"])

    def test_banned_words_allowlist(self):
        spec = {"type": "banned_words", "value": ["free"], "allow": ["grain-free"]}
        self.assertTrue(r(spec, "Grain-Free puppy food")["passed"])
        self.assertTrue(r(spec, "GRAIN-FREE puppy food")["passed"])
        # allowed compound does not excuse a separate banned use
        self.assertFalse(r(spec, "Grain-Free puppy food, free shipping")["passed"])
        # allow entry is whole-phrase too
        self.assertFalse(r(spec, "Non-grain-free-ish free")["passed"])

    def test_banned_words_allow_validation(self):
        ok = {"type": "banned_words", "value": "free", "allow": ["grain-free"]}
        self.assertEqual(checks.validate_spec(ok), [])
        for bad in ("grain-free", [""], [1]):
            self.assertTrue(checks.validate_spec(
                {"type": "banned_words", "value": "free", "allow": bad}))

    def test_banned_words_multiword_phrase(self):
        spec = {"type": "banned_words", "value": ["risk free", "money back"]}
        self.assertFalse(r(spec, "Try it Risk Free today")["passed"])
        self.assertFalse(r(spec, "A money back promise")["passed"])
        self.assertTrue(r(spec, "Risk-averse, free and money")["passed"])
        self.assertTrue(r(spec, "risk freedom")["passed"])

    def test_banned_words_unicode_and_punctuation(self):
        spec = {"type": "banned_words", "value": ["Müller", "free", "#1"]}
        self.assertFalse(r(spec, "by MÜLLER & Sons")["passed"])
        self.assertFalse(r(spec, "Mu\u0308ller decomposed")["passed"])  # NFC-normalised
        self.assertTrue(r(spec, "Müllerei")["passed"])
        self.assertFalse(r(spec, "Totally free!")["passed"])
        self.assertFalse(r(spec, '"Free," she said')["passed"])
        self.assertFalse(r(spec, "free\u2014really")["passed"])  # em dash boundary
        self.assertFalse(r(spec, "We are #1!")["passed"])
        self.assertTrue(r(spec, "frée café")["passed"])

    def test_regex(self):
        spec = {"type": "regex", "pattern": "^[^\\n]+$"}
        self.assertTrue(r(spec, "one line")["passed"])
        self.assertFalse(r(spec, "two\nlines")["passed"])
        neg = {"type": "regex", "pattern": "\\d", "should_match": False}
        self.assertTrue(r(neg, "no digits")["passed"])
        self.assertFalse(r(neg, "has 1 digit")["passed"])

    def test_reading_level_sanity(self):
        easy, _ = checks.reading_grade("The cat sat on the mat. The dog ran to the park.")
        hard, _ = checks.reading_grade(
            "Comprehensive organizational infrastructure necessitates multidisciplinary "
            "collaboration notwithstanding considerable bureaucratic complexity.")
        self.assertLess(easy, 4)
        self.assertGreater(hard, 14)
        self.assertTrue(r({"type": "reading_level", "max_grade": 8}, "The cat sat on the mat.")["passed"])
        self.assertFalse(r({"type": "reading_level", "max_grade": 8},
                           "Multidisciplinary organizational infrastructure necessitates collaboration.")["passed"])

    def test_reading_level_short_text_note(self):
        res = r({"type": "reading_level", "max_grade": 8}, "Hello")
        self.assertIn("under 3 words", res["detail"])

    def test_json_schema_check(self):
        schema = {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "maxLength": 5}}}
        spec = {"type": "json_schema", "schema": schema}
        self.assertTrue(r(spec, '{"text": "hi"}')["passed"])
        self.assertFalse(r(spec, '{"text": "too long"}')["passed"])
        bad = r(spec, "not json")
        self.assertFalse(bad["passed"])
        self.assertIn("not valid JSON", bad["detail"])

    def test_normalize_output(self):
        self.assertEqual(checks.normalize_output('  "Hello there"\n'), "Hello there")
        self.assertEqual(checks.normalize_output("“Hi”"), "Hi")
        self.assertEqual(checks.normalize_output("it's"), "it's")

    def test_validate_spec_errors(self):
        self.assertTrue(checks.validate_spec({"type": "nope"}))
        self.assertTrue(checks.validate_spec({"type": "max_chars"}))
        self.assertTrue(checks.validate_spec({"type": "regex", "pattern": "("}))
        self.assertTrue(checks.validate_spec({"type": "llm_judge", "rubric": "x", "pass_threshold": 9}))
        self.assertEqual(checks.validate_spec({"type": "max_chars", "value": 3}), [])


class TestJsonSchemaLite(unittest.TestCase):
    def test_types_and_required(self):
        s = {"type": "object", "required": ["a"], "properties": {"a": {"type": "integer"}},
             "additionalProperties": False}
        self.assertEqual(jsonschema_lite.validate({"a": 1}, s), [])
        self.assertTrue(jsonschema_lite.validate({}, s))
        self.assertTrue(jsonschema_lite.validate({"a": "x"}, s))
        self.assertTrue(jsonschema_lite.validate({"a": 1, "b": 2}, s))
        self.assertTrue(jsonschema_lite.validate({"a": True}, s))  # bool is not integer

    def test_enum_range_array(self):
        self.assertTrue(jsonschema_lite.validate("z", {"enum": ["a", "b"]}))
        self.assertEqual(jsonschema_lite.validate("a", {"enum": ["a", "b"]}), [])
        self.assertTrue(jsonschema_lite.validate(11, {"type": "number", "maximum": 10}))
        self.assertTrue(jsonschema_lite.validate(1, {"type": "number", "minimum": 2}))
        arr = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 2}
        self.assertEqual(jsonschema_lite.validate(["a"], arr), [])
        self.assertTrue(jsonschema_lite.validate([], arr))
        self.assertTrue(jsonschema_lite.validate(["a", "b", "c"], arr))
        self.assertTrue(jsonschema_lite.validate([1], arr))
        self.assertTrue(jsonschema_lite.validate("ab", {"type": "string", "minLength": 3}))
        self.assertEqual(jsonschema_lite.validate(None, {"type": "null"}), [])


if __name__ == "__main__":
    unittest.main()
