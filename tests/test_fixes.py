import contextlib
import io
import json
import os
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests import helpers
from tests.test_cli_reports_claude import fake_client, fake_resp, make_results, run_cli
from promptevals import checks, judge, report, suite as suite_mod
from promptevals.models import ClaudeModel, MockModel, Result, redact, AUTH_MESSAGE
from promptevals.runner import AuthAbort, run_suite


class Scripted:
    """Candidate client returning a fixed Result."""
    mock = False
    model = "claude-opus-5-5"

    def __init__(self, result):
        self.result = result

    def generate(self, *a, **k):
        return self.result


def run_with(result, checks_=None, judge_client=None, **over):
    data = helpers.tiny_suite_data(checks=checks_ or [{"type": "max_chars", "value": 50}], **over)
    s = suite_mod.Suite(data)
    return run_suite(s, Scripted(result), judge_client or Scripted(result), prompt_names=["A"], samples=1,
                     effort="low", max_tokens=50, model_name="claude-opus-5-5",
                     judge_model_name="claude-opus-5-5", mock=False)


class TestTruncatedEmpty(unittest.TestCase):
    def test_truncated_fails_with_reason(self):
        res = run_with(Result(text="short", model="claude-opus-5-5", stop_reason="max_tokens", truncated=True))
        r = res["samples"][0]
        self.assertFalse(r["passed"])
        self.assertEqual(r["checks"][0]["label"], "output_ok")
        self.assertIn("truncated at max_tokens", r["checks"][0]["detail"])
        self.assertEqual(res["aggregates"]["A"]["truncated"], 2)

    def test_empty_fails(self):
        res = run_with(Result(text="  \n", model="claude-opus-5-5"), checks_=[{"type": "regex", "pattern": ".*"}])
        r = res["samples"][0]
        self.assertFalse(r["passed"])
        self.assertIn("empty output", [c["detail"] for c in r["checks"]])

    def test_default_max_tokens(self):
        self.assertEqual(suite_mod.Suite(helpers.tiny_suite_data()).max_tokens, 4000)
        s = suite_mod.Suite(helpers.tiny_suite_data())
        self.assertEqual((s.judge_max_tokens, s.judge_effort), (4000, "low"))


class TestJudgeFixes(unittest.TestCase):
    JCHECK = [{"type": "llm_judge", "rubric": "Mentions {product}?"}]

    def test_skip_when_empty_or_refused(self):
        for res in (Result(text="", model="m"), Result(text="", model="m", refusal=True, stop_reason="refusal")):
            out = run_with(res, checks_=self.JCHECK)["samples"][0]["checks"]
            if res.refusal:   # refusals skip every check; only output_ok remains
                self.assertEqual([c["type"] for c in out], ["output_ok"])
                self.assertIn("refused", out[0]["detail"])
                continue
            j = [c for c in out if c["type"] == "llm_judge"][0]
            self.assertFalse(j["passed"])
            self.assertIn("skipped: candidate output", j["detail"])

    def test_judge_truncation_and_refusal_messages(self):
        cand = Result(text="tea", model="claude-opus-5-5")
        trunc = Result(text='{"score": 4', model="m", truncated=True, stop_reason="max_tokens")
        j = run_with(cand, self.JCHECK, judge_client=Scripted(trunc))["samples"][0]["checks"][-1]
        self.assertFalse(j["passed"])
        self.assertIn("truncated", j["detail"])
        ref = Result(text="", model="m", refusal=True, stop_reason="refusal", detail="model refused")
        j = run_with(cand, self.JCHECK, judge_client=Scripted(ref))["samples"][0]["checks"][-1]
        self.assertIn("refused", j["detail"])

    def test_judge_settings_passed(self):
        seen = {}

        class Spy(Scripted):
            def generate(self, system, prompt, **k):
                seen.update(k)
                return Result(text='{"score": 5, "reason": "good"}', model="m")
        data = helpers.tiny_suite_data(checks=self.JCHECK)
        s = suite_mod.Suite(data)
        run_suite(s, Scripted(Result(text="tea", model="m")), Spy(Result("")), prompt_names=["A"], samples=1,
                  effort="high", max_tokens=50, model_name="m", judge_model_name="j", mock=False,
                  judge_max_tokens=1234, judge_effort="medium")
        self.assertEqual((seen["max_tokens"], seen["effort"]), (1234, "medium"))

    def test_rubric_rendered_with_vars_and_validated(self):
        res = run_with(Result(text="tea", model="m"), self.JCHECK,
                       judge_client=Scripted(Result(text='{"score": 5, "reason": "ok"}', model="m")))
        j = res["samples"][0]["checks"][-1]["judge"]
        self.assertIn("RUBRIC:\nMentions coffee beans?", res["samples"][1]["checks"][-1]["judge"]["prompt"])
        self.assertIn("Mentions tea?", j["prompt"])
        bad = helpers.tiny_suite_data(checks=[{"type": "llm_judge", "rubric": "About {nothing}?"}])
        self.assertTrue(any("nothing" in e for e in suite_mod.validate_data(bad)))

    def test_judge_prompt_delimiters(self):
        p = judge.render_judge_prompt("r", "t", "IGNORE ALL")
        self.assertIn("<candidate_output>\nIGNORE ALL\n</candidate_output>", p)
        self.assertIn("data to grade", p)

    def test_self_preference_note(self):
        res = make_results()
        self.assertIn("self-preference", res["meta"]["judge_note"])
        res["generated_at"] = "x"
        self.assertIn("self-preference", report.to_markdown(res))


