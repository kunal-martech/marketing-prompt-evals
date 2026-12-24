"""Regression tests for the QA findings (crashes, silent ignores, partial reports, verdicts, escaping)."""
import json
import os
import tempfile
import unicodedata
import unittest
from unittest import mock

from tests import helpers
from tests.test_cli_reports_claude import fake_client, fake_resp, make_results, run_cli
from tests.test_fixes import Scripted, run_with
from promptevals import checks, jsonschema_lite, report, suite as suite_mod
from promptevals.models import ClaudeModel, MockModel, Result
from promptevals.runner import aggregate, compare, family, run_suite

GADS = os.path.join(helpers.SUITES_DIR, "google_ads_headlines.json")


def write_suite(d, data, raw=None, name="s.json"):
    p = os.path.join(d, name)
    if raw is not None:
        with open(p, "wb") as fh:
            fh.write(raw)
    else:
        with open(p, "w") as fh:
            json.dump(data, fh)
    return p


class TestCrashes(unittest.TestCase):
    def test_bad_schema_types_rejected_at_validation(self):
        bad = [{"required": "name"}, {"required": [1]}, {"minLength": "3"}, {"type": "strng"},
               {"maxItems": True}, {"minimum": "1"}, {"properties": {"a": {"type": "nope"}}}]
        for schema in bad:
            errs = checks.validate_spec({"type": "json_schema", "schema": schema})
            self.assertTrue(errs, schema)

    def test_crashing_check_becomes_failed_check(self):
        spec = {"type": "json_schema", "schema": {"minLength": "3"}}   # bypasses validation
        r = checks.run_check(spec, '"abc"', {})
        self.assertFalse(r["passed"])
        self.assertIn("check crashed", r["detail"])
        r = checks.run_check({"type": "max_chars", "value": "x"}, "abc", {})
        self.assertFalse(r["passed"])
        self.assertIn("check crashed", r["detail"])

    def test_main_exits_3_on_unexpected_exception(self):
        from promptevals import cli
        with mock.patch.object(cli, "cmd_validate", side_effect=RuntimeError("kaboom")):
            code, _, err = run_cli(["validate", GADS])
        self.assertEqual(code, 3)
        self.assertIn("kaboom", err)


