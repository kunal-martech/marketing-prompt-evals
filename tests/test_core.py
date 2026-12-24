import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from tests import helpers
from promptevals import judge, pricing, suite as suite_mod
from promptevals.models import MockModel
from promptevals.runner import aggregate, compare, percentile, run_suite, wilson_interval
from promptevals.templating import TemplateError, placeholders, render


class TestTemplating(unittest.TestCase):
    def test_render(self):
        self.assertEqual(render("Hi {name}!", {"name": "Bo"}), "Hi Bo!")

    def test_missing_var_lists_names(self):
        with self.assertRaises(TemplateError) as cm:
            render("{a} and {b}", {"a": 1})
        self.assertIn("b", str(cm.exception))

    def test_other_braces_untouched(self):
        t = 'JSON: {"a": 1} regex x{2,3} {} {not valid} {name}'
        self.assertEqual(render(t, {"name": "N"}), 'JSON: {"a": 1} regex x{2,3} {} {not valid} N')

    def test_single_pass(self):
        self.assertEqual(render("{a}", {"a": "{b}", "b": "X"}), "{b}")
        self.assertEqual(placeholders("{a}{a}{b}"), ["a", "b"])


class TestSuiteValidation(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(suite_mod.validate_data(helpers.tiny_suite_data()), [])

    def test_errors(self):
        cases = {
            "prompts": {"prompts": {}},
            "cases": {"cases": []},
            "unknown check": {"checks": [{"type": "bogus"}]},
            "undefined variable": {"prompts": {"A": "Hello {missingvar}"}},
            "duplicate": {"cases": [{"id": "x", "vars": {"product": "p"}}, {"id": "x", "vars": {"product": "p"}}]},
            "effort": {"effort": "turbo"},
            "no checks": {"checks": []},
        }
        for needle, over in cases.items():
            errs = suite_mod.validate_data(helpers.tiny_suite_data(**over))
            self.assertTrue(any(needle in e for e in errs), (needle, errs))

    def test_load_errors(self):
        with tempfile.TemporaryDirectory() as d:
            bad = os.path.join(d, "bad.json")
            with open(bad, "w") as fh:
                fh.write("{not json")
            with self.assertRaises(suite_mod.SuiteError):
                suite_mod.load_suite(bad)
            with self.assertRaises(suite_mod.SuiteError):
                suite_mod.load_suite(os.path.join(d, "missing.json"))

    def test_yaml_without_pyyaml_message(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.yaml")
            with open(p, "w") as fh:
                fh.write("name: x")
            with mock.patch.dict(sys.modules, {"yaml": None}), \
                    self.assertRaises(suite_mod.SuiteError) as cm:
                suite_mod.load_suite(p)
            self.assertIn("pip install pyyaml", str(cm.exception))

    def test_example_suites_load(self):
        for f in sorted(os.listdir(helpers.SUITES_DIR)):
            s = suite_mod.load_suite(os.path.join(helpers.SUITES_DIR, f))
            self.assertEqual(sorted(s.prompts), ["A", "B"])
            self.assertTrue(4 <= len(s.cases) <= 6)


class TestMock(unittest.TestCase):
    PROMPT_B = "Product: dog bed\nBrand: Brightpaw\nWrite ONE Google Ads headline, max 30 characters. Return only the headline."

    def test_deterministic(self):
        m = MockModel()
        a = m.generate("", self.PROMPT_B, sample_index=1)
        b = MockModel().generate("", self.PROMPT_B, sample_index=1)
        self.assertEqual((a.text, a.latency_ms, a.output_tokens), (b.text, b.latency_ms, b.output_tokens))
        self.assertTrue(a.mock)

    def test_seed_changes_output_somewhere(self):
        outs = {MockModel(seed=s).generate("", self.PROMPT_B, sample_index=0).text for s in range(30)}
        self.assertGreater(len(outs), 1)

    def test_reacts_to_char_limit(self):
        m = MockModel()
        limited = [m.generate("", self.PROMPT_B, sample_index=i).text for i in range(40)]
        short = [t for t in limited if len(t.strip('"')) <= 30]
        self.assertGreater(len(short), 28)  # ~85% respect the limit
        vague = "Write a Google Ads headline for dog bed by Brightpaw."
        unlimited = [m.generate("", vague, sample_index=i).text for i in range(40)]
        long_ = [t for t in unlimited if len(t) > 30]
        self.assertGreater(len(long_), 28)

    def test_tokens_estimated(self):
        r = MockModel().generate("", "x" * 40, sample_index=0)
        self.assertEqual(r.input_tokens, 10)
        self.assertTrue(300 <= r.latency_ms <= 900)

    def test_json_mode(self):
        outs = [MockModel().generate("", "Brand: X\nProduct: tea\nReturn JSON only.", sample_index=i).text
                for i in range(20)]
        parsed = 0
        for t in outs:
            try:
                json.loads(t)
                parsed += 1
            except ValueError:
                pass
        self.assertGreater(parsed, 10)


class TestPricing(unittest.TestCase):
    def test_basic_cost(self):
        self.assertAlmostEqual(pricing.cost("claude-opus-5-5", 1_000_000, 1_000_000), 24.0)

    def test_cache_math(self):
        c = pricing.cost("claude-opus-5-5", 0, 0, cache_write_tokens=1_000_000, cache_read_tokens=1_000_000)
        self.assertAlmostEqual(c, 4.0 * 1.25 + 4.0 * 0.05)
        c2 = pricing.cost("claude-sonnet-4-6", 0, 0, cache_read_tokens=1_000_000)
        self.assertAlmostEqual(c2, 3.0 * 0.1)
        c3 = pricing.cost("claude-fable-5-2", 0, 0, cache_read_tokens=1_000_000)
        self.assertAlmostEqual(c3, 8.0 * 0.025)

    def test_unknown_and_override(self):
        self.assertIsNone(pricing.cost("mystery-model", 10, 10))
        self.assertAlmostEqual(pricing.cost("mystery-model", 1_000_000, 0, price_in=2, price_out=3), 2.0)

    def test_dated_model_id(self):
        self.assertEqual(pricing.resolve_model("claude-opus-5-5-20261101"), "claude-opus-5-5")
        self.assertIsNone(pricing.resolve_model("claude-opus-5-1"))
        self.assertIn("2026-11-03", pricing.PRICE_SOURCE)


class TestStats(unittest.TestCase):
    def test_wilson(self):
        lo, hi = wilson_interval(8, 10)
        self.assertAlmostEqual(lo, 0.4902, places=3)
        self.assertAlmostEqual(hi, 0.9433, places=3)
        self.assertEqual(wilson_interval(0, 10)[0], 0.0)
        self.assertIsNone(wilson_interval(0, 0))

    def test_percentile(self):
        self.assertEqual(percentile([1, 2, 3, 4, 5], 50), 3.0)
        self.assertAlmostEqual(percentile([0, 10], 95), 9.5)
        self.assertIsNone(percentile([], 50))


class TestJudgeMock(unittest.TestCase):
    def test_mock_score_range_and_prefix(self):
        specs = [{"type": "max_chars", "value": 30}]
        good, reason = judge.mock_score("Cozy dog bed", specs, {"keyword": "dog bed"})
        self.assertEqual(good, 5)
        self.assertTrue(reason.startswith("[mock judge]"))
        bad, _ = judge.mock_score("Best amazing thing ever!!! " * 3, specs, {"keyword": "dog bed"})
        self.assertEqual(bad, 1)

    def test_parse_judge_json(self):
        self.assertEqual(judge.parse_judge_json('{"score": 4, "reason": "ok"}'), (4, "ok", None))
        for bad in ('{"score": 7, "reason": "x"}', '{"score": "4", "reason": "x"}', "nope",
                    '{"score": 4}', '{"score": true, "reason": "x"}'):
            self.assertIsNotNone(judge.parse_judge_json(bad)[2])

    def test_template_verbatim_has_placeholders(self):
        for name in ("{rubric}", "{task}", "{output}"):
            self.assertIn(name, judge.JUDGE_TEMPLATE)


class TestRunner(unittest.TestCase):
    def _run(self, **over):
        s = suite_mod.Suite(helpers.tiny_suite_data(**over))
        m = MockModel("claude-opus-5-5")
        return s, run_suite(s, m, m, prompt_names=["A", "B"], samples=s.samples, effort="low",
                            max_tokens=500, model_name="claude-opus-5-5",
                            judge_model_name="claude-opus-5-5", mock=True)

    def test_aggregation_counts(self):
        s, res = self._run()
        self.assertEqual(len(res["samples"]), 2 * 2 * 2)
        for p in ("A", "B"):
            a = res["aggregates"][p]
            self.assertEqual(a["n"], 4)
            self.assertEqual(sum(c["n"] for c in a["per_case"].values()), 4)
            self.assertEqual(a["passed"], sum(1 for r in res["samples"] if r["prompt"] == p and r["passed"]))
            self.assertAlmostEqual(a["pass_rate"], a["passed"] / 4)
            self.assertEqual(a["errors"], 0)
            self.assertIsNotNone(a["cost_total"])

    def test_ab_delta_and_note(self):
        s, res = self._run()
        cmp_ = res["comparison"]
        self.assertAlmostEqual(cmp_["delta_pass_rate"],
                               res["aggregates"]["B"]["pass_rate"] - res["aggregates"]["A"]["pass_rate"])
        self.assertIn("noise", cmp_["note"])
        self.assertEqual(cmp_["verdict"], "inconclusive")  # n=4 is small

    def test_compare_verdicts(self):
        def agg(p, n):
            return {"n": n, "passed": p, "pass_rate": p / n, "ci95": wilson_interval(p, n), "per_check": {},
                    "per_case": {"c%d" % i: {"n": n // 6, "passed": 0, "rate": 0.0} for i in range(6)}}
        self.assertEqual(compare({"A": agg(5, 20), "B": agg(5, 20)}, "A", "B")["verdict"], "tie")
        self.assertEqual(compare({"A": agg(1, 30), "B": agg(25, 30)}, "A", "B")["verdict"], "B")
        self.assertEqual(compare({"A": agg(10, 20), "B": agg(12, 20)}, "A", "B")["verdict"], "inconclusive")

    def test_error_samples_counted(self):
        class Boom:
            mock = False
            model = "claude-opus-5-5"

            def generate(self, *a, **k):
                from promptevals.models import Result
                return Result(text="", error="boom", model="claude-opus-5-5")
        s = suite_mod.Suite(helpers.tiny_suite_data())
        res = run_suite(s, Boom(), Boom(), prompt_names=["A"], samples=1, effort="low", max_tokens=10,
                        model_name="claude-opus-5-5", judge_model_name="claude-opus-5-5", mock=False)
        self.assertEqual(res["aggregates"]["A"]["errors"], 2)
        self.assertEqual(res["aggregates"]["A"]["passed"], 0)

    def test_unknown_price_gives_none_cost(self):
        s = suite_mod.Suite(helpers.tiny_suite_data())
        m = MockModel("mystery-model")
        res = run_suite(s, m, m, prompt_names=["A"], samples=1, effort="low", max_tokens=10,
                        model_name="mystery-model", judge_model_name="mystery-model", mock=True)
        self.assertIsNone(res["aggregates"]["A"]["cost_total"])

    def test_raw_and_clean_output_kept(self):
        s, res = self._run()
        for r in res["samples"]:
            self.assertEqual(r["output"], r["output"].strip())
            self.assertIn("raw_output", r)

    def test_judge_prompt_stored(self):
        s, res = self._run(checks=[{"type": "llm_judge", "rubric": "Is it nice?"}])
        j = res["samples"][0]["checks"][0]["judge"]
        self.assertIn("RUBRIC:\nIs it nice?", j["prompt"])
        self.assertTrue(j["reason"].startswith("[mock judge]"))


if __name__ == "__main__":
    unittest.main()