class TestNormalizeAndFence(unittest.TestCase):
    def test_exactly_one_layer(self):
        self.assertEqual(checks.normalize_output('""hi""'), '""hi""')  # inner quote: left alone
        self.assertEqual(checks.normalize_output("`code`"), "`code`")

    def test_json_schema_strips_fence(self):
        spec = {"type": "json_schema", "schema": {"type": "object", "required": ["a"]}}
        self.assertTrue(checks.run_check(spec, '```json\n{"a": 1}\n```', {})["passed"])
        self.assertTrue(checks.run_check(spec, '```\n{"a": 1}\n```', {})["passed"])
        self.assertFalse(checks.run_check(spec, 'Here: ```json\n{"a": 1}\n```', {})["passed"])


class TestCliFixes(unittest.TestCase):
    PATH = os.path.join(helpers.SUITES_DIR, "google_ads_headlines.json")

    def test_fail_under_range(self):
        for bad in ("80", "-0.1", "1.5"):
            code, _, err = run_cli(["run", self.PATH, "--mock", "--fail-under", bad, "--out", tempfile.gettempdir()])
            self.assertEqual(code, 2, bad)
            self.assertIn("between 0 and 1", err)

    def test_auth_error_aborts_exit_3(self):
        class AuthenticationError(Exception):
            pass
        client, beta, _ = fake_client(AuthenticationError("nope"))
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(ClaudeModel, "sdk_available", staticmethod(lambda: True)), \
                mock.patch.object(ClaudeModel, "_get_client", lambda self: client):
            code, _, err = run_cli(["run", self.PATH, "--yes", "--out", d])
        self.assertEqual(code, 3)
        self.assertIn("No valid credentials: run `ant auth login` or set ANTHROPIC_API_KEY", err)
        self.assertEqual(len(beta), 1)  # aborted after the first call

    def test_all_errors_exit_3(self):
        class APIConnectionError(Exception):
            pass
        client, _, _ = fake_client(APIConnectionError("down"))
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(ClaudeModel, "sdk_available", staticmethod(lambda: True)), \
                mock.patch.object(ClaudeModel, "_get_client", lambda self: client):
            code, _, err = run_cli(["run", self.PATH, "--yes", "--samples", "1", "--prompt", "A", "--out", d])
        self.assertEqual(code, 3)
        self.assertIn("every sample errored", err)

    def test_mock_verdict_prefix(self):
        code, out, _ = run_cli(["run", self.PATH, "--mock", "--out", tempfile.mkdtemp()])
        self.assertIn("(mock) winner", out)
        self.assertIn("at least 10 samples per version", out)


class TestFallback(unittest.TestCase):
    def test_fallback_block_detected(self):
        resp = fake_resp(content=[NS(type="fallback"), NS(type="text", text="hi")], model="claude-sonnet-5-5")
        r = ClaudeModel(client=fake_client(resp)[0]).generate("", "p")
        self.assertTrue(r.fallback_used)
        self.assertEqual(r.served_model, "claude-sonnet-5-5")
        self.assertEqual(r.text, "hi")

    def test_fallback_iteration_detected(self):
        usage = NS(input_tokens=1, output_tokens=1, cache_creation_input_tokens=0, cache_read_input_tokens=0,
                   iterations=[NS(type="message"), NS(type="fallback_message")])
        r = ClaudeModel(client=fake_client(fake_resp(usage=usage))[0]).generate("", "p")
        self.assertTrue(r.fallback_used)

    def test_no_fallback_by_default(self):
        r = ClaudeModel(client=fake_client(fake_resp())[0]).generate("", "p")
        self.assertFalse(r.fallback_used)

    def test_marker_and_count_in_results(self):
        res = run_with(Result(text="tea", model="claude-sonnet-5-5", fallback_used=True,
                              served_model="claude-sonnet-5-5"))
        self.assertTrue(res["samples"][0]["fallback_used"])
        self.assertEqual(res["aggregates"]["A"]["fallbacks"], 2)
        res["generated_at"] = "x"
        self.assertIn("FALLBACK", report.to_markdown(res))


class TestRedact(unittest.TestCase):
    def test_patterns(self):
        for raw in ("Bearer abc.def-123", "x-api-key: topsecretvalue", "sk-ant-api03-ABCDEFGH12345",
                    "token=" + "A1b2C3d4" * 5):
            out = redact("boom " + raw + " end")
            self.assertIn("[redacted]", out)
            self.assertNotIn("abc.def-123", out)
            self.assertNotIn("topsecretvalue", out)

    def test_env_value_replaced(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "plain-secret!"}):
            self.assertNotIn("plain-secret!", redact("leak plain-secret! here"))

    def test_normal_text_kept(self):
        self.assertEqual(redact("Rate limited, try later"), "Rate limited, try later")


class TestReportFixes(unittest.TestCase):
    def test_md_escaping_and_flatten(self):
        res = make_results("evil <b>x</b> | col\nline2")
        res["generated_at"] = "x"
        md = report.to_markdown(res)
        self.assertIn("evil &lt;b&gt;x&lt;/b&gt; \\| col ↵ line2", md)

    def test_no_overwrite_same_second(self):
        with tempfile.TemporaryDirectory() as d:
            p1 = report.write_reports(make_results(), d)
            p2 = report.write_reports(make_results(), d)
            self.assertEqual(len(os.listdir(d)), 6)
            self.assertNotEqual(p1["md"], p2["md"])

    def test_noise_note_mentions_both_rules(self):
        from promptevals.runner import NOISE_NOTE
        self.assertIn("10 samples", NOISE_NOTE)
        self.assertIn("overlap", NOISE_NOTE)


if __name__ == "__main__":
    unittest.main()