class TestJsonSchemaKeywords(unittest.TestCase):
    def test_unsupported_keywords_rejected(self):
        for kw, val in [("pattern", "^a"), ("oneOf", []), ("anyOf", []), ("allOf", []), ("$ref", "#/x"),
                        ("format", "email"), ("if", {}), ("then", {})]:
            errs = checks.validate_spec({"type": "json_schema", "schema": {"type": "string", kw: val}})
            self.assertTrue(any("unsupported keyword '%s'" % kw in e for e in errs), kw)

    def test_supported_and_annotations_ok(self):
        schema = {"type": "object", "title": "T", "description": "d", "required": ["a"],
                  "properties": {"a": {"type": ["string", "null"], "maxLength": 5}},
                  "additionalProperties": False}
        self.assertEqual(checks.validate_spec({"type": "json_schema", "schema": schema}), [])

    def test_readme_lists_supported_keywords(self):
        with open(os.path.join(helpers.ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        for kw in jsonschema_lite.SUPPORTED_KEYWORDS:
            self.assertIn("`%s`" % kw, readme)


class TestJudgeErrors(unittest.TestCase):
    JCHECK = [{"type": "llm_judge", "rubric": "ok?"}]

    def test_judge_errors_counted_and_exit_3(self):
        cand = Result(text="tea", model="claude-opus-5-5")
        judge_fail = Result(text="", model="m", error="judge down")
        res = run_with(cand, self.JCHECK, judge_client=Scripted(judge_fail))
        a = res["aggregates"]["A"]
        self.assertEqual((a["judge_calls"], a["judge_errors"]), (2, 2))
        with tempfile.TemporaryDirectory() as d:
            client = Scripted(cand)
            with mock.patch.object(ClaudeModel, "sdk_available", staticmethod(lambda: True)), \
                    mock.patch("promptevals.cli.ClaudeModel") as CM:
                CM.sdk_available = lambda: True
                CM.side_effect = [client, Scripted(judge_fail)]
                p = write_suite(d, helpers.tiny_suite_data(checks=self.JCHECK))
                code, out, err = run_cli(["run", p, "--yes", "--prompt", "A", "--out", d])
        self.assertEqual(code, 3)
        self.assertIn("every judge call failed", err)
        # Err column includes judge errors
        self.assertRegex(out, r"A\s+0/4\s+.*\s4\s+0\s+0\s+0")

    def test_partial_judge_errors_do_not_exit_3(self):
        a = aggregate(run_with(Result(text="tea", model="m"), self.JCHECK,
                               judge_client=Scripted(Result(text="", model="m", error="x")))["samples"])
        self.assertEqual(a["judge_errors"], a["judge_calls"])


class TestPartialReports(unittest.TestCase):
    def _interrupting(self, after, exc):
        inner = MockModel()
        calls = {"n": 0}

        class C:
            mock = True
            model = inner.model

            def generate(self, *a, **k):
                calls["n"] += 1
                if calls["n"] > after:
                    raise exc
                return inner.generate(*a, **k)

            def simulate(self, *a, **k):
                return inner.simulate(*a, **k)
        return C()

    def test_keyboard_interrupt_writes_partial_report_and_jsonl_exit_3(self):
        from promptevals import cli
        with tempfile.TemporaryDirectory() as d:
            c = self._interrupting(3, KeyboardInterrupt())
            with mock.patch.object(cli, "MockModel", side_effect=[c, c]):
                code, out, err = run_cli(["run", GADS, "--mock", "--out", d])
            self.assertEqual(code, 3)
            self.assertIn("PARTIAL REPORT", out)
            files = os.listdir(d)
            self.assertEqual(sorted(os.path.splitext(f)[1] for f in files), [".html", ".json", ".jsonl", ".md"])
            with open(os.path.join(d, [f for f in files if f.endswith(".json")][0])) as fh:
                data = json.load(fh)
            self.assertTrue(data["meta"]["partial"])
            self.assertEqual(len(data["samples"]), 3)
            with open(os.path.join(d, [f for f in files if f.endswith(".jsonl")][0])) as fh:
                lines = [json.loads(x) for x in fh if x.strip()]
            self.assertEqual(len(lines), 3)

    def test_auth_abort_writes_partial_report(self):
        class AuthenticationError(Exception):
            pass
        client, _, _ = fake_client(AuthenticationError("nope"))
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(ClaudeModel, "sdk_available", staticmethod(lambda: True)), \
                mock.patch.object(ClaudeModel, "_get_client", lambda self: client):
            code, _, err = run_cli(["run", GADS, "--yes", "--out", d])
            self.assertEqual(code, 3)
            self.assertEqual(sorted(os.path.splitext(f)[1] for f in os.listdir(d)),
                             [".html", ".json", ".jsonl", ".md"])

    def test_jsonl_has_every_sample_on_normal_run(self):
        with tempfile.TemporaryDirectory() as d:
            code, _, _ = run_cli(["run", GADS, "--mock", "--out", d])
            self.assertEqual(code, 0)
            jl = [f for f in os.listdir(d) if f.endswith(".jsonl")][0]
            with open(os.path.join(d, jl)) as fh:
                self.assertEqual(len([x for x in fh if x.strip()]), 30)


class TestDeclinedPrompt(unittest.TestCase):
    def test_declined_exits_2(self):
        client, beta, _ = fake_client(fake_resp())
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(ClaudeModel, "sdk_available", staticmethod(lambda: True)), \
                mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch("builtins.input", return_value="n"):
            code, out, _ = run_cli(["run", GADS, "--out", d])
        self.assertEqual(code, 2)
        self.assertIn("aborted", out)
        self.assertEqual(beta, [])


class TestBOM(unittest.TestCase):
    def test_bom_suite_loads(self):
        with tempfile.TemporaryDirectory() as d:
            raw = b"\xef\xbb\xbf" + json.dumps(helpers.tiny_suite_data()).encode("utf-8")
            p = write_suite(d, None, raw=raw)
            self.assertEqual(suite_mod.load_suite(p).name, "Tiny")
            self.assertEqual(run_cli(["validate", p])[0], 0)


class TestUnknownKeys(unittest.TestCase):
    def test_top_level_case_and_check_keys(self):
        data = helpers.tiny_suite_data(sample=3)
        data["cases"][0]["varz"] = {}
        data["checks"] = [{"type": "max_chars", "valeu": 5, "value": 5}]
        errs = suite_mod.validate_data(data)
        text = "\n".join(errs)
        self.assertIn("unknown top-level key 'sample' (did you mean 'samples'?)", text)
        self.assertIn("unknown key 'varz' (did you mean 'vars'?)", text)
        self.assertIn("unknown key 'valeu' in max_chars check (did you mean 'value'?)", text)

    def test_unknown_key_without_close_match_lists_allowed(self):
        errs = suite_mod.validate_data(helpers.tiny_suite_data(zzzzzz=1))
        self.assertTrue(any("allowed:" in e for e in errs))

    def test_example_suites_still_valid(self):
        for f in os.listdir(helpers.SUITES_DIR):
            suite_mod.load_suite(os.path.join(helpers.SUITES_DIR, f))


class TestCheckKeys(unittest.TestCase):
    def test_same_truncated_label_stays_separate(self):
        long_a = "x" * 60 + "A"
        long_b = "x" * 60 + "B"
        specs = [{"type": "must_contain", "value": long_a}, {"type": "must_contain", "value": long_b}]
        self.assertEqual(checks.check_label(specs[0]), checks.check_label(specs[1]))
        res = run_with(Result(text="tea", model="claude-opus-5-5"), specs)
        pc = res["aggregates"]["A"]["per_check"]
        self.assertEqual(len(pc), 2)
        res["generated_at"] = "x"
        head, rows = report._check_rows(res)
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0][0], rows[1][0])


class TestVerdict(unittest.TestCase):
    @staticmethod
    def agg(p, n, cases):
        per = n // cases
        return {"n": n, "passed": p, "pass_rate": p / n,
                "ci95": __import__("promptevals.runner", fromlist=["x"]).wilson_interval(p, n),
                "per_check": {},
                "per_case": {"c%d" % i: {"n": per, "passed": 0, "rate": 1.0 if i < p // per else 0.0}
                             for i in range(cases)}}

    def test_too_few_cases_is_inconclusive(self):
        c = compare({"A": self.agg(0, 40, 4), "B": self.agg(40, 40, 4)}, "A", "B")
        self.assertEqual(c["verdict"], "inconclusive")
        self.assertEqual(c["n_cases"], 4)
        text = report._verdict_text(c)
        self.assertIn("inconclusive (too few cases)", text)
        self.assertIn("4 cases", text)

    def test_five_cases_can_win_and_shows_case_count(self):
        c = compare({"A": self.agg(0, 50, 5), "B": self.agg(50, 50, 5)}, "A", "B")
        self.assertEqual(c["verdict"], "B")
        self.assertIn("5 cases", report._verdict_text(c))

    def test_paired_counts(self):
        c = compare({"A": self.agg(0, 50, 5), "B": self.agg(50, 50, 5)}, "A", "B")
        self.assertEqual(c["paired"], {"b_better": 5, "a_better": 0, "same": 0})

    def test_readme_documents_non_independence(self):
        with open(os.path.join(helpers.ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("not independent", readme)
        self.assertIn("optimistic", readme)


class TestFailUnder(unittest.TestCase):
    def test_default_gates_every_prompt_and_prompt_flag(self):
        with tempfile.TemporaryDirectory() as d:
            code, _, err = run_cli(["run", GADS, "--mock", "--out", d, "--fail-under", "0.3"])
            self.assertEqual(code, 1)
            self.assertIn("prompt A", err)
            self.assertEqual(run_cli(["run", GADS, "--mock", "--out", d, "--fail-under", "0.3",
                                      "--fail-under-prompt", "B"])[0], 0)
            self.assertEqual(run_cli(["run", GADS, "--mock", "--out", d, "--fail-under", "0.3",
                                      "--fail-under-prompt", "A"])[0], 1)

    def test_fail_under_prompt_validation(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run_cli(["run", GADS, "--mock", "--out", d, "--fail-under-prompt", "B"])[0], 2)
            self.assertEqual(run_cli(["run", GADS, "--mock", "--out", d, "--fail-under", "0.5",
                                      "--fail-under-prompt", "Z"])[0], 2)

    def test_three_prompts_note(self):
        data = helpers.tiny_suite_data()
        data["prompts"]["C"] = "Write a third line about {product}."
        s = suite_mod.Suite(data)
        m = MockModel()
        res = run_suite(s, m, m, prompt_names=["A", "B", "C"], samples=1, effort="low", max_tokens=50,
                        model_name="x", judge_model_name="x", mock=True)
        self.assertIsNone(res["comparison"])
        self.assertEqual(res["meta"]["comparison_note"], "comparison shown only for 2 prompts")
        with tempfile.TemporaryDirectory() as d:
            p = write_suite(d, data)
            code, out, _ = run_cli(["run", p, "--mock", "--out", d])
        self.assertIn("comparison shown only for 2 prompts", out)

    def test_readme_documents_gating(self):
        with open(os.path.join(helpers.ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("--fail-under-prompt", readme)
        self.assertIn("EVERY prompt", readme)


class TestSelfPreference(unittest.TestCase):
    def test_family_strips_date_suffix(self):
        self.assertEqual(family("claude-opus-5-5-20261105"), "claude-opus-5-5")
        self.assertEqual(family("claude-opus-5-5-2026-11-05"), "claude-opus-5-5")
        self.assertEqual(family("claude-opus-5-5"), "claude-opus-5-5")

    def _res(self, model, judge, with_judge=True):
        data = helpers.tiny_suite_data(checks=[{"type": "max_chars", "value": 20}] +
                                       ([{"type": "llm_judge", "rubric": "ok?"}] if with_judge else []))
        m = MockModel()
        return run_suite(suite_mod.Suite(data), m, m, prompt_names=["A"], samples=1, effort="low",
                         max_tokens=50, model_name=model, judge_model_name=judge, mock=True)

    def test_dated_variant_same_family_noted(self):
        self.assertIsNotNone(self._res("claude-opus-5-5", "claude-opus-5-5-20261105")["meta"]["judge_note"])

    def test_different_family_no_note(self):
        self.assertIsNone(self._res("claude-opus-5-5", "claude-sonnet-5-5")["meta"]["judge_note"])

    def test_no_note_without_llm_judge(self):
        self.assertIsNone(self._res("claude-opus-5-5", "claude-opus-5-5", with_judge=False)["meta"]["judge_note"])

    def test_readme_documents_judge_limits(self):
        with open(os.path.join(helpers.ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("single judge sample", readme)
        self.assertIn("calibration", readme)


class TestMarkdownEscaping(unittest.TestCase):
    def test_link_image_emphasis_neutralised(self):
        evil = "[click](http://evil.example) ![x](http://evil.example/a.png) *b* _i_ `c`"
        res = make_results(evil)
        res["generated_at"] = "x"
        md = report.to_markdown(res)
        self.assertNotIn("[click](", md)
        self.assertNotIn("![x](", md)
        self.assertIn("\\[click\\]\\(http://evil.example\\)", md)
        self.assertIn("\\!\\[x\\]", md)
        self.assertIn("\\*b\\*", md)
        self.assertIn("\\`c\\`", md)

    def test_backslash_escaped_first(self):
        self.assertEqual(report.md_text("\\*"), "\\\\\\*")


class TestReportFilesExclusive(unittest.TestCase):
    def test_existing_file_not_overwritten_next_suffix_used(self):
        class FixedNow:
            @staticmethod
            def strftime(f):
                return "20260101T000000Z" if "T" in f else "2026-01-01 00:00:00 UTC"
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(report, "make_stamp", return_value=FixedNow):
                res = make_results()
                slug = report.slugify(res["meta"]["suite"])
                existing = os.path.join(d, "%s-20260101T000000Z.json" % slug)
                with open(existing, "w") as fh:
                    fh.write("KEEP")
                paths = report.write_reports(res, d)
            with open(existing) as fh:
                self.assertEqual(fh.read(), "KEEP")
            self.assertTrue(all("-2." in p for p in paths.values()), paths)
            self.assertEqual(len(os.listdir(d)), 4)  # existing + 3 new, no half-written leftovers


class TestNormalizeQuotes(unittest.TestCase):
    def test_inner_quote_keeps_outer(self):
        self.assertEqual(checks.normalize_output('"Buy now" and "save"'), '"Buy now" and "save"')
        self.assertEqual(checks.normalize_output("'a' or 'b'"), "'a' or 'b'")
        self.assertEqual(checks.normalize_output('"Hello"'), "Hello")
        self.assertEqual(checks.normalize_output("“Hello”"), "Hello")
        self.assertEqual(checks.normalize_output('"It\'s fine"'), "It's fine")


class TestRefusedAndTruncated(unittest.TestCase):
    def test_refused_skips_deterministic_checks_and_counts(self):
        ref = Result(text="", model="m", refusal=True, stop_reason="refusal")
        res = run_with(ref, [{"type": "max_chars", "value": 50}, {"type": "min_chars", "value": 1}])
        r = res["samples"][0]
        self.assertEqual([c["type"] for c in r["checks"]], ["output_ok"])
        self.assertFalse(r["passed"])
        self.assertEqual(res["aggregates"]["A"]["refused"], 2)
        res["generated_at"] = "x"
        self.assertIn("Refused", report.to_markdown(res))
        code, out, _ = run_cli(["validate", GADS])
        # CLI summary column
        from promptevals import cli
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli._print_summary(res, {})
        self.assertIn("Refused", buf.getvalue())

    def test_judge_skipped_when_truncated(self):
        trunc = Result(text="partial", model="m", truncated=True, stop_reason="max_tokens")

        class NeverCalled(Scripted):
            def generate(self, *a, **k):
                raise AssertionError("judge must not be called")
        res = run_with(trunc, [{"type": "llm_judge", "rubric": "ok?"}], judge_client=NeverCalled(trunc))
        j = [c for c in res["samples"][0]["checks"] if c["type"] == "llm_judge"][0]
        self.assertFalse(j["passed"])
        self.assertIn("truncated", j["detail"])


class TestStopReasons(unittest.TestCase):
    def test_incomplete_stop_reasons_are_errors(self):
        for stop in ("pause_turn", "model_context_window_exceeded", "tool_use"):
            r = ClaudeModel(client=fake_client(fake_resp(stop=stop))[0]).generate("", "p")
            self.assertIsNotNone(r.error, stop)
            self.assertIn(stop, r.error)

    def test_complete_stop_reasons_ok(self):
        for stop in ("end_turn", "stop_sequence"):
            r = ClaudeModel(client=fake_client(fake_resp(stop=stop))[0]).generate("", "p")
            self.assertIsNone(r.error, stop)

    def test_errored_sample_counted(self):
        res = run_with(Result(text="", model="m", error="incomplete response (stop_reason=pause_turn)"))
        self.assertEqual(res["aggregates"]["A"]["errors"], 2)


class TestNFC(unittest.TestCase):
    def test_decomposed_counts_as_composed(self):
        decomposed = unicodedata.normalize("NFD", "café")   # 5 code points before NFC
        self.assertEqual(len(decomposed), 5)
        r = checks.run_check({"type": "max_chars", "value": 4}, decomposed, {})
        self.assertTrue(r["passed"], r["detail"])
        r = checks.run_check({"type": "min_chars", "value": 5}, decomposed, {})
        self.assertFalse(r["passed"])

    def test_readme_documents_code_points(self):
        with open(os.path.join(helpers.ROOT, "README.md"), encoding="utf-8") as fh:
            self.assertIn("code points", fh.read())


if __name__ == "__main__":
    unittest.main()
